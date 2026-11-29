"""Map ha-bambulab telemetry to the public app contract."""
from datetime import datetime
import hashlib
import math
import re

CALIBRATION = {"new_machine_auto_cali_for_user.gcode", "auto_cali_for_user_param.gcode"}
UNKNOWN = {"", "unknown", "unavailable"}
PHASES = {"running": "Printing", "prepare": "Preparing", "slicing": "Preparing",
          "pause": "Paused", "finish": "Done", "idle": "Idle", "failed": "Stopped",
          "init": "Idle", "offline": "Offline"}


def identifier(serial):
    return hashlib.sha256(("bambu:" + serial.strip().upper()).encode()).hexdigest()


def number(value):
    try:
        result = float(value)
        return result if math.isfinite(result) and result >= 0 else None
    except (ValueError, TypeError):
        return None


def task_name(value):
    if not isinstance(value, str):
        return None
    name = "".join(c for c in value if c.isprintable()).strip()
    if re.fullmatch(r"(?:.*[/\\])?plate_\d+\.gcode", name, re.IGNORECASE):
        return None
    return name[:160] if name.lower() not in UNKNOWN | {"none", "null", "n/a"} else None


def pause_reason(attributes, stage=""):
    detail = task_name(attributes.get("error"))
    code = attributes.get("code")
    if isinstance(code, str) and re.fullmatch(r"[A-Fa-f0-9]{4}(?:[_-]?[A-Fa-f0-9]{4}){1,3}", code):
        return f"{detail} ({code})" if detail else f"Error {code}"
    if detail:
        return detail
    if stage == "paused_user":
        return "Paused by user"
    if stage == "paused_user_gcode":
        return "Pause requested by G-code"
    if stage.startswith("paused_") and stage not in {"paused_unknown", "paused_other"}:
        return stage.removeprefix("paused_").replace("_", " ").capitalize()[:160]
    return None


def normalize(serial, name, values, unit, changed, now, camera=False):
    status = values.get("print_status", "")
    phase = PHASES.get(status, "Status unknown")
    stage = values.get("stage", "")
    if status in {"idle", "init", "finish", "failed"}:
        try:
            start = datetime.fromisoformat(values.get("start_time", "")).timestamp()
        except (TypeError, ValueError):
            start = 0
        early_job = (status in {"init", "failed"} and stage == "printing"
                     and number(values.get("print_progress")) == 0 and (number(values.get("remaining_time")) or 0) > 0)
        if early_job or (start > changed and 0 <= now - start < 180):
            phase = "Preparing"
    if status in {"pause", "running"}:
        if stage == "paused_user_gcode":
            phase = "G-code pause"
        elif stage == "paused_user":
            phase = "Manual pause"
        elif stage.startswith("paused_") or (status == "pause" and values.get("print_error") == "on"):
            phase = "Fault pause"
    filename = values.get("gcode_file", "")
    if filename in UNKNOWN:
        filename = values.get("subtask_name", "")
    if filename.rsplit("/", 1)[-1].lower() in CALIBRATION:
        phase = {"Preparing": "Calibrating", "Printing": "Calibrating", "Done": "Calibrated"}.get(phase, phase)
    progress = number(values.get("print_progress"))
    percent = round(progress) if progress is not None and progress <= 100 else None
    duration = number(values.get("remaining_time"))
    factor = {"min": 1, "s": 1 / 60, "h": 60, "d": 1440}.get(unit)
    minutes = None
    if duration is not None and factor is not None and duration * factor < 5256000:
        if duration > 0:
            minutes = max(1, round(duration * factor))
        elif percent is not None and percent >= 99:
            minutes = 0
    row = dict(id=identifier(serial), name=name[:64], phase=phase, percent=percent,
               minutes=minutes, camera=camera)
    if phase in {"Preparing", "Printing", "Paused", "Manual pause", "G-code pause", "Fault pause"}:
        current = task_name(values.get("subtask_name")) or task_name(values.get("task_name"))
        if current:
            row["taskName"] = current
    if phase in {"Manual pause", "G-code pause"} and values.get("print_error") == "on":
        row["printError"] = True
    if phase in {"Fault pause", "Manual pause", "G-code pause", "Paused", "Stopped"}:
        attrs = values.get("error_attributes", {}) if values.get("print_error") == "on" else {}
        if cause := pause_reason(attrs, stage if phase != "Stopped" else ""):
            row["pauseReason"] = cause
    return row
