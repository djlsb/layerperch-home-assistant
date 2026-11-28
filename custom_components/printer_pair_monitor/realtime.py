"""Per-viewer WebRTC signaling for the cameras exposed by its device link."""
import asyncio
import secrets

from aiohttp import web
from homeassistant.components import camera
from homeassistant.components.camera.const import StreamType
from homeassistant.core import callback
from homeassistant.exceptions import HomeAssistantError
from webrtc_models import RTCIceCandidateInit


class Session:
    def __init__(self, entity, eid, dispose):
        self.entity = entity
        self.eid = eid
        self.key = secrets.token_urlsafe(24)
        self.events = []
        self.changed = asyncio.Event()
        self.offered = False
        self.candidates = 0
        self.dispose = dispose
        self.timer = None
        self.touch()

    def touch(self):
        if self.timer:
            self.timer.cancel()
        self.timer = asyncio.get_running_loop().call_later(60, self.dispose, self.key)

    @callback
    def receive(self, message):
        if len(self.events) >= 96:
            self.dispose(self.key)
            return
        self.events.append(message.as_dict())
        self.changed.set()


class ViewerRTC:
    def __init__(self):
        self.sessions = {}

    def close(self, key):
        if session := self.sessions.pop(key, None):
            session.timer.cancel()
            session.changed.set()
            session.entity.close_webrtc_session(key)

    def unload(self):
        for key in list(self.sessions):
            self.close(key)

    async def handle(self, hass, cameras, body):
        if not isinstance(body, dict) or not isinstance(body.get("printer"), str):
            raise web.HTTPBadRequest()
        eid = cameras.get(body["printer"])
        if not eid or not eid.startswith("camera."):
            raise web.HTTPNotFound()
        action = body.get("action")
        if action == "open":
            entity = camera.get_camera_from_entity_id(hass, eid)
            if StreamType.WEB_RTC not in entity.camera_capabilities.frontend_stream_types:
                raise web.HTTPNotFound()
            if len(self.sessions) >= 16:
                raise web.HTTPTooManyRequests()
            config = entity.async_get_webrtc_client_configuration().to_frontend_dict()
            session = Session(entity, eid, self.close)
            self.sessions[session.key] = session
            return {"session": session.key, **config}

        key = body.get("session")
        session = self.sessions.get(key) if isinstance(key, str) else None
        if session is None or session.eid != eid:
            raise web.HTTPNotFound()
        session.touch()
        if action == "close":
            self.close(key)
            return {}
        if action == "offer":
            offer = body.get("sdp")
            if not isinstance(offer, str) or len(offer) > 30000 or session.offered:
                raise web.HTTPBadRequest()
            sections = offer.replace("\r\n", "\n").split("\nm=")[1:]
            video = [part for part in sections if part.startswith("video ")]
            if (len(video) != 1 or "a=recvonly" not in video[0].splitlines()
                    or any(line in {"a=sendonly", "a=sendrecv"} for line in video[0].splitlines())
                    or any(not part.startswith(("video ", "application ")) for part in sections)):
                raise web.HTTPBadRequest()
            session.offered = True
            try:
                async with asyncio.timeout(12):
                    await session.entity.async_handle_async_webrtc_offer(offer, key, session.receive)
                    if key not in self.sessions:
                        session.entity.close_webrtc_session(key)
            except (TimeoutError, HomeAssistantError):
                self.close(key)
                raise web.HTTPServiceUnavailable() from None
            return {}
        if action == "candidate" and session.offered:
            ice = body.get("ice")
            if not isinstance(ice, dict) or not isinstance(ice.get("candidate"), str) or len(ice["candidate"]) > 2048 or session.candidates >= 96:
                raise web.HTTPBadRequest()
            try:
                candidate = RTCIceCandidateInit.from_dict(ice)
            except (TypeError, ValueError, KeyError):
                raise web.HTTPBadRequest() from None
            session.candidates += 1
            await session.entity.async_on_webrtc_candidate(key, candidate)
            return {}
        if action == "events" and session.offered:
            cursor = body.get("cursor")
            if type(cursor) is not int or not 0 <= cursor <= len(session.events):
                raise web.HTTPBadRequest()
            if cursor == len(session.events):
                session.changed.clear()
                try:
                    async with asyncio.timeout(12):
                        await session.changed.wait()
                except TimeoutError:
                    pass
            return {"events": session.events[cursor:]}
        raise web.HTTPBadRequest()
