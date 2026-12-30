"""台服 PlayerPrefs 解析测试。

所有 XML 都由本文件的合成 UUID / 数字现场加密生成，不读取真实
PlayerPrefs，也不访问网络。
"""

import base64
import struct
import unittest
from urllib.parse import quote

import pcr_client
from pcr_account.playerprefs import parse_playerprefs
from pcr_client import Platform, decode_tw_playerprefs, decryptxml

_XOR_KEY = b"e806f6"
_FILLER = "7"

# 合成 UUID / 玩家 ID，不对应任何真实账号。
UUID_A = "01234567-89ab-4cde-8f01-23456789abcd"
UUID_A_HEX = "0123456789ab4cde8f0123456789abcd"
UUID_B = "fedcba98-7654-4321-8abc-def012345678"
UUID_B_HEX = "fedcba98765443218abcdef012345678"


def _xor(data: bytes, key: bytes) -> bytes:
    return bytes(value ^ key[index % len(key)] for index, value in enumerate(data))


def _encode_name(name: str) -> str:
    raw = _xor(name.encode("utf-8"), _XOR_KEY)
    return quote(base64.b64encode(raw).decode("ascii"), safe="")


def _encode_value(name: str, payload: bytes, *, long_trailer: bool = False) -> str:
    cipher = _xor(payload, name.encode("utf-8") + _XOR_KEY)
    trailer = b"\x01" * 11 if long_trailer else b"\x00" * 7
    return quote(base64.b64encode(cipher + trailer).decode("ascii"), safe="")


def _xml(*entries) -> str:
    """把 ``(name, payload[, long_trailer])`` 编成合成 PlayerPrefs XML。"""
    lines = ['<?xml version="1.0" encoding="utf-8" standalone="yes" ?>', "<map>"]
    for entry in entries:
        name, payload = entry[0], entry[1]
        long_trailer = len(entry) > 2 and bool(entry[2])
        lines.append(
            f'  <string name="{_encode_name(name)}">'
            f"{_encode_value(name, payload, long_trailer=long_trailer)}</string>"
        )
    lines.append("</map>")
    return "\n".join(lines) + "\n"


def _udid_payload(uuid_text: str) -> bytes:
    """生成台服 UDID 的混淆串（36 位带连字符 UUID）。"""
    assert len(uuid_text) == 36
    chars = [f"{len(uuid_text):04x}"]
    for index in range(len(uuid_text) * 4):
        if index % 4 == 2:
            chars.append(chr(ord(uuid_text[index // 4]) + 10))
        else:
            chars.append(_FILLER)
    chars.append("0" * 32)
    return "".join(chars).encode("utf-8")


def _u32(value: int) -> bytes:
    """*_lowBits/_highBits：4 字节小端无符号。"""
    return struct.pack("<I", value)


def _i32(value: int) -> bytes:
    return struct.pack("<i", value)


def _bit_entries(
    udid: str,
    server_id: int,
    viewer_low: int,
    viewer_high: int,
    short_low: int,
    short_high: int,
):
    """当前台服格式：UDID + TW_SERVER_ID + 两组 *_lowBits/_highBits。"""
    return [
        ("UDID", _udid_payload(udid)),
        ("TW_SERVER_ID", _i32(server_id)),
        ("VIEWER_ID_lowBits", _u32(viewer_low)),
        ("VIEWER_ID_highBits", _u32(viewer_high)),
        ("SHORT_UDID_lowBits", _u32(short_low)),
        ("SHORT_UDID_highBits", _u32(short_high)),
    ]


class DecodeTwPlayerprefsTests(unittest.TestCase):
    def test_current_format_server_one_prefixes_nine_digit_low_bits(self):
        content = _xml(*_bit_entries(UUID_A, 1, 234567890, 0, 345678901, 0))
        self.assertEqual(
            decode_tw_playerprefs(content),
            {
                "udid": UUID_A_HEX,
                "short_udid": "1345678901",
                "viewer_id": 1234567890,
                "server_id": 1,
            },
        )

    def test_current_format_server_four_high_bits_uses_server_shift(self):
        # 4 区：highBits=1、lowBits 为 9 位，完整 ID = (4 << 30) | lowBits。
        content = _xml(*_bit_entries(UUID_B, 4, 123456789, 1, 987654321, 1))
        self.assertEqual(
            decode_tw_playerprefs(content),
            {
                "udid": UUID_B_HEX,
                "short_udid": "5282621617",
                "viewer_id": 4418424085,
                "server_id": 4,
            },
        )

    def test_high_bits_and_unsigned_ten_digit_low_bits(self):
        cases = [
            # server, lowBits, highBits, 期望完整 ID
            (2, 222222222, 1, (2 << 30) | 222222222),
            (3, 3234567890, 0, 3234567890),
            (4, 1000000001, 1, (4 << 30) | 1000000001),
        ]
        for server_id, low, high, expected in cases:
            with self.subTest(server_id=server_id, low=low, high=high):
                content = _xml(
                    *_bit_entries(UUID_A, server_id, low, high, low, high)
                )
                result = decode_tw_playerprefs(content)
                self.assertEqual(result["viewer_id"], expected)
                self.assertEqual(result["short_udid"], str(expected))
                self.assertEqual(result["server_id"], server_id)

    def test_legacy_direct_keys(self):
        # 旧格式直接提供 VIEWER_ID（10 位文本）与 SHORT_UDID（4 字节有符号整数，
        # 9 位时按规则前置 server_id）。
        content = _xml(
            ("UDID", _udid_payload(UUID_A)),
            ("TW_SERVER_ID", _i32(2)),
            ("VIEWER_ID", "2123456789".encode("utf-8")),
            ("SHORT_UDID", _i32(345678901)),
        )
        self.assertEqual(
            decode_tw_playerprefs(content),
            {
                "udid": UUID_A_HEX,
                "short_udid": "2345678901",
                "viewer_id": 2123456789,
                "server_id": 2,
            },
        )

    def test_long_trailer_and_unknown_values_still_decode(self):
        content = _xml(
            ("UDID", _udid_payload(UUID_A)),
            ("TW_SERVER_ID", _i32(3), True),
            ("VIEWER_ID", b"3234567890"),
            ("SHORT_UDID", b"3345678901"),
            ("UNRELATED", b"ignored"),
        )
        content = content.replace(
            "<map>", '<map>\n  <string name="%%%">%%%</string>', 1
        )
        result = decode_tw_playerprefs(content)
        self.assertEqual(result["udid"], UUID_A_HEX)
        self.assertEqual(result["viewer_id"], 3234567890)
        self.assertEqual(result["short_udid"], "3345678901")
        self.assertEqual(result["server_id"], 3)

    def test_decryptxml_tw_returns_short_udid_udid_viewer_server(self):
        content = _xml(*_bit_entries(UUID_B, 4, 123456789, 1, 987654321, 1))
        self.assertEqual(
            decryptxml(content, Platform.tw_id.value),
            ("5282621617", UUID_B_HEX, 4418424085, 4),
        )

    def test_decode_tw_playerprefs_is_exported_at_top_level(self):
        self.assertIs(pcr_client.decode_tw_playerprefs, decode_tw_playerprefs)
        self.assertIn("decode_tw_playerprefs", pcr_client.__all__)


class DecodeTwPlayerprefsErrorTests(unittest.TestCase):
    def _content(self, *entries) -> str:
        return _xml(*entries)

    def test_empty_content_raises(self):
        with self.assertRaises(ValueError):
            decode_tw_playerprefs("")

    def test_missing_udid_raises(self):
        content = self._content(
            ("TW_SERVER_ID", _i32(4)),
            ("VIEWER_ID_lowBits", _u32(123456789)),
            ("VIEWER_ID_highBits", _u32(1)),
            ("SHORT_UDID_lowBits", _u32(987654321)),
            ("SHORT_UDID_highBits", _u32(1)),
        )
        with self.assertRaises(ValueError):
            decode_tw_playerprefs(content)

    def test_invalid_udid_raises(self):
        content = self._content(
            ("UDID", b"too-short"),
            ("TW_SERVER_ID", _i32(1)),
            ("VIEWER_ID_lowBits", _u32(234567890)),
            ("SHORT_UDID_lowBits", _u32(345678901)),
        )
        with self.assertRaises(ValueError):
            decode_tw_playerprefs(content)

    def test_missing_server_id_raises(self):
        content = self._content(
            ("UDID", _udid_payload(UUID_A)),
            ("VIEWER_ID", b"1234567890"),
            ("SHORT_UDID", b"1345678901"),
        )
        with self.assertRaises(ValueError):
            decode_tw_playerprefs(content)

    def test_non_numeric_server_id_raises(self):
        content = self._content(
            ("UDID", _udid_payload(UUID_A)),
            ("TW_SERVER_ID", b"abc"),
            ("VIEWER_ID", b"1234567890"),
            ("SHORT_UDID", b"1345678901"),
        )
        with self.assertRaises(ValueError):
            decode_tw_playerprefs(content)

    def test_invalid_server_id_raises(self):
        for server_id in (0, 5, -1):
            with self.subTest(server_id=server_id):
                content = self._content(
                    ("UDID", _udid_payload(UUID_A)),
                    ("TW_SERVER_ID", _i32(server_id)),
                    ("VIEWER_ID", b"1234567890"),
                    ("SHORT_UDID", b"1345678901"),
                )
                with self.assertRaises(ValueError):
                    decode_tw_playerprefs(content)

    def test_missing_viewer_id_raises(self):
        content = self._content(
            ("UDID", _udid_payload(UUID_A)),
            ("TW_SERVER_ID", _i32(1)),
            ("SHORT_UDID_lowBits", _u32(345678901)),
        )
        with self.assertRaises(ValueError):
            decode_tw_playerprefs(content)

    def test_missing_short_udid_raises(self):
        content = self._content(
            ("UDID", _udid_payload(UUID_A)),
            ("TW_SERVER_ID", _i32(1)),
            ("VIEWER_ID_lowBits", _u32(234567890)),
        )
        with self.assertRaises(ValueError):
            decode_tw_playerprefs(content)

    def test_non_numeric_short_udid_raises(self):
        content = self._content(
            ("UDID", _udid_payload(UUID_A)),
            ("TW_SERVER_ID", _i32(1)),
            ("VIEWER_ID", b"1234567890"),
            ("SHORT_UDID", b"not-a-number"),
        )
        with self.assertRaises(ValueError):
            decode_tw_playerprefs(content)

    def test_empty_short_udid_raises(self):
        content = self._content(
            ("UDID", _udid_payload(UUID_A)),
            ("TW_SERVER_ID", _i32(1)),
            ("VIEWER_ID", b"1234567890"),
            ("SHORT_UDID", b""),
        )
        with self.assertRaises(ValueError):
            decode_tw_playerprefs(content)


class ParsePlayerprefsTwTests(unittest.TestCase):
    def test_tw_fields_are_mapped_from_new_decoder(self):
        content = _xml(*_bit_entries(UUID_B, 4, 123456789, 1, 987654321, 1))
        self.assertEqual(
            parse_playerprefs("v2.playerprefs", content),
            {
                "account": "5282621617",
                "password": UUID_B_HEX,
                "viewer_id": 4418424085,
                "platform": Platform.tw_id.value,
            },
        )

    def test_unknown_filename_still_uses_tw_branch(self):
        content = _xml(*_bit_entries(UUID_A, 1, 234567890, 0, 345678901, 0))
        fields = parse_playerprefs("playerprefs.xml", content)
        self.assertEqual(fields["account"], "1345678901")
        self.assertEqual(fields["password"], UUID_A_HEX)
        self.assertEqual(fields["platform"], Platform.tw_id.value)

    def test_parse_failure_propagates_value_error(self):
        with self.assertRaises(ValueError):
            parse_playerprefs("v2.playerprefs", "<map></map>")


class ChannelBranchRegressionTests(unittest.TestCase):
    def _qu_content(self) -> str:
        # 渠道服旧格式：UDID 存 access_key，SHORT_UDID<viewer_id> 键带出玩家 ID。
        return _xml(
            ("UDID", _udid_payload(UUID_A)),
            ("SHORT_UDID4123456789", _i32(7)),
        )

    def test_qu_decryptxml_is_unchanged(self):
        self.assertEqual(
            decryptxml(self._qu_content(), Platform.qu_id.value),
            (UUID_A_HEX, "4123456789"),
        )

    def test_qu_parse_playerprefs_is_unchanged(self):
        self.assertEqual(
            parse_playerprefs("com.bilibili.priconne.playerprefs", self._qu_content()),
            {
                "password": UUID_A_HEX,
                "viewer_id": "4123456789",
                "platform": Platform.qu_id.value,
            },
        )

    def test_base_track_branch_is_unchanged(self):
        content = '<string name="uid">1234567890123456789012</string>'
        self.assertEqual(
            parse_playerprefs("base.track", content),
            {
                "account": "1234567890123456789012",
                "platform": Platform.qu_id.value,
            },
        )


if __name__ == "__main__":
    unittest.main()
