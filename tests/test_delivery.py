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
    async def test_partial_activity_registration_preserves_only_same_phones_enabled_alerts(self):
        start, alert = "11"*32, "22"*32
        registered = dict(reg(), start=start, alerts=True, notification=alert)
        with patch.object(delivery, "Store"):
            worker = delivery.Delivery(MagicMock(), SimpleNamespace(entry_id="fixture", data={"hook": "7"*64}), None)
            worker.store.async_save = AsyncMock()
            partial = dict(reg(), start=start, alerts=True, updates={"combined": "33"*32})
            await worker.register(registered)
            await worker.register(partial)
            self.assertEqual(worker.record["device"], dict(partial, notification=alert))
            for changed in (dict(partial, alerts=False), dict(partial, start="44"*32), dict(partial, start=None)):
                await worker.register(registered)
                await worker.register(changed)
                self.assertNotIn("notification", worker.record["device"])
            await worker.register(registered)
            await worker.register(dict(partial, notification="55"*32))
            self.assertEqual(worker.record["device"]["notification"], "55"*32)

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

    async def test_phone_asleep_two_finishes_retry_and_next_job(self):
        rows = [dict(id=key, name=name, phase="Printing", percent=p, minutes=60, camera=False)
                for key, name, p in [(A, "Workshop", 20), (B, "Studio", 40)]]
        registration = dict(reg(), alerts=True, start="22"*32, updates={"combined": "11"*32})
        entry = SimpleNamespace(entry_id="fixture", options={"delivery_url": "https://example.invalid",
                                                           "delivery_grant": "fixture"})
        with patch.object(delivery, "Store"), patch.object(delivery, "async_get_clientsession") as session:
            worker = delivery.Delivery(MagicMock(), entry, lambda hass: (rows, {}))
            worker.store.async_save = AsyncMock()
            await worker.register(registration)
            post = session.return_value.post
            result = post.return_value.__aenter__.return_value
            result.status = 204
            await worker.flush()
            rows[0].update(phase="Done", percent=100, minutes=0)
            await worker.flush()
            first = post.call_args.kwargs["json"]
            self.assertEqual(first["event"], "update")
            self.assertEqual([r["id"] for r in first["state"]["printers"]], [B, A])
            self.assertEqual(first["notices"], [{"name": "Workshop", "phase": "Done"}])
            rows[1].update(phase="Done", percent=100, minutes=0)
            result.status = 503
            await worker.flush()
            result.status = 204
            await worker.flush()
            end = post.call_args.kwargs["json"]
            self.assertEqual(end["event"], "end")
            self.assertEqual(end["notices"], [{"name": "Studio", "phase": "Done"}])
            self.assertEqual([r["phase"] for r in end["state"]["printers"]], ["Done", "Done"])
            self.assertEqual(end["token"], "11"*32)
            await worker.flush()
            self.assertEqual(post.call_count, 4)
            rows[0].update(phase="Printing", percent=0, minutes=15)
            await worker.flush()
            self.assertEqual(post.call_args.kwargs["json"]["event"], "start")
            self.assertEqual(post.call_args.kwargs["json"]["token"], "22"*32)

    async def test_verification_follows_token_rotation_and_revocation(self):
        import hashlib
        token1, token2 = "33"*32, "44"*32
        def digest(token):
            return hashlib.sha256(bytes.fromhex(token)).hexdigest()
        with patch.object(delivery, "Store"):
            worker = delivery.Delivery(MagicMock(), SimpleNamespace(entry_id="fixture", data={"hook": "7"*64}), None)
            worker.store.async_save = AsyncMock()
            worker.store.async_remove = AsyncMock()
            for token in (token1, token2):
                await worker.register(dict(reg(), updates={"combined": token}))
                self.assertTrue(worker.has_token(digest(token)))
            self.assertFalse(worker.has_token(digest(token1)))
            await worker.clear()
            self.assertFalse(worker.has_token(digest(token2)))

    async def test_alerts_without_an_activity_and_retry(self):
        device = dict(reg(), alerts=True, notification="55"*32)
        rows = [dict(id=key,name=key[:1],phase="Idle",taskName="Fixture") for key in (A,B)]
        with patch.object(delivery, "Store"):
            worker = delivery.Delivery(MagicMock(), SimpleNamespace(entry_id="fixture", data={"hook": "7"*64}), None)
            worker.store.async_save = AsyncMock()
            worker.post = AsyncMock(return_value=204)
            await worker.register(device)
            self.assertTrue(worker.has_token(delivery.hashlib.sha256(bytes.fromhex(device["notification"])).hexdigest(), "notification"))
            self.assertFalse(worker.has_token(delivery.hashlib.sha256(bytes.fromhex(device["notification"])).hexdigest()))
            await worker.notify_jobs(None,device,rows,1)
            worker.post.assert_not_awaited()
            rows[0]["phase"]="Preparing"
            await worker.notify_jobs(None,device,rows,2)
            rows[0]["phase"]="Printing"
            rows[1]["phase"]="Printing"
            await worker.notify_jobs(None,device,rows,3)
            rows[0]["phase"]="Offline"
            await worker.notify_jobs(None,device,rows,4)
            rows[0]["phase"]="Done"
            worker.post.return_value=503
            await worker.notify_jobs(None,device,rows,5)
            worker.post.return_value=204
            rows[1]["phase"]="Done"
            await worker.notify_jobs(None,device,rows,6)
            await worker.notify_jobs(None,device,rows,7)
            notices=[c.args[1]["notice"] for c in worker.post.await_args_list]
            self.assertEqual([(n["name"],n["phase"]) for n in notices],
                             [("a","Started"),("b","Started"),("a","Done"),("a","Done"),("b","Done")])
            self.assertEqual(notices[2]["id"],notices[3]["id"])
            self.assertEqual(worker.record["pending_notices"],[])

    async def test_late_title_pause_reason_finish_and_next_unnamed_job(self):
        import base64
        import hmac
        from cryptography.hazmat.primitives.ciphers.aead import AESGCM

        hook = "7" * 64
        device = dict(reg(), alerts=True, notification="55"*32)
        row = dict(id=A, name="Workshop", phase="Idle")
        with patch.object(delivery, "Store"):
            worker = delivery.Delivery(MagicMock(), SimpleNamespace(entry_id="sample", data={"hook":hook}), None)
        worker.store.async_save = AsyncMock()
        worker.post = AsyncMock(return_value=204)

        async def sample(when, phase, **fields):
            await worker.notify_jobs(None, device, [dict(row, phase=phase, **fields)], when)

        await sample(1, "Idle")
        await sample(2, "Preparing")
        worker.post.assert_not_awaited()
        await sample(3, "Printing", taskName="Gear case")
        await sample(4, "Fault pause", pauseReason="Filament ran out")
        await sample(5, "Offline")
        worker.post.return_value = 503
        await sample(6, "Stopped")
        worker.post.return_value = 204
        await sample(7, "Stopped")
        await sample(8, "Printing")
        await sample(9, "Printing")
        await sample(10, "Done")

        notices = [c.args[1]["notice"] for c in worker.post.await_args_list]
        self.assertEqual([n["phase"] for n in notices], ["Started","Fault pause","Stopped","Stopped","Started","Done"])
        viewer = hmac.digest(hook.encode(), b"LayerPerch camera thumbnail v1", "sha256")
        box = AESGCM(hmac.digest(viewer, b"LayerPerch notification detail v1", "sha256"))
        for n, expected in zip(notices, ["Gear case", "Gear case · Filament ran out", "Gear case"]):
            blob = base64.b64decode(n["detail"])
            aad = f"LayerPerch notice v1:{n['printer']}:{n['id']}:{n['phase']}".encode()
            self.assertEqual(box.decrypt(blob[:12], blob[12:], aad).decode(), expected)
        self.assertEqual(notices[2], notices[3])
        self.assertNotIn("detail", notices[4])
        self.assertNotIn("detail", notices[5])
        self.assertNotIn("Gear case", str(notices))

    async def test_hour_of_changing_estimates_and_photos_and_immediate_resume(self):
        row = dict(id=A, name="Studio", phase="Printing", percent=10, minutes=121, camera=True)
        with patch.object(delivery, "Store"), patch.object(delivery, "async_get_clientsession"):
            worker = delivery.Delivery(MagicMock(), SimpleNamespace(entry_id="sample"), lambda hass: ([row], {}))
            worker.store.async_save = AsyncMock()
            worker.post = AsyncMock(return_value=204)
            worker.previews = MagicMock()
            worker.record["device"] = dict(reg(), updates={"combined": "11"*32})
            for tick in range(120):
                at = 10000 + 30*tick
                worker.previews.frames = {A: ("digest", at, str(tick))}
                row.update(percent=10+tick//2, minutes=121-tick)
                with patch.object(delivery.time, "time", return_value=at):
                    await worker.flush()
            pushes = [c.args[1] for c in worker.post.await_args_list]
            self.assertEqual(len(pushes), 60)
            self.assertEqual([p["state"]["printers"][0]["sealedPreview"] for p in pushes],
                             [str(i) for i in range(0, 120, 2)])
            self.assertEqual(sum(p["transition"] for p in pushes), 1)
            with patch.object(delivery.time, "time", return_value=at+1):
                for phase in ("Fault pause", "Printing"):
                    row["phase"] = phase
                    await worker.flush()
                    self.assertTrue(worker.post.await_args.args[1]["transition"])
            self.assertEqual(worker.post.await_count, 62)

    async def test_expired_start_not_replayed_and_other_printer_can_deliver(self):
        rows = [dict(id=k, name=k[:1], phase="Idle", taskName="Fixture") for k in (A, B)]
        device = dict(reg(), alerts=True, notification="11"*32)
        with patch.object(delivery, "Store"):
            worker = delivery.Delivery(MagicMock(), SimpleNamespace(entry_id="fixture", data={"hook": A}), None)
            worker.store.async_save = AsyncMock()
            worker.post = AsyncMock(side_effect=[503, 204])
            await worker.notify_jobs(None, device, rows, 100)
            for row in rows:
                row["phase"] = "Printing"
            await worker.notify_jobs(None, device, rows, 130)
            self.assertEqual([p["printer"] for p in worker.record["pending_notices"]], [A])
            await worker.notify_jobs(None, device, rows, 311)
            self.assertEqual(worker.record["pending_notices"], [])
            self.assertEqual(worker.post.await_count, 2)

    async def test_restart_at_zero_uses_priority_once_and_retries_on_failure(self):
        rows = [dict(id=key, name=name, phase="Printing", percent=p, minutes=60, camera=False)
                for key, name, p in [(A, "Workshop", 45), (B, "Studio", 28)]]
        entry = SimpleNamespace(entry_id="fixture", options={})
        device = dict(reg(), order=[A,B], updates={"combined":"11"*32}, alerts=True, notification="22"*32)
        with patch.object(delivery, "Store"), patch.object(delivery, "async_get_clientsession"):
            worker = delivery.Delivery(MagicMock(), entry, lambda hass: (rows, {}))
            worker.store.async_save = AsyncMock()
            worker.post = AsyncMock(return_value=204)
            await worker.register(device)
            await worker.flush()
            rows[0].update(percent=0, minutes=472)
            rows[1].update(percent=80, minutes=41)
            worker.post.return_value = 503
            await worker.flush()
            worker.post.return_value = 204
            await worker.flush()
            rows[1]["percent"] = 81
            await worker.flush()
            pushes = [c.args[1] for c in worker.post.await_args_list]
            self.assertEqual([p["transition"] for p in pushes], [True, True, True])
            self.assertEqual([r["percent"] for r in pushes[2]["state"]["printers"]], [0,80])
            self.assertFalse(any(p["alert"] for p in pushes))

    async def test_accepted_start_waits_for_the_card_token(self):
        rows = [dict(id=k, name=k[0], phase="Printing", percent=1, minutes=30, camera=False) for k in (A, B)]
        device = dict(reg(), start="12"*32)
        with patch.object(delivery, "Store"), patch.object(delivery, "async_get_clientsession"), patch.object(delivery.time, "time") as now:
            worker = delivery.Delivery(MagicMock(), SimpleNamespace(entry_id="fixture", options={}), lambda hass: (rows, {}))
            worker.store.async_save = AsyncMock()
            worker.post = AsyncMock(return_value=503)
            await worker.register(device)
            now.return_value = 1000
            await worker.flush()
            worker.post.return_value = 204
            await worker.flush()  # retry a rejected start
            device["start"] = "56"*32
            now.return_value += 7200
            await worker.flush()  # no repeat after two hours or a token rotation
            rows[0]["phase"] = rows[1]["phase"] = "Offline"
            await worker.flush()
            rows[0]["phase"] = "Printing"
            await worker.flush()
            self.assertEqual(worker.post.await_count, 2)
            device["updates"] = {"combined":"34"*32}
            await worker.flush()
            self.assertEqual(worker.post.await_args.args[1]["event"], "update")
            rows[0]["phase"] = rows[1]["phase"] = "Done"
            await worker.flush()
            self.assertEqual(worker.post.await_args.args[1]["event"], "end")
            rows[0]["phase"] = "Printing"
            await worker.flush()
            self.assertEqual(worker.post.await_args.args[1]["event"], "start")
            now.return_value += delivery.ACTIVITY_LIFETIME
            await worker.flush()  # a long-running group can outlive its card
            self.assertEqual(worker.post.await_count, 6)

    async def test_long_print_retires_old_card_before_starting_its_replacement(self):
        rows = [dict(id=A, name="Bench", phase="Fault pause", percent=66, minutes=160, camera=False)]
        old_token, new_token = "11"*32, "33"*32
        device = dict(reg(), start="22"*32, updates={"combined": old_token})
        with patch.object(delivery, "Store"), patch.object(delivery, "async_get_clientsession"), patch.object(delivery.time, "time") as now:
            worker = delivery.Delivery(MagicMock(), SimpleNamespace(entry_id="fixture", options={}), lambda hass: (rows, {}))
            worker.store.async_save = AsyncMock()
            worker.post = AsyncMock(return_value=204)
            now.return_value = 10000
            await worker.register(dict(device))
            await worker.flush()
            now.return_value += delivery.RENEW_AFTER - 60
            rows[0].update(phase="Printing", percent=70)
            rows.append(dict(id=B, name="Studio", phase="Printing", percent=13, minutes=190, camera=False))
            await worker.flush()
            now.return_value += 60
            worker.post.return_value = 503
            await worker.flush()
            self.assertEqual(worker.record["device"]["updates"], {"combined":old_token})
            self.assertEqual(worker.post.await_args.args[1]["event"], "end")
            worker.post.side_effect = [204,503]
            await worker.flush()
            end, start = [c.args[1] for c in worker.post.await_args_list[-2:]]
            self.assertEqual((end["event"],end["discard"],end["token"]), ("end",True,old_token))
            self.assertEqual((start["event"],start["renewal"],start["token"]), ("start",True,device["start"]))
            self.assertFalse(start["alert"])
            self.assertEqual(sorted(r["percent"] for r in start["state"]["printers"]), [13,70])
            worker.post.side_effect = None
            worker.post.return_value = 204
            await worker.register(device)  # A late phone callback may still name the retired card.
            self.assertFalse(worker.record["device"]["updates"])
            await worker.flush()
            self.assertTrue(worker.post.await_args.args[1]["renewal"])
            await worker.register(dict(device, updates={"combined":new_token}))
            await worker.flush()
            self.assertEqual((worker.post.await_args.args[1]["event"],worker.post.await_args.args[1]["token"]),
                             ("update",new_token))
            self.assertEqual(worker.record["sent"]["combined"]["started_at"], now.return_value)
