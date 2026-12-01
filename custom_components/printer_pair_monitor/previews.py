"""Small viewer-encrypted stills for active printer cards."""
import asyncio
import base64
import hashlib
import hmac
import io
import os
import time

from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from PIL import Image, ImageOps
from homeassistant.components import camera, image
from homeassistant.exceptions import HomeAssistantError


def widget_thumbnail(content):
    """Bound both image dimensions and transfer size before a still leaves HA."""
    try:
        with Image.open(io.BytesIO(content)) as source:
            source.thumbnail((240, 240))
            frame = ImageOps.exif_transpose(source).convert("RGB")
        for edge, quality in ((240, 65), (160, 48), (96, 36)):
            frame.thumbnail((edge, edge), Image.Resampling.LANCZOS)
            output = io.BytesIO()
            frame.save(output, "JPEG", quality=quality)
            if output.tell() <= 12 * 1024:
                return output.getvalue()
    except (OSError, ValueError, Image.DecompressionBombError):
        pass
    return None


def seal_frame(hook, printer, content, received, previous_digest):
    digest = hashlib.sha256(content).digest()
    if digest == previous_digest:
        return None
    with Image.open(io.BytesIO(content)) as source:
        source.thumbnail((88, 48))
        frame = ImageOps.exif_transpose(source).convert("RGB")
    for size, quality in ((88, 58), (72, 42), (52, 34), (40, 25)):
        frame.thumbnail((size, size), Image.Resampling.LANCZOS)
        output = io.BytesIO()
        frame.save(output, "JPEG", quality=quality, optimize=True)
        jpeg = output.getvalue()
        if len(jpeg) <= 715:
            key = hmac.digest(hook.encode("ascii"), b"LayerPerch camera thumbnail v1", "sha256")
            nonce = os.urandom(12)
            cipher = AESGCM(key).encrypt(nonce, received.to_bytes(8, "big") + jpeg,
                                          ("LayerPerch camera v1:" + printer).encode())
            return digest, received, base64.b64encode(nonce + cipher).decode("ascii")
    return None


class Previews:
    def __init__(self, hass, entry):
        self.hass, self.entry = hass, entry
        self.frames = {}
        self.tasks = {}
        self.attempts = {}
        self.slots = asyncio.Semaphore(3)

    def select(self, sources):
        for key in set(self.attempts) - sources.keys():
            self.attempts.pop(key)
            self.frames.pop(key, None)
            if task := self.tasks.pop(key, None):
                task.cancel()
        for key, entity in sources.items():
            if key in self.tasks or time.monotonic() - self.attempts.get(key, float("-inf")) < 59:
                continue
            self.attempts[key] = time.monotonic()
            self.tasks[key] = self.entry.async_create_background_task(
                self.hass, self.capture(key, entity), "LayerPerch thumbnail")

    async def capture(self, key, entity):
        try:
            async with self.slots, asyncio.timeout(18):
                provider = image if entity.startswith("image.") else camera
                shot = await provider.async_get_image(self.hass, entity, timeout=15)
                previous = self.frames.get(key)
                frame = await self.hass.async_add_executor_job(
                    seal_frame, self.entry.data["hook"], key, shot.content,
                    int(time.time()), previous[0] if previous else None)
                if frame:
                    self.frames[key] = frame
        except (HomeAssistantError, TimeoutError, OSError, KeyError, ValueError, Image.DecompressionBombError):
            pass
        finally:
            if self.tasks.get(key) is asyncio.current_task():
                self.tasks.pop(key)

    def close(self):
        self.select({})
