import unittest
from pathlib import Path
import sys
from types import SimpleNamespace as NS
from unittest.mock import MagicMock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
try:
    from custom_components.printer_pair_monitor import compatible
except ModuleNotFoundError as exc:
    if exc.name not in {"homeassistant", "aiohttp"}:
        raise
    raise unittest.SkipTest("Home Assistant test runtime required") from exc


def sensor(value, unit=None):
    return NS(state=value, attributes={"unit_of_measurement": unit})


class CompatibleTests(unittest.TestCase):
    def test_discover_renamed_snapmaker_or_moonraker(self):
        for domain, keys in [
            ("snapmaker_u1", ["print_state", "print_progress", "time_remaining", "webcam"]),
            ("moonraker", ["print_state", "progress", "print_time_left", "front_0"]),
        ]:
            with self.subTest(domain=domain):
                ids = ["sensor.job", "sensor.percent", "sensor.time", "camera.chamber", "camera.thumbnail"]
                entries = [NS(platform=domain, unique_id="fixture_"+key, translation_key=None,
                              disabled_by=None, entity_id=eid) for key, eid in zip(keys + ["thumbnail"], ids)]
                device = NS(id="fake-registry-id", disabled_by=None, identifiers={(domain, "fixture")},
                            name="Workshop printer", name_by_user=None)
                hass = MagicMock()
                hass.config_entries.async_entries.side_effect = lambda provider: [NS(entry_id="test-entry")] if provider == domain else []
                hass.states.get.side_effect = dict(zip(ids, [sensor("printing"), sensor("0", "%"),
                    sensor("0.5", "h"), sensor("idle"), sensor("idle")])).get
                registry = NS(devices={"unrelated": NS(id="other", disabled_by=None, identifiers={("foreign", "child", "identifier")}), device.id: device})
                with patch("homeassistant.helpers.device_registry.async_entries_for_config_entry", return_value=[device]), \
                        patch.object(compatible.er, "async_entries_for_device", return_value=entries):
                    rows, cameras = compatible.collect(hass, registry, None, None, [], {}, {})
                self.assertEqual((rows[0]["phase"], rows[0]["percent"], rows[0]["minutes"]), ("Printing", 0, 30))
                self.assertEqual(list(cameras.values()), ["camera.chamber"])

    def test_manual_viewer_camera_isolation_and_missing_estimate(self):
        hass, registry = MagicMock(), MagicMock()
        registry.async_get.return_value = None
        hass.states.get.side_effect = {"sensor.job":sensor("paused"), "binary_sensor.fault":sensor("on"),
                                      "camera.chamber":sensor("idle")}.get
        sub = NS(subentry_type="printer", title="Mapped printer", unique_id="fixture",
                 data={"status":"sensor.job", "camera":"camera.chamber", "error":"binary_sensor.fault"})
        devices = NS(devices={})
        rows, cams = compatible.collect(hass, devices, registry, NS(subentries={"fixture":sub}), [], {}, {})
        self.assertEqual((rows[0]["phase"], rows[0]["minutes"], rows[0]["percent"]), ("Fault pause",None,None))
        self.assertEqual(list(cams.values()), ["camera.chamber"])
        self.assertEqual(compatible.collect(hass, devices, registry, NS(subentries={}), [], {}, {}), ([],{}))

    def test_job_filename_only_for_current_print(self):
        from custom_components.printer_pair_monitor.model import normalize
        for state, filename, expected in [
            ("running", "folder/test.3mf", "test.3mf"),
            ("pause", r"jobs\part.gcode", "part.gcode"),
            ("idle", "old.gcode", None), ("running", "unavailable", None),
        ]:
            row = normalize("FIXTURE", "Printer", {"print_status":state, "gcode_file":filename}, None, 0, 1)
            self.assertEqual(row.get("jobFile"), expected)
        hass = MagicMock()
        hass.states.get.side_effect = {"sensor.status":sensor("printing"), "sensor.file":sensor("/model/gear.gcode")}.get
        row, _ = compatible.job_row(hass, "fixture", "Printer", {"status":"sensor.status","file":"sensor.file"})
        self.assertEqual(row["jobFile"], "gear.gcode")
