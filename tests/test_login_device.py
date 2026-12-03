"""B 站 SDK 登录请求体里的设备指纹覆盖。"""

import hashlib
import unittest
from unittest.mock import AsyncMock, patch

from pcr_client.bilbili_login import _apply_device, setsign, try_login
from pcr_client.errors import UnknowError


class DeviceOverrideTests(unittest.TestCase):
    def test_device_keys_override_template_values(self):
        payload = {"imei": "template", "model": "template", "user_id": "keep"}
        result = _apply_device(payload, {"imei": "real", "model": "real"})
        self.assertEqual(result["imei"], "real")
        self.assertEqual(result["model"], "real")
        self.assertEqual(result["user_id"], "keep")

    def test_none_device_keeps_template(self):
        payload = {"imei": "template"}
        self.assertEqual(_apply_device(payload, None)["imei"], "template")


class SignTests(unittest.TestCase):
    def test_values_are_url_encoded_but_signature_uses_raw_values(self):
        # udid 是 base64，可能带 + / =；不编码会被服务端解析成空格/分隔符，
        # /api/client/rsa 会返回 sign error（code -3）。
        data = {"udid": "a+b=", "model": "SM G9600", "timestamp": 0,
                "client_timestamp": 0}
        body = setsign(data)

        self.assertIn("udid=a%2Bb%3D", body)
        self.assertIn("model=SM%20G9600", body)

        raw = "".join(f"{data[key]}" for key in sorted(data))
        expected = hashlib.md5(
            (raw + "fe8aac4e02f845b8ad67c427d48bfaf1").encode()
        ).hexdigest()
        self.assertTrue(body.endswith(f"sign={expected}"))

class RsaErrorTests(unittest.IsolatedAsyncioTestCase):
    async def test_missing_rsa_key_becomes_readable_error(self):
        with patch(
            "pcr_client.bilbili_login.sendpost",
            AsyncMock(return_value={"code": -3, "message": "sign error"}),
        ):
            with self.assertRaises(UnknowError) as ctx:
                await try_login("account", "password")
        self.assertIn("sign error", str(ctx.exception))
