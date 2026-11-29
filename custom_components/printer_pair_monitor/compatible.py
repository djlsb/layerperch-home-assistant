"""Read job entities exposed by compatible Home Assistant integrations."""
from datetime import datetime
import hashlib
import time

from homeassistant.helpers import device_registry as dr, entity_registry as er

from .model import number, pause_reason, task_name

PROVIDERS = {"snapmaker_u1", "moonraker"}
SENSORS = {
    "status": ("print_state",),
    "task": ("task_name", "subtask_name", "job_name"),
    "progress": ("print_progress", "progress"),
    "remaining": ("time_remaining", "print_time_left"),
}
PHASES = {
    "printing": "Printing", "running": "Printing", "on": "Printing",
    "preparing": "Preparing", "starting": "Preparing", "heating": "Preparing",
    "pausing": "Paused", "paused": "Paused", "pause": "Paused",
    "calibrating": "Calibrating", "finished": "Done", "complete": "Done", "completed": "Done",
    "idle": "Idle", "off": "Idle", "ready": "Idle", "operational": "Idle", "standby": "Idle",
    "error": "Stopped", "failed": "Stopped", "cancelled": "Stopped", "canceled": "Stopped",
    "offline": "Offline", "disconnected": "Offline", "unavailable": "Offline",
}


def auto_entities(entities):
    fields = {}
    cameras = []
    for entity in entities:
        if entity.disabled_by or entity.platform not in PROVIDERS:
            continue
        domain = entity.entity_id.partition(".")[0]
        if domain == "camera" and not entity.unique_id.endswith("_thumbnail"):
            cameras.append((not entity.unique_id.endswith("_webcam"), entity.entity_id))
        if domain != "sensor":
            continue
        for field, keys in SENSORS.items():
            if entity.translation_key in keys or any(entity.unique_id.endswith("_" + key) for key in keys):
                fields[field] = entity.entity_id
    if cameras:
        fields["camera"] = min(cameras)[1]
    return fields


def minutes_left(state, percent):
    if state is None:
        return None
    if state.attributes.get("device_class") == "timestamp":
        try:
            end = datetime.fromisoformat(state.state)
            if end.tzinfo is None:
                return None
            duration = max(0, (end.timestamp() - time.time()) / 60)
        except (ValueError, OverflowError):
            return None
    else:
        factor = {"min": 1, "s": 1/60, "h": 60, "d": 1440}.get(state.attributes.get("unit_of_measurement"))
        value = number(state.state)
        if factor is None or value is None:
            return None
        duration = value * factor
    if duration > 5256000:
        return None
    if duration == 0:
        return 0 if percent is not None and percent >= 99 else None
    return max(1, round(duration))


def job_row(hass, identity, name, fields):
    states = {key: hass.states.get(eid) for key, eid in fields.items() if eid}
    status = states.get("status")
    phase = PHASES.get(status.state.strip().lower() if status else "", "Status unknown")
    if phase == "Paused" and (error := states.get("error")) and error.state == "on":
        phase = "Fault pause"
    progress = states.get("progress")
    percent = number(progress.state) if progress else None
    percent = round(percent) if percent is not None and percent <= 100 else None
    camera = states.get("camera")
    eid = fields["camera"] if camera and camera.state != "unavailable" else None
    row = dict(id=identity, name=name[:64], phase=phase, percent=percent,
               minutes=minutes_left(states.get("remaining"), percent), camera=bool(eid))
    if phase in {"Printing", "Preparing", "Paused", "Fault pause"} and (task := states.get("task")):
        if current := task_name(task.state):
            row["taskName"] = current
    if phase in {"Paused", "Fault pause", "Stopped"}:
        error = states.get("error")
        if error and error.state == "on" and (reason := pause_reason(error.attributes)):
            row["pauseReason"] = reason
    return row, eid


def collect(hass, devices, entities, viewer, rows, cameras, known):
    """Append auto-discovered printers and apply mappings scoped to this viewer."""
    by_id = {row["id"]: row for row in rows}
    sources = {}
    def identity(key):
        return hashlib.sha256(("home-assistant:" + key).encode()).hexdigest()

    provider_devices = (
        device
        for domain in sorted(PROVIDERS)
        for entry in hass.config_entries.async_entries(domain)
        for device in dr.async_entries_for_config_entry(devices, entry.entry_id)
    )
    for device in provider_devices:
        if device.disabled_by or device.id in known:
            continue
        fields = auto_entities(er.async_entries_for_device(entities, device.id))
        if "status" not in fields:
            continue
        rid = known[device.id] = identity(device.id)
        sources[rid] = fields
        row, camera = job_row(hass, rid, device.name_by_user or device.name or "Printer", fields)
        by_id[rid] = row
        if camera:
            cameras[rid] = camera

    for sub in getattr(viewer, "subentries", {}).values():
        if sub.subentry_type != "printer":
            continue
        fields = {k: er.async_resolve_entity_id(entities, ref) for k, ref in sub.data.items()}
        status = entities.async_get(fields["status"]) if fields.get("status") else None
        device_id = status.device_id if status else None
        rid = known.get(device_id) or identity(sub.unique_id or sub.subentry_id)
        previous = by_id.get(rid)
        if previous and rid not in sources:
            # Keep Bambu's calibration and pause classification, including error flags.
            previous["name"] = sub.title[:64]
            mapped, camera = job_row(hass, rid, sub.title, fields)
            if "task" in fields:
                previous.pop("taskName", None)
                if "taskName" in mapped:
                    previous["taskName"] = mapped["taskName"]
            if "progress" in fields:
                previous["percent"] = mapped["percent"]
            if "remaining" in fields:
                previous["minutes"] = mapped["minutes"]
            if previous["phase"] in {"Paused", "Manual pause", "G-code pause"} and mapped["phase"] == "Fault pause":
                previous["printError"] = True
            if "pauseReason" in mapped:
                previous["pauseReason"] = mapped["pauseReason"]
            if "camera" not in fields:
                continue
            previous["camera"] = bool(camera)
        else:
            row, camera = job_row(hass, rid, sub.title, sources.get(rid, {}) | fields)
            by_id[rid] = row
        if camera:
            cameras[rid] = camera
        else:
            cameras.pop(rid, None)
    return list(by_id.values()), cameras
