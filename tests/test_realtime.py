import sys
import unittest
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from aiohttp import web
from homeassistant.components.camera import WebRTCAnswer
from custom_components.printer_pair_monitor import realtime


class SignalingTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.viewer = realtime.ViewerRTC()
        self.addCleanup(self.viewer.unload)
        self.entity = MagicMock()
        self.entity.camera_capabilities.frontend_stream_types = {"web_rtc"}
        self.entity.async_get_webrtc_client_configuration.return_value.to_frontend_dict.return_value = {"configuration": {}}
        self.cameras = {"one": "camera.workshop", "two": "camera.desk"}
        lookup = patch.object(realtime.camera, "get_camera_from_entity_id", return_value=self.entity)
        lookup.start()
        self.addCleanup(lookup.stop)
        self.key = (await self.call("open"))["session"]

    async def call(self, action, printer="one", **values):
        return await self.viewer.handle(None, self.cameras, dict(action=action, printer=printer, **values))

    async def test_offer_candidates_events_and_cleanup(self):
        async def answer(offer, key, send):
            send(WebRTCAnswer("camera answer"))
        self.entity.async_handle_async_webrtc_offer = answer
        self.entity.async_on_webrtc_candidate = AsyncMock()
        await self.call("offer", session=self.key, sdp="v=0\r\nm=video 9 UDP/TLS/RTP/SAVPF 96\r\na=recvonly\r\n")
        result = await self.call("events", session=self.key, cursor=0)
        self.assertEqual(result, {"events": [{"type":"answer","answer":"camera answer"}]})
        await self.call("candidate", session=self.key, ice={"candidate":"candidate:fixture","sdpMid":"0"})
        self.entity.async_on_webrtc_candidate.assert_awaited_once()
        await self.call("close", session=self.key)
        self.entity.close_webrtc_session.assert_called_with(self.key)
        self.assertFalse(self.viewer.sessions)

    async def test_session_is_bound_to_viewer_and_camera(self):
        with self.assertRaises(web.HTTPNotFound):
            await self.call("close", "two", session=self.key)
        with self.assertRaises(web.HTTPNotFound):
            await realtime.ViewerRTC().handle(None, self.cameras, dict(action="close",printer="one",session=self.key))
        with self.assertRaises(web.HTTPBadRequest):
            await self.call("offer", session=self.key, sdp="m=audio 9 RTP/AVP 8")
        self.entity.camera_capabilities.frontend_stream_types = {"hls"}
        with self.assertRaises(web.HTTPNotFound):
            await self.call("open")
