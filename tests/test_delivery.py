from pathlib import Path
import sys
import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
try:
    from custom_components.printer_pair_monitor import delivery
    from custom_components.printer_pair_monitor.delivery import groups, valid_registration
except ModuleNotFoundError as exc:
    if exc.name not in {"homeassistant", "aiohttp"}:
        raise
    raise unittest.SkipTest("Home Assistant runtime is required") from exc

A, B = "a"*64, "b"*64
def reg():
    return dict(layout="combined", order=[B,A], start=None, updates={}, alerts=False)


class PreferenceTests(unittest.TestCase):
    def test_selection_matches_mobile_order_and_group(self):
        rows=[dict(id=A,phase="Printing"),dict(id=B,phase="Preparing"),dict(id="c"*64,phase="Printing")]
        device=reg()
        self.assertTrue(valid_registration(device))
        self.assertEqual([r["id"] for r in groups(rows,device)[1]["combined"]],[B,A])
        device["layout"]="separate"
        self.assertEqual(list(groups(rows,device)[1]), [B,A])

    def test_rejects_malformed_tokens_and_registration(self):
        for value in [dict(reg(),start="invalid"),dict(reg(),updates={"else":"11"*32}),dict(reg(),order=["x"]),dict(reg(),alerts=1)]:
            self.assertFalse(valid_registration(value))


class ErrorUpdateTests(unittest.IsolatedAsyncioTestCase):
    async def test_error_only_change_bypasses_unchanged_update_suppression(self):
        row = dict(id=A, name="Workshop", phase="G-code pause", percent=71, minutes=10, camera=False)
        device = reg()
        device["updates"] = {"combined": "11"*32}
        entry = SimpleNamespace(entry_id="fixture", options={"delivery_url": "https://example.invalid", "delivery_grant": "fixture"})
        with patch.object(delivery, "Store"), patch.object(delivery, "async_get_clientsession") as session:
            worker = delivery.Delivery(MagicMock(), entry, lambda hass: ([dict(row)], {}))
            worker.store.async_save = AsyncMock()
            worker.record = {"device": device}
            post = session.return_value.post
            post.return_value.__aenter__.return_value.status = 204
            await worker.flush()
            row["printError"] = True
            await worker.flush()
            await worker.flush()
            row.pop("printError")
            await worker.flush()
            flags = [call.kwargs["json"]["state"]["printers"][0].get("printError", False) for call in post.call_args_list]
            self.assertEqual(flags, [False, True, False])
