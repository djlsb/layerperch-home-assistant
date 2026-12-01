"""Read-only per-device bridge for LayerPerch."""
import asyncio
import time
from urllib.parse import urlsplit, parse_qsl
from datetime import timedelta

import voluptuous as vol
from aiohttp import web
from homeassistant.core import SupportsResponse
from homeassistant.helpers.service import async_register_admin_service
from homeassistant.components import camera, image, webhook
from homeassistant.components.stream.const import CONF_USE_WALLCLOCK_AS_TIMESTAMPS
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers import device_registry as dr, entity_registry as er

from homeassistant.helpers.event import async_track_time_interval
from homeassistant.helpers.storage import Store

from .compatible import collect
from .model import normalize
from .previews import widget_thumbnail
from .realtime import ViewerRTC
from .delivery import Delivery, verification_hook

DOMAIN = "printer_pair_monitor"
FIELDS = {"print_status", "print_progress", "remaining_time", "stage", "gcode_file",
          "subtask_name", "task_name", "start_time", "print_error", "camera", "p1p_camera"}
NO_STORE = {"Cache-Control": "no-store"}


def discover(hass, viewer=None):
    devices = dr.async_get(hass)
    entities = er.async_get(hass)
    rows, cameras, known = [], {}, {}
    for entry in hass.config_entries.async_entries("bambu_lab"):
        serial = entry.data.get("serial")
        if not isinstance(serial, str) or not serial:
            continue
        if hasattr(devices, "async_get_device_by_identifier"):
            device = devices.async_get_device_by_identifier(("bambu_lab", serial), entry.entry_id)
        else:
            device = devices.async_get_device(identifiers={("bambu_lab", serial)})
        if device is None or device.disabled_by:
            continue
        mapped = {}
        for entity in er.async_entries_for_device(entities, device.id):
            if entity.platform != "bambu_lab" or entity.disabled_by:
                continue
            suffix = entity.unique_id.removeprefix(serial + "_")
            # ha-bambulab can reuse the camera unique ID for its power switch.
            if suffix in {"camera", "p1p_camera"} and not entity.entity_id.startswith("camera."):
                continue
            if suffix in FIELDS and entity.unique_id == serial + "_" + suffix:
                mapped[suffix] = entity.entity_id
        def state(key):
            return hass.states.get(mapped[key]) if key in mapped else None
        values = {key: value.state for key in mapped if (value := state(key))}
        if error := state("print_error"):
            values["error_attributes"] = error.attributes
        duration = state("remaining_time")
        status = state("print_status")
        candidates = [mapped[key] for key in ("camera", "p1p_camera") if key in mapped]
        available = next((eid for eid in candidates if (s := hass.states.get(eid)) and s.state != "unavailable"), None)
        row = normalize(serial, device.name_by_user or device.name or device.model or "Printer", values,
                        duration.attributes.get("unit_of_measurement") if duration else None,
                        status.last_changed.timestamp() if status else 0, time.time(), bool(available))
        rows.append(row)
        known[device.id] = row["id"]
        if available:
            cameras[row["id"]] = available
    return collect(hass, devices, entities, viewer, rows, cameras, known)


async def live_stream_path(hass, eid):
    entry = er.async_get(hass).async_get(eid)
    if entry and entry.platform == "bambu_lab":
        # Older ha-bambulab releases pass discontinuous printer timestamps to HLS.
        # Apply the upstream arrival-time setting to the shared camera worker.
        entity = camera.get_camera_from_entity_id(hass, eid)
        if entity.stream_options.setdefault(CONF_USE_WALLCLOCK_AS_TIMESTAMPS, True):
            if stream := entity.stream:
                stream.pyav_options.setdefault("use_wallclock_as_timestamps", "1")
    return await camera.async_request_stream(hass, eid, "hls")


async def async_setup(hass, config):
    async def inspect_delivery(call):
        matches = [entry for entry in hass.config_entries.async_entries(DOMAIN)
                   if entry.title == call.data["viewer"]]
        worker = hass.data.get(DOMAIN, {}).get(matches[0].entry_id) if len(matches) == 1 else None
        if worker is None:
            raise HomeAssistantError("Choose one configured viewing device with managed delivery enabled.")
        if call.service == "test_job_notification":
            try:
                return await worker.test_notification()
            except ValueError as err:
                raise HomeAssistantError(str(err)) from err
        if call.service == "test_live_activity":
            try:
                worker.begin_test()
            except ValueError as err:
                raise HomeAssistantError(str(err)) from err
            await worker.flush()
        return worker.status()

    for name in ("delivery_status", "test_live_activity", "test_job_notification"):
        async_register_admin_service(hass, DOMAIN, name, inspect_delivery,
                                     vol.Schema({vol.Required("viewer"): str}), SupportsResponse.OPTIONAL)
    return True


async def async_setup_entry(hass, entry):
    enabled = bool(entry.options.get("delivery_url") and entry.options.get("delivery_grant"))
    def fleet(instance):
        return discover(instance, entry)

    rtc = ViewerRTC()
    entry.async_on_unload(rtc.unload)
    delivery = Delivery(hass, entry, fleet) if enabled else None
    if delivery:
        if delivery.previews:
            entry.async_on_unload(delivery.previews.close)
        await delivery.load()
        workers = hass.data.setdefault(DOMAIN, {})
        workers[entry.entry_id] = delivery
        def remove_delivery():
            workers.pop(entry.entry_id, None)

        entry.async_on_unload(remove_delivery)
        async def verify_token(hass, hook, request):
            if request.content_length is None or request.content_length > 256:
                return web.Response(status=400)
            try:
                body = await request.json()
            except (ValueError, UnicodeError):
                return web.Response(status=400)
            allowed = isinstance(body, dict) and delivery.has_token(body.get("tokenHash"), body.get("purpose", "activity"))
            return web.Response(status=204 if allowed else 403, headers=NO_STORE)
        check_hook = verification_hook(entry.data["hook"])
        webhook.async_register(hass, DOMAIN, entry.title + " token check", check_hook,
                               verify_token, local_only=False, allowed_methods=["POST"])
        entry.async_on_unload(lambda: webhook.async_unregister(hass, check_hook))
        entry.async_on_unload(async_track_time_interval(hass, delivery.flush, timedelta(seconds=30)))
    async def handle(hass, hook, request):
        if request.content_length and request.content_length > 32768:
            return web.Response(status=413)
        try:
            payload = await request.json()
        except (ValueError, UnicodeError):
            return web.Response(status=400)
        rows, cameras = fleet(hass)
        if payload == {}:
            if delivery:
                rows = delivery.test_rows(rows)
            # Older apps read the optional title from jobFile.
            payload_rows = [dict(row, jobFile=row["taskName"]) if "taskName" in row else row for row in rows]
            return web.json_response({"printers": payload_rows, "deliveryEnabled": enabled, "jobNotifications": enabled,
                                      "thumbnail": True, "encryptedPreviews": bool(delivery and delivery.previews), "cameraProxy": True, "webRTC": True}, headers=NO_STORE)
        if isinstance(payload, dict) and set(payload) == {"registration"} and delivery:
            if payload["registration"] is None:
                await delivery.clear()
            elif not await delivery.register(payload["registration"]):
                return web.Response(status=400)
            return web.Response(status=204)
        if not isinstance(payload, dict) or len(payload) != 1:
            return web.Response(status=400)
        operation, key = next(iter(payload.items()))
        if operation == "webRTC":
            try:
                result = await rtc.handle(hass, cameras, key)
                return web.json_response(result, headers=NO_STORE)
            except web.HTTPException as error:
                return web.Response(status=error.status, headers=NO_STORE)
            except HomeAssistantError:
                return web.Response(status=503, headers=NO_STORE)
        if operation not in {"camera", "stream", "snapshot", "thumbnail"} or not isinstance(key, str) or key not in cameras:
            return web.Response(status=404)
        eid = cameras[key]
        if operation == "snapshot":
            state = hass.states.get(eid)
            picture = state.attributes.get("entity_picture") if state else None
            if isinstance(picture, str):
                path = urlsplit(picture)
                domain = eid.partition(".")[0]
                if (not path.scheme and not path.netloc and not path.fragment
                        and path.path == f"/api/{domain}_proxy/{eid}"
                        and any(k == "token" and v for k, v in parse_qsl(path.query))):
                    return web.json_response({"path": picture}, headers=NO_STORE)
            return web.Response(status=404, headers=NO_STORE)
        try:
            async with asyncio.timeout(20):
                if operation == "stream":
                    if not eid.startswith("camera."):
                        return web.Response(status=404)
                    path = await live_stream_path(hass, eid)
                    return web.json_response({"path": path}, headers=NO_STORE)
                provider = image if eid.startswith("image.") else camera
                frame = await provider.async_get_image(hass, eid, timeout=15)
                if operation == "thumbnail":
                    thumb = await hass.async_add_executor_job(widget_thumbnail, frame.content)
                    if thumb is None:
                        return web.Response(status=503, headers=NO_STORE)
                    return web.Response(body=thumb, content_type="image/jpeg", headers=NO_STORE)
                return web.Response(body=frame.content, content_type=frame.content_type, headers=NO_STORE)
        except (HomeAssistantError, TimeoutError, KeyError):
            return web.Response(status=503, headers=NO_STORE)
    entry.async_on_unload(entry.add_update_listener(_reload))
    webhook.async_register(hass, DOMAIN, entry.title, entry.data["hook"], handle,
                           local_only=False, allowed_methods=["POST"])
    return True


async def async_unload_entry(hass, entry):
    webhook.async_unregister(hass, entry.data["hook"])
    return True


async def _reload(hass, entry):
    await hass.config_entries.async_reload(entry.entry_id)


async def async_remove_entry(hass, entry):
    await Store(hass, 1, "printer_pair_monitor." + entry.entry_id, private=True).async_remove()
