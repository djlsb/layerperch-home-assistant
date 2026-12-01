"""Plan bounded ActivityKit updates for one enrolled viewer."""
import asyncio
import base64
import os
import hashlib
import hmac
import re
import time
import uuid

from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from aiohttp import ClientError
from homeassistant.helpers.aiohttp_client import async_get_clientsession
from homeassistant.helpers.storage import Store

from .previews import Previews

ACTIVE = {"Printing", "Preparing", "Calibrating", "Paused", "Manual pause", "G-code pause", "Fault pause"}
FINISHED = {"Done", "Stopped", "Calibrated"}
ACTIVITY_LIFETIME = 8 * 60 * 60
RENEW_AFTER = ACTIVITY_LIFETIME - 15 * 60
ID = re.compile(r"[a-f0-9]{64}")
TOKEN = re.compile(r"(?:[a-fA-F0-9]{2}){16,256}")


def verification_hook(viewer_hook):
    # A separate capability. It cannot read a fleet, camera, or raw Apple token.
    return hmac.digest(viewer_hook.encode(), b"LayerPerch token verification v1", "sha256").hex()


def valid_registration(value):
    if not isinstance(value, dict) or set(value) - {"notification"} != {"layout", "order", "alerts", "start", "updates"}:
        return False
    if "notification" in value and (not isinstance(value["notification"], str) or not TOKEN.fullmatch(value["notification"])):
        return False
    if value["layout"] not in ("combined", "separate") or type(value["alerts"]) is not bool:
        return False
    order, updates, start = value["order"], value["updates"], value["start"]
    if not isinstance(order, list) or len(order) > 128 or any(not isinstance(k, str) or not ID.fullmatch(k) for k in order):
        return False
    if start is not None and (not isinstance(start, str) or not TOKEN.fullmatch(start)):
        return False
    return (isinstance(updates, dict) and len(updates) <= 128
            and all((k == "combined" or ID.fullmatch(k)) and isinstance(v, str) and TOKEN.fullmatch(v)
                    for k, v in updates.items()))


def groups(rows, registration):
    by_id = {r["id"]: r for r in rows}
    visible = [by_id[k] for k in dict.fromkeys(registration["order"]) if k in by_id]
    active = [r for r in visible if r["phase"] in ACTIVE]
    if registration["layout"] == "combined":
        desired = {"combined": active} if active else {}
    else:
        desired = {r["id"]: [r] for r in active}
    return visible, desired


def seal_notice(hook, notice, task, reason):
    text = " · ".join(value for value in (task, reason) if value)
    if not text:
        return
    viewer_key = hmac.digest(hook.encode("ascii"), b"LayerPerch camera thumbnail v1", "sha256")
    key = hmac.digest(viewer_key, b"LayerPerch notification detail v1", "sha256")
    aad = f"LayerPerch notice v1:{notice['printer']}:{notice['id']}:{notice['phase']}".encode()
    nonce = os.urandom(12)
    cipher = AESGCM(key).encrypt(nonce, text[:400].encode(), aad)
    notice["detail"] = base64.b64encode(nonce + cipher).decode("ascii")


class Delivery:
    def __init__(self, hass, entry, snapshot):
        self.hass, self.entry, self.snapshot = hass, entry, snapshot
        self.store = Store(hass, 1, "printer_pair_monitor." + entry.entry_id, private=True)
        self.record = {}
        self.lock = asyncio.Lock()
        self.test_started = None
        self.last_result = None
        self.last_notice_result = None
        self.previews = Previews(hass, entry) if getattr(entry, "options", {}).get("encrypted_previews") else None

    def status(self):
        device = self.record.get("device", {})
        return {"encrypted_previews": bool(self.previews), "start_registered": bool(device.get("start")), "activities_registered": len(device.get("updates", {})),
                "selected_printers": len(device.get("order", [])), "last_delivery": self.last_result,
                "alerts_enabled": device.get("alerts", False), "notification_registered": bool(device.get("notification")),
                "last_notification": self.last_notice_result, "test_running": self.test_started is not None}

    def begin_test(self):
        device = self.record.get("device", {})
        rows, _ = self.snapshot(self.hass)
        visible, active = groups(rows, device) if device else ([], {})
        if (active or device.get("updates") or not device.get("start")
                or len(visible) < 2 or self.test_started is not None):
            raise ValueError("Test needs two selected inactive printers, a registered phone and no open activity.")
        self.test_started = time.monotonic()

    def test_rows(self, rows):
        if self.test_started is None:
            return rows
        visible, active = groups(rows, self.record.get("device", {"layout": "combined", "order": []}))
        elapsed = time.monotonic() - self.test_started
        if active or elapsed >= 210:
            self.test_started = None
            return rows
        result = []
        for index, original in enumerate(visible[:2]):
            finished = elapsed >= (90 if index == 0 else 150)
            row = dict(original, name=f"LayerPerch test {index + 1}", camera=False,
                       percent=100 if finished else min(95, 10 + int(elapsed / 3) + index * 10),
                       minutes=0 if finished else 2, phase="Done" if finished else "Printing")
            row.pop("taskName", None)
            row.pop("printError", None)
            row.pop("pauseReason", None)
            result.append(row)
        return result


    async def load(self):
        self.record = await self.store.async_load() or {}

    async def register(self, registration):
        if not valid_registration(registration):
            return False
        async with self.lock:
            previous = self.record.get("device", {})
            retired = self.record.get("retired_updates", {})
            if retired:
                registration = dict(registration, updates={
                    group: token for group, token in registration["updates"].items()
                    if hashlib.sha256(bytes.fromhex(token)).hexdigest() != retired.get(group)
                })
            # ActivityKit can wake the app before ordinary APNs registration finishes.
            # Retain the existing alert destination only for the same identified phone.
            if (registration["alerts"] and "notification" not in registration
                    and previous.get("notification") and registration.get("start")
                    and registration["start"] == previous.get("start")):
                registration = dict(registration, notification=previous["notification"])
            if registration != previous:
                self.record["device"] = registration
                await self.store.async_save(self.record)
        return True

    def has_token(self, digest, purpose="activity"):
        if not isinstance(digest, str) or not ID.fullmatch(digest):
            return False
        device = self.record.get("device", {})
        if purpose == "notification":
            tokens = [device.get("notification")] if device.get("alerts") else []
        elif purpose == "activity":
            tokens = [device.get("start"), *device.get("updates", {}).values()]
        else:
            return False
        return any(hmac.compare_digest(digest, hashlib.sha256(bytes.fromhex(token)).hexdigest())
                   for token in tokens if token)

    async def clear(self):
        async with self.lock:
            if self.previews:
                self.previews.close()
            self.record.clear()
            await self.store.async_remove()

    async def post(self, session, payload):
        try:
            async with asyncio.timeout(9):
                async with session.post(self.entry.options["delivery_url"], allow_redirects=False,
                        headers={"Authorization": "Bearer " + self.entry.options["delivery_grant"]},
                        json=payload) as response:
                    return response.status
        except (ClientError, TimeoutError):
            return 503

    async def test_notification(self):
        async with self.lock:
            device = self.record.get("device", {})
            if not device.get("notification") or not device.get("alerts"):
                raise ValueError("Enable print alerts and open LayerPerch build 18 or later once.")
            notice = {"id": uuid.uuid4().hex, "printer": "0"*64, "name": "LayerPerch", "phase": "Delivery check"}
            code = await self.post(async_get_clientsession(self.hass), {"event": "notification",
                                   "token": device["notification"], "notice": notice})
            self.last_notice_result = {"phase": notice["phase"], "at": int(time.time()), "http_status": code}
            return self.status()

    async def notify_jobs(self, session, device, visible, now):
        # Separate from ActivityKit. A dismissed card must not disable job alerts.
        tracked = self.record.get("job_phases", {})
        phases = {}
        old_tasks = self.record.get("job_tasks", {})
        tasks = {}
        pending = []
        enabled = device.get("alerts") and device.get("notification")
        selected = {row["id"] for row in visible}
        if enabled:
            pending = [dict(v) for v in self.record.get("pending_notices", [])
                       if v["printer"] in selected and now - v["at"] < (180 if v["phase"] == "Started" else 3600)]
        # A printer can enter Preparing one sample before its slicer title arrives.
        # Give that start one sample, without holding up other printers' alerts.
        by_id = {row["id"]: row for row in visible}
        for notice in pending:
            if notice.pop("awaiting_task", False):
                row = by_id.get(notice["printer"], {})
                if row.get("phase") in ACTIVE and row.get("taskName"):
                    seal_notice(self.entry.data["hook"], notice, row["taskName"], None)
        for row in visible:
            key, phase = row["id"], row["phase"]
            old = tracked.get(key)
            if phase in {"Offline", "Status unknown"}:
                if old: phases[key] = old
                if key in old_tasks: tasks[key] = old_tasks[key]
                continue
            phases[key] = phase
            task = row.get("taskName") or (old_tasks.get(key) if old in ACTIVE else None)
            if enabled and phase in ACTIVE and task:
                tasks[key] = task
            if not enabled or old is None or old == phase:
                continue
            if old not in ACTIVE and phase in ACTIVE:
                event = "Started"
            elif old in ACTIVE and (phase in FINISHED or phase in {"Paused", "Manual pause", "G-code pause", "Fault pause"}):
                event = phase
            else:
                continue
            notice = {"id": uuid.uuid4().hex, "at": now, "name": row["name"], "printer": key, "phase": event}
            reason = row.get("pauseReason") if event != "Started" else None
            if task or reason:
                seal_notice(self.entry.data["hook"], notice, task, reason)
            elif event == "Started":
                notice["awaiting_task"] = True
            # An undelivered start from an earlier observation is obsolete once
            # the same printer stops, pauses or starts another job.
            pending = [p for p in pending if p["printer"] != key or p["phase"] != "Started"]
            pending.append(notice)
        if phases != tracked or tasks != old_tasks or pending != self.record.get("pending_notices", []):
            self.record.update(job_phases=phases, job_tasks=tasks, pending_notices=pending)
            await self.store.async_save(self.record)
        blocked_printers = set()
        for notice in list(pending):
            if notice.get("awaiting_task") or notice["printer"] in blocked_printers:
                continue
            code = await self.post(session, {"event": "notification", "token": device["notification"],
                                             "notice": notice})
            self.last_notice_result = {"phase": notice["phase"], "observed_at": notice["at"], "at": now, "http_status": code}
            if code == 410:
                device.pop("notification", None)
                pending.clear()
            elif code == 204:
                pending.remove(notice)
            else:
                blocked_printers.add(notice["printer"])
                continue
            self.record["pending_notices"] = pending
            await self.store.async_save(self.record)
            if code == 410:
                break

    async def flush(self, _=None):
        async with self.lock:
            device = self.record.get("device")
            if not device:
                return
            now = int(time.time())
            rows, cameras = self.snapshot(self.hass)
            visible, desired = groups(self.test_rows(rows), device)
            if self.previews:
                self.previews.select({r["id"]: cameras[r["id"]] for rows in desired.values() for r in rows[:3]
                                      if r.get("camera") and r["id"] in cameras})
            memo = self.record.setdefault("sent", {})
            # Keep the accepted start through a telemetry outage, but permit the next
            # session after a confirmed end or a change in the viewer's selection.
            inactive = set(memo) - (set(desired) | set(device["updates"]))
            removed = False
            for group in inactive:
                expected_group = (group == "combined") == (device["layout"] == "combined")
                previous_phases = memo[group].get("phases", {})
                uncertain_ids = {key for key in device["order"]
                                 if previous_phases.get(key) in ACTIVE and (group == "combined" or key == group)}
                for row in visible:
                    if row["phase"] not in {"Offline", "Status unknown"}:
                        uncertain_ids.discard(row["id"])
                if expected_group and uncertain_ids:
                    continue
                del memo[group]
                removed = True
            if removed:
                await self.store.async_save(self.record)
            session = async_get_clientsession(self.hass)
            await self.notify_jobs(session, device, visible, now)
            for group in list(dict.fromkeys([*device["updates"], *desired])):
                current = desired.get(group, [])
                update = device["updates"].get(group)
                previous = memo.get(group, {})
                # End the old card while its update token still works. Otherwise iOS
                # can retain its final progress above a replacement for hours.
                started_at = previous.get("started_at", now) if previous.get("event") in {"start", "update"} else now
                if (current and update and device.get("start") and previous.get("event") == "update"
                        and now - started_at >= RENEW_AFTER):
                    retirement = {"token": update, "event": "end", "group": group,
                                  "state": {"printers": [], "additional": 0}, "discard": True}
                    code = await self.post(session, retirement)
                    if code not in {204, 410}:
                        continue  # Retry retirement before creating another card.
                    retired = self.record.setdefault("retired_updates", {})
                    retired[group] = hashlib.sha256(bytes.fromhex(update)).hexdigest()
                    device["updates"].pop(group, None)
                    previous = memo[group] = {"event": "renew", "at": now}
                    await self.store.async_save(self.record)
                    update = None
                if update and previous.get("event") == "end" and previous.get("token") == update:
                    if not current:
                        continue
                    update = None
                if not current and not update:
                    continue
                if not current:
                    uncertain = [r for r in visible if group == "combined" or r["id"] == group]
                    if uncertain and all(r["phase"] in {"Offline", "Status unknown"} for r in uncertain):
                        continue
                event = ("update" if update else "start") if current else "end"
                token = update or device["start"]
                if not token:
                    continue
                monitored = [r for r in visible if group == "combined" or r["id"] == group]
                phases = {r["id"]: r["phase"] for r in monitored}
                changed = [r for r in monitored if r["phase"] in FINISHED | {"Manual pause", "G-code pause", "Fault pause", "Paused"}
                           and previous.get("phases", {}).get(r["id"]) in ACTIVE
                           and previous["phases"][r["id"]] != r["phase"]]
                finished_at = dict(previous.get("finished_at", {}))
                finished_at.update({r["id"]: now for r in changed if r["phase"] in FINISHED})
                terminal = [r for r in monitored if r["phase"] in FINISHED]
                recent = [r for r in terminal if now - finished_at.get(r["id"], 0) < 300]
                values = (current + recent[:max(0, 3-len(current))]) if current else terminal
                state = {"printers": [{k: v for k, v in row.items() if k not in {"taskName", "jobFile", "pauseReason"}} for row in values[:3]],
                         "additional": max(0, len(current)-3)}
                photo_times = []
                for row in state["printers"]:
                    frame = self.previews.frames.get(row["id"]) if self.previews else None
                    if frame and now - frame[1] <= 300:
                        row["sealedPreview"] = frame[2]
                        photo_times.append(frame[1])
                    else:
                        photo_times.append(None)
                # Progress, ETA and photos share a minute update. Phase, membership
                # and error changes must reach the phone on the first observed sample.
                lifecycle = [[r["id"], r["phase"], bool(r.get("printError"))] for r in current]
                # Older viewers receive transitions on the existing card.
                starts = [r for r in current if previous.get("phases", {}).get(r["id"]) in FINISHED | {"Idle"}]
                # Give a new print immediate delivery even on an existing combined card
                # with separate notification alerts. A rapid restart can skip idle entirely.
                zero_ids = [r["id"] for r in current if r.get("percent") == 0]
                previous_zero = previous.get("zero_ids", [])
                enters_zero = any(key not in previous_zero for key in zero_ids)
                same_token = previous.get("token") == token
                needs_baseline = not same_token or "zero_ids" not in previous
                transition = bool(needs_baseline or starts or changed or enters_zero or lifecycle != previous.get("lifecycle"))
                alert = device["alerts"] and not device.get("notification") and bool(changed or starts)
                notices = [{"name": r["name"], "phase": r["phase"]} for r in changed[:3]] if alert else []
                if alert and starts:
                    notices = (notices + [{"name": r["name"], "phase": "Started"} for r in starts])[:3]
                # APNs accepted the start. Another start makes another physical card.
                # Token rotation and a delayed update-token callback do not end it.
                if (event == "start" and previous.get("event") == "start"
                        and now - previous["at"] < ACTIVITY_LIFETIME):
                    continue
                if same_token:
                    if event == "end" and previous.get("event") == "end":
                        continue
                    age = now - previous.get("at", 0)
                    if event == "update" and previous.get("event") == event and age < 59 and not transition:
                        continue
                payload = {"token": token, "event": event, "group": group, "state": state,
                           "alert": alert, "notices": notices, "transition": transition}
                if event == "start" and previous.get("event") == "renew":
                    payload["renewal"] = True
                code = await self.post(session, payload)
                self.last_result = {"event": event, "http_status": code, "at": now,
                                    "photo_times": photo_times,
                                    "display": [{"phase": r["phase"], "percent": r["percent"]} for r in values[:3]]}
                if code == 410:
                    if update:
                        device["updates"].pop(group, None)
                    else:
                        device["start"] = None
                elif code == 204:
                    if event == "end":
                        device["updates"].pop(group, None)
                    memo[group] = {"token": token, "event": event, "lifecycle": lifecycle, "at": now,
                                   "started_at": started_at if event == "update" else now, "phases": phases, "zero_ids": zero_ids, "finished_at": {r["id"]: finished_at[r["id"]] for r in recent}}
                else:
                    break
                await self.store.async_save(self.record)
