import base64
import hmac
import io
from pathlib import Path
import sys
import unittest

from PIL import Image
from cryptography.exceptions import InvalidTag
from cryptography.hazmat.primitives.ciphers.aead import AESGCM

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from custom_components.printer_pair_monitor.previews import seal_frame


class PreviewTests(unittest.TestCase):
    def test_frame_size_time_encryption_and_unchanged_image(self):
        output = io.BytesIO()
        Image.effect_noise((600, 400), 100).convert("RGB").save(output, "JPEG")
        source = output.getvalue()
        hook = "10" * 32
        digest, _, blob = seal_frame(hook, "fixture", source, 1234, None)
        self.assertLessEqual(len(blob), 1024)
        self.assertIsNone(seal_frame(hook, "fixture", source, 2345, digest))
        key = hmac.digest(hook.encode(), b"LayerPerch camera thumbnail v1", "sha256")
        wire = base64.b64decode(blob)
        aad = b"LayerPerch camera v1:fixture"
        plain = AESGCM(key).decrypt(wire[:12], wire[12:], aad)
        self.assertEqual(int.from_bytes(plain[:8], "big"), 1234)
        with Image.open(io.BytesIO(plain[8:])) as thumb:
            self.assertEqual(thumb.format, "JPEG")
            self.assertLessEqual(thumb.width, 88)
        for wrong_key, wrong_aad in [(bytes(32), aad), (key, aad + b"x")]:
            with self.assertRaises(InvalidTag):
                AESGCM(wrong_key).decrypt(wire[:12], wire[12:], wrong_aad)
