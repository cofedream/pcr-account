"""B 站 SDK 登录请求体里的设备指纹覆盖。"""

import unittest

from pcr_client.bilbili_login import _apply_device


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
