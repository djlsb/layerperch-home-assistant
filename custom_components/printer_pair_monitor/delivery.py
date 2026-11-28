"""Plan bounded ActivityKit updates for one enrolled viewer."""
import asyncio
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
            visible, desired = groups(rows, device)
            memo = self.record.setdefault("sent", {})
            for group in set(memo) - (set(desired) | set(device["updates"])):
                del memo[group]
            session = async_get_clientsession(self.hass)
            for group in list(dict.fromkeys([*device["updates"], *desired])):
                current = desired.get(group, [])
                update = device["updates"].get(group)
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
                values = current or [r for r in visible if (group == "combined" or r["id"] == group) and r["phase"] in FINISHED]
                state = {"printers": [{k: v for k, v in row.items() if k not in {"taskName", "jobFile"}} for row in values[:3]], "additional": max(0, len(values)-3)}
                signature = json.dumps([[r["id"], r["name"], r["phase"], r["percent"], r["minutes"], r.get("printError", False)] for r in values])
                previous = memo.get(group, {})
                same_token = previous.get("token") == token
                if same_token:
                    if event == "end" and previous.get("event") == "end":
                        continue
                    age = now - previous.get("at", 0)
                    if event == "start" and age < 900:
                        continue
                    if previous.get("signature") == signature and event == previous.get("event") and age < 600:
                        continue
                phases = {r["id"]: r["phase"] for r in values}
                alert = device["alerts"] and any(
                    p in FINISHED | {"Manual pause", "G-code pause", "Fault pause", "Paused"}
                    and previous.get("phases", {}).get(k) in ACTIVE and previous["phases"][k] != p
                    for k, p in phases.items())
                try:
                    async with asyncio.timeout(9):
                        async with session.post(self.entry.options["delivery_url"], allow_redirects=False,
                            headers={"Authorization": "Bearer " + self.entry.options["delivery_grant"]},
                            json={"token": token, "event": event, "group": group, "state": state, "alert": alert}) as response:
                            code = response.status
                except (ClientError, TimeoutError):
                    break
                if code == 410:
                    if update:
                        device["updates"].pop(group, None)
                    else:
                        device["start"] = None
                elif code == 204:
                    memo[group] = {"token": token, "event": event, "signature": signature, "at": now, "phases": phases}
                else:
                    break
                await self.store.async_save(self.record)
