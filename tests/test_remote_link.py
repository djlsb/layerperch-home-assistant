import sys
import unittest
from pathlib import Path
from types import SimpleNamespace

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
try:
    from custom_components.printer_pair_monitor.config_flow import device_link
except ModuleNotFoundError as exc:
    if exc.name not in {"homeassistant", "aiohttp"}:
        raise
    raise unittest.SkipTest("Home Assistant test runtime is required") from exc


class RemoteLinkTests(unittest.TestCase):
    def link(self, internal=None, external=None):
        config = SimpleNamespace(api=None, internal_url=internal, external_url=external,
                                 components=set())
        return device_link(SimpleNamespace(config=config), "test-hook")

    def test_external_https_wins_when_both_addresses_exist(self):
        link, guidance = self.link("https://ha.local", "https://home.example.org")
        self.assertEqual(link, "https://home.example.org/api/webhook/test-hook")
        self.assertIn("turn off Wi-Fi", guidance)

    def test_internal_https_link_explains_vpn_requirement(self):
        link, guidance = self.link("https://ha.local", "http://home.example.org")
        self.assertEqual(link, "https://ha.local/api/webhook/test-hook")
        self.assertIn("VPN", guidance)

    def test_http_only_configuration_never_emits_a_device_link(self):
        link, guidance = self.link("http://ha.local", "http://home.example.org")
        self.assertEqual(link, "")
        self.assertIn("trusted HTTPS", guidance)
