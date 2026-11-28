"""Plan bounded ActivityKit updates for one enrolled viewer."""
import asyncio
import hashlib
import hmac
import json
import re
import time

from aiohttp import ClientError
from homeassistant.helpers.aiohttp_client import async_get_clientsession
from homeassistant.helpers.storage import Store

ACTIVE = {"Printing", "Preparing", "Calibrating", "Paused", "Manual pause", "G-code pause", "Fault pause"}
FINISHED = {"Done", "Stopped", "Calibrated"}
ID = re.compile(r"[a-f0-9]{64}")
TOKEN = re.compile(r"(?:[a-fA-F0-9]{2}){16,256}")


def verification_hook(viewer_hook):
    # A separate capability. It cannot read a fleet, camera, or raw Apple token.
    return hmac.digest(viewer_hook.encode(), b"LayerPerch token verification v1", "sha256").hex()


def valid_registration(value):
    if not isinstance(value, dict) or set(value) != {"layout", "order", "alerts", "start", "updates"}:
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


class Delivery:
    def __init__(self, hass, entry, snapshot):
        self.hass, self.entry, self.snapshot = hass, entry, snapshot
        self.store = Store(hass, 1, "printer_pair_monitor." + entry.entry_id, private=True)
        self.record = {}
        self.lock = asyncio.Lock()
        self.test_started = None
        self.last_result = None

    def status(self):
        device = self.record.get("device", {})
        return {"start_registered": bool(device.get("start")), "activities_registered": len(device.get("updates", {})),
                "selected_printers": len(device.get("order", [])), "last_delivery": self.last_result,
                "test_running": self.test_started is not None}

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
            result.append(row)
        return result


    async def load(self):
        self.record = await self.store.async_load() or {}

    async def register(self, registration):
        if not valid_registration(registration):
            return False
        async with self.lock:
            if registration != self.record.get("device"):
                self.record["device"] = registration
                await self.store.async_save(self.record)
        return True

    def has_token(self, digest):
        if not isinstance(digest, str) or not ID.fullmatch(digest):
            return False
        device = self.record.get("device", {})
        tokens = [device.get("start"), *device.get("updates", {}).values()]
        return any(hmac.compare_digest(digest, hashlib.sha256(bytes.fromhex(token)).hexdigest())
                   for token in tokens if token)

    async def clear(self):
        async with self.lock:
            self.record.clear()
            await self.store.async_remove()

    async def flush(self, _=None):
        async with self.lock:
            device = self.record.get("device")
            if not device:
                return
            now = int(time.time())
            rows, _ = self.snapshot(self.hass)
            visible, desired = groups(self.test_rows(rows), device)
            memo = self.record.setdefault("sent", {})
            for group in set(memo) - (set(desired) | set(device["updates"])):
                del memo[group]
            session = async_get_clientsession(self.hass)
            for group in list(dict.fromkeys([*device["updates"], *desired])):
                current = desired.get(group, [])
                update = device["updates"].get(group)
                previous = memo.get(group, {})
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
                state = {"printers": [{k: v for k, v in row.items() if k not in {"taskName", "jobFile"}} for row in values[:3]],
                         "additional": max(0, len(current)-3)}
                signature = json.dumps(state, sort_keys=True)
                alert = device["alerts"] and bool(changed)
                notices = [{"name": r["name"], "phase": r["phase"]} for r in changed[:3]] if alert else []
                same_token = previous.get("token") == token
                if same_token:
                    if event == "end" and previous.get("event") == "end":
                        continue
                    age = now - previous.get("at", 0)
                    if event == "start" and age < 900:
                        continue
                    if previous.get("signature") == signature and event == previous.get("event") and age < 600 and not alert:
                        continue
                try:
                    async with asyncio.timeout(9):
                        async with session.post(self.entry.options["delivery_url"], allow_redirects=False,
                            headers={"Authorization": "Bearer " + self.entry.options["delivery_grant"]},
                            json={"token": token, "event": event, "group": group, "state": state, "alert": alert, "notices": notices}) as response:
                            code = response.status
                except (ClientError, TimeoutError):
                    break
                self.last_result = {"event": event, "http_status": code, "at": now,
                                    "display": [{"phase": r["phase"], "percent": r["percent"]} for r in values[:3]]}
                if code == 410:
                    if update:
                        device["updates"].pop(group, None)
                    else:
                        device["start"] = None
                elif code == 204:
                    if event == "end":
                        device["updates"].pop(group, None)
                    memo[group] = {"token": token, "event": event, "signature": signature, "at": now, "phases": phases, "finished_at": {r["id"]: finished_at[r["id"]] for r in recent}}
                else:
                    break
                await self.store.async_save(self.record)
