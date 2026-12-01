import io
import json
from pathlib import Path
import sys
from types import SimpleNamespace as NS
import unittest
from unittest.mock import AsyncMock, MagicMock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
try:
    from custom_components import printer_pair_monitor as bridge
except ModuleNotFoundError as exc:
    if exc.name != "homeassistant" and exc.name != "aiohttp":
        raise
    raise unittest.SkipTest("Home Assistant test runtime is required") from exc


class BridgeTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.hass = MagicMock()
        self.entries = [NS(data={"serial": s}, entry_id=str(i)) for i, s in enumerate(("FIXTURE_A", "FIXTURE_B"))]
        self.hass.config_entries.async_entries.return_value = self.entries
        self.registry = MagicMock()
        self.registry.async_get_device_by_identifier.side_effect = lambda identity, entry: NS(
            id=entry, name_by_user=None, name="Same name", model="Printer", disabled_by=None)
        self.entities = {}
        self.states = {}
        for entry in self.entries:
            rows = []
            for key, domain, state in [("print_status", "sensor", "running"), ("print_progress", "sensor", "0"),
                                       ("remaining_time", "sensor", "1"), ("camera", "camera", "idle" if entry.entry_id == "0" else "unavailable"),
                                       ("camera", "switch", "on"), ("subtask_name", "sensor", "Garden / Tray"),
                                       ("gcode_file", "sensor", "/Metadata/plate_1.gcode"), ("cover_image", "image", "2026-01-01")]:
                eid = f"{domain}.renamed_{entry.entry_id}_{len(rows)}"
                rows.append(NS(platform="bambu_lab", disabled_by=None, unique_id=entry.data["serial"]+"_"+key, entity_id=eid))
                self.states[eid] = NS(state=state, attributes={"unit_of_measurement":"h"},
                                      last_changed=NS(timestamp=lambda: 1.0))
            self.entities[entry.entry_id]=rows
        self.hass.states.get.side_effect = self.states.get
        patches = [patch.object(bridge.dr, "async_get", return_value=self.registry),
                   patch.object(bridge.er, "async_get"),
                   patch.object(bridge.er, "async_entries_for_device", side_effect=lambda _, d: self.entities[d])]
        for item in patches:
            item.start()
            self.addCleanup(item.stop)

    def test_registry_identity_renames_and_independent_camera_capability(self):
        rows, cameras = bridge.discover(self.hass)
        self.assertEqual([r["percent"] for r in rows], [0, 0])
        self.assertEqual([r["minutes"] for r in rows], [60, 60])
        self.assertNotEqual(rows[0]["id"],rows[1]["id"])
        self.assertEqual([r["camera"] for r in rows], [True, False])
        self.assertEqual(len(cameras), 1)

    async def test_camera_timeout_is_bounded_and_other_printers_stay_visible(self):
        with patch.object(bridge.webhook, "async_register") as register:
            await bridge.async_setup_entry(self.hass, NS(title="test", data={"hook":"fixture"}, options={}, async_on_unload=MagicMock(), add_update_listener=MagicMock()))
            handle = register.call_args.args[4]
        async def call(body):
            return await handle(self.hass, "fixture", NS(json=AsyncMock(return_value=body),content_length=100))
        fleet = json.loads((await call({})).body)["printers"]
        self.assertEqual((await call({"camera":fleet[1]["id"]})).status, 404)
        with patch.object(bridge.camera, "async_get_image", new=AsyncMock(side_effect=TimeoutError)):
            self.assertEqual((await call({"camera":fleet[0]["id"]})).status, 503)
        self.assertEqual(len(json.loads((await call({})).body)["printers"]), 2)
        self.assertEqual((await call({"camera":"arbitrary HA entity"})).status, 404)

    async def test_thumbnail_returns_only_a_small_jpeg(self):
        from PIL import Image
        with patch.object(bridge.webhook, "async_register") as register:
            await bridge.async_setup_entry(self.hass, NS(title="test", data={"hook":"fixture"}, options={},
                async_on_unload=MagicMock(), add_update_listener=MagicMock()))
            handle = register.call_args.args[4]
        async def call(body):
            return await handle(self.hass, "fixture", NS(json=AsyncMock(return_value=body), content_length=80))
        fleet = json.loads((await call({})).body)
        self.assertTrue(fleet["thumbnail"])
        key = fleet["printers"][0]["id"]
        source = io.BytesIO()
        Image.effect_noise((1920, 1080), 115).convert("RGB").save(source, "JPEG", quality=96)
        frame = NS(content=source.getvalue(), content_type="image/jpeg")
        self.hass.async_add_executor_job = AsyncMock(side_effect=lambda fn, arg: fn(arg))
        with patch.object(bridge.camera, "async_get_image", new=AsyncMock(return_value=frame)):
            original = await call({"camera": key})
            self.assertEqual(original.body, frame.content)
            thumb = await call({"thumbnail": key})
            self.assertEqual(thumb.content_type, "image/jpeg")
            self.assertLessEqual(len(thumb.body), 12*1024)
            with Image.open(io.BytesIO(thumb.body)) as image:
                self.assertEqual(image.format, "JPEG")
                self.assertLessEqual(max(image.size), 240)
            frame.content = b"unreadable source"
            self.assertEqual((await call({"thumbnail": key})).status, 503)
            self.assertEqual((await call({"thumbnail": "unknown"})).status, 404)

    async def test_bambu_stream_uses_arrival_timestamps_even_after_a_snapshot(self):
        entity = NS(stream_options={}, stream=NS(pyav_options={}))
        bridge.er.async_get.return_value.async_get.return_value.platform = "bambu_lab"
        with patch.object(bridge.camera, "get_camera_from_entity_id", return_value=entity), \
                patch.object(bridge.camera, "async_request_stream", new=AsyncMock(return_value="/api/hls/fixture")):
            self.assertEqual(await bridge.live_stream_path(self.hass, "camera.workshop"), "/api/hls/fixture")
            self.assertTrue(entity.stream_options["use_wallclock_as_timestamps"])
            self.assertEqual(entity.stream.pyav_options, {"use_wallclock_as_timestamps": "1"})
            bridge.er.async_get.return_value.async_get.return_value.platform = "moonraker"
            entity.stream_options.clear()
            entity.stream = None
            await bridge.live_stream_path(self.hass, "camera.workshop")
            self.assertEqual(entity.stream_options, {})

    async def test_snapshot_returns_scoped_ha_camera_proxy(self):
        with patch.object(bridge.webhook, "async_register") as register:
            await bridge.async_setup_entry(self.hass, NS(title="test", data={"hook":"fixture"}, options={}, async_on_unload=MagicMock(), add_update_listener=MagicMock()))
            handle = register.call_args.args[4]
        async def call(body):
            return await handle(self.hass, "fixture", NS(json=AsyncMock(return_value=body), content_length=100))
        fleet = json.loads((await call({})).body)
        self.assertTrue(fleet["cameraProxy"])
        row = fleet["printers"][0]
        self.assertEqual((row["taskName"], row["jobFile"]), ("Garden / Tray", "Garden / Tray"))
        eid = next(e.entity_id for e in self.entities["0"] if e.entity_id.startswith("camera."))
        path = f"/api/camera_proxy/{eid}?token=fixture"
        self.states[eid].attributes["entity_picture"] = path
        response = await call({"snapshot": row["id"]})
        self.assertEqual(json.loads(response.body), {"path": path})
        self.assertEqual(response.headers["Cache-Control"], "no-store")
        self.states[eid].attributes["entity_picture"] = "/api/camera_proxy/camera.unrelated?token=fixture"
        self.assertEqual((await call({"snapshot": row["id"]})).status, 404)
        self.assertEqual((await call({"snapshot": eid})).status, 404)

    async def test_viewer_options_reload_cleans_up_without_returning_a_worker(self):
        callbacks = []
        self.hass.data = {}
        entry = NS(entry_id="fixture", title="test", data={"hook": "test"},
                   options={"delivery_url": "https://example.invalid", "delivery_grant": "fixture"},
                   async_on_unload=callbacks.append, add_update_listener=lambda _: lambda: None)
        with patch.object(bridge.Delivery, "load", new=AsyncMock()), \
                patch.object(bridge.webhook, "async_register"), \
                patch.object(bridge.webhook, "async_unregister", return_value=None), \
                patch.object(bridge, "async_track_time_interval", return_value=lambda: None):
            for _ in range(2):
                await bridge.async_setup_entry(self.hass, entry)
                self.assertIn(entry.entry_id, self.hass.data[bridge.DOMAIN])
                await bridge.async_unload_entry(self.hass, entry)
                while callbacks:
                    self.assertIsNone(callbacks.pop()())
                self.assertEqual(self.hass.data[bridge.DOMAIN], {})
