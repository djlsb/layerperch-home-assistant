from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest import IsolatedAsyncioTestCase, SkipTest

try:
    from homeassistant.components.blueprint.models import Blueprint
    from homeassistant.components.blueprint.schemas import BLUEPRINT_SCHEMA
    from homeassistant.components.mobile_app.device_action import ACTION_SCHEMA
    from homeassistant.core import HomeAssistant, State
    from homeassistant.helpers.template import Template
    from homeassistant.util import yaml
except ModuleNotFoundError as exc:
    if exc.name != "homeassistant":
        raise
    raise SkipTest("Home Assistant runtime is required") from exc


class PrintFinishedBlueprintTests(IsolatedAsyncioTestCase):
    async def test_companion_notification_for_each_finished_printer(self):
        path = Path(__file__).resolve().parents[1] / "blueprints" / "print_finished.yaml"
        doc = yaml.load_yaml(str(path))
        Blueprint(doc, schema=BLUEPRINT_SCHEMA, expected_domain="automation")
        device = "b" * 32
        config = yaml.substitute(doc, {"job_status": ["sensor.first", "sensor.second"], "recipient": device})
        self.assertEqual(config["triggers"][0]["entity_id"], ["sensor.first", "sensor.second"])
        with TemporaryDirectory() as root:
            hass = HomeAssistant(root)
            self.assertEqual(ACTION_SCHEMA(config["actions"][0])["device_id"], device)
            condition = Template(config["conditions"][0]["value_template"], hass)
            for old, new, expected in [
                ("running", "finish", True), ("paused", "completed", True),
                ("Printing", "Done", True), ("unavailable", "finish", False),
                ("finish", "finish", False), ("printing", "idle", False),
                ("printing", "failed", False), ("printing", "cancelled", False),
            ]:
                trigger = SimpleNamespace(from_state=State("sensor.first", old),
                                          to_state=State("sensor.first", new))
                self.assertEqual(condition.async_render({"trigger": trigger}), expected, (old, new))
