from typing import Dict
from urllib.parse import unquote
from re import DOTALL, finditer, fullmatch, match
from base64 import b64decode
from struct import unpack
from random import choice
from .platforms import Platform

key = b"e806f6"

_TW_SERVER_IDS = (1, 2, 3, 4)
_TW_ID_BIT_SUFFIXES = ("_lowBits", "_highBits")
_TW_UDID_LENGTH = 36


def _deckey(s: str) -> bytes:
    b = b64decode(unquote(s))
    return bytes(key[i % len(key)] ^ b[i] for i in range(len(b)))


def _decval(k: str, s: str) -> bytes:
    b = b64decode(unquote(s))
    key2 = k.encode("utf8") + key
    b = b[: len(b) - (11 if b[-5] != 0 else 7)]
    return bytes(key2[i % len(key2)] ^ b[i] for i in range(len(b)))


def _ivstring() -> str:
    return "".join([choice("0123456789") for _ in range(32)])


def _encode(dat: str) -> str:
    return (
        f"{len(dat):0>4x}"
        + "".join(
            [
                (chr(ord(dat[int(i / 4)]) + 10) if i %
                 4 == 2 else choice("0123456789"))
                for i in range(len(dat) * 4)
            ]
        )
        + _ivstring()
    )


def decrypt_access_key(content: str) -> str:
    g = match(r'<string name="(.*)">(.*)<(.*)ing>', content).groups()
    return "".join(
        [
            chr(_decval(_deckey(g[0]).decode("utf8"), g[1])[4 * i + 6] - 10)
            for i in range(36)
        ]
    ).replace("-", "")


def _decode_tw_udid(raw: bytes) -> str:
    """把台服 ``UDID`` 的混淆串还原成 32 位小写 hex。"""
    if len(raw) < 4 * _TW_UDID_LENGTH + 3:
        raise ValueError("台服 PlayerPrefs 的 UDID 数据不完整")
    text = "".join(chr(raw[4 * i + 6] - 10) for i in range(_TW_UDID_LENGTH))
    udid = text.replace("-", "").lower()
    if not fullmatch(r"[0-9a-f]{32}", udid):
        raise ValueError("台服 PlayerPrefs 的 UDID 不是合法的 36 位 UUID")
    return udid


def _decode_tw_values(content: str) -> Dict[str, str]:
    """解出台服 PlayerPrefs 的所有值；无法解密或解码的条目直接跳过。"""
    values: Dict[str, str] = {}
    for item in finditer(
        r'<string\s+name="([^"]+)">(.*?)</string>', content, DOTALL
    ):
        encoded_name, encoded_value = item.groups()
        try:
            name = _deckey(encoded_name).decode("utf8")
            raw = _decval(name, encoded_value)
        except Exception:
            continue
        if name == "UDID":
            values[name] = _decode_tw_udid(raw)
        elif name.endswith(_TW_ID_BIT_SUFFIXES):
            if len(raw) != 4:
                continue
            # Android 的 PlayerPrefs 是小端；*_lowBits/_highBits 按无符号 32 位解释。
            values[name] = str(unpack("<I", raw)[0])
        elif len(raw) == 4:
            values[name] = str(unpack("<i", raw)[0])
        else:
            try:
                values[name] = raw.decode("utf8")
            except UnicodeDecodeError:
                continue
    return values


def _combine_tw_id(values: Dict[str, str], name: str, server_id: int) -> str:
    """合并 ``*_lowBits/_highBits`` 或直接键，返回完整数字字符串。"""
    if name in values:
        value = values[name]
    elif f"{name}_lowBits" in values:
        value = values[f"{name}_lowBits"]
    else:
        raise ValueError(f"台服 PlayerPrefs 缺少 {name}")
    high = int(values.get(f"{name}_highBits", "0") or "0")
    if high:
        return str((server_id << 30) | int(value))
    if len(value) == 9:
        return f"{server_id}{value}"
    return value


def decode_tw_playerprefs(content: str) -> dict:
    """解析台服 Android PlayerPrefs XML，返回台服三要素。

    返回 ``udid``（32 位小写 hex）、``short_udid``（完整数字字符串）、
    ``viewer_id``（完整 int）、``server_id``（1-4）。同时兼容当前
    ``*_lowBits/_highBits`` 键与旧的直接 ``VIEWER_ID`` / ``SHORT_UDID`` 键；
    缺少字段、服务器编号非法或 UDID 无法解码时抛 ``ValueError``。
    """
    values = _decode_tw_values(content)
    try:
        server_id = int(values["TW_SERVER_ID"])
    except (KeyError, ValueError) as exc:
        raise ValueError("台服 PlayerPrefs 缺少有效的 TW_SERVER_ID") from exc
    if server_id not in _TW_SERVER_IDS:
        raise ValueError("台服 TW_SERVER_ID 只能是 1、2、3、4")
    if "UDID" not in values:
        raise ValueError("台服 PlayerPrefs 缺少 UDID")
    viewer_text = _combine_tw_id(values, "VIEWER_ID", server_id)
    short_udid = _combine_tw_id(values, "SHORT_UDID", server_id)
    if not fullmatch(r"[0-9]+", viewer_text):
        raise ValueError("台服 PlayerPrefs 的 VIEWER_ID 不是合法整数")
    if not fullmatch(r"[0-9]+", short_udid):
        raise ValueError("台服 PlayerPrefs 的 SHORT_UDID 不是合法整数")
    return {
        "udid": values["UDID"],
        "short_udid": short_udid,
        "viewer_id": int(viewer_text),
        "server_id": server_id,
    }


def _decrypt_qu_playerprefs(content: str) -> tuple:
    """渠道服 playerprefs：返回 ``(去连字符 UDID, viewer_id)``，行为保持不变。"""
    result: Dict[str, str] = {}
    for re in finditer(r'<string name="(.*)">(.*)</string>', content):
        g = re.groups()
        try:
            key = _deckey(g[0]).decode("utf8")
        except Exception:
            continue
        val = _decval(key, g[1])
        if key == "UDID":
            val = "".join([chr(val[4 * i + 6] - 10) for i in range(36)])
        elif "SHORT_UDID" in key:
            result["viewer_id"] = key.replace("SHORT_UDID", "")
            key = "SHORT_UDID"
            val = _encode(str(val))
        elif len(val) == 4:
            val = str(unpack("i", val)[0])
        result[key] = val

    return result["UDID"].replace("-", ""), result["viewer_id"]


def decryptxml(content: str, platfrom: int) -> tuple:
    """按渠道解密 playerprefs。

    渠道服返回 ``(32 位 access_key, viewer_id)``；台服返回
    ``(short_udid, udid, viewer_id, server_id)``，与账号字段一致。
    """
    if platfrom == Platform.qu_id.value:
        return _decrypt_qu_playerprefs(content)
    tw = decode_tw_playerprefs(content)
    return (
        tw["short_udid"],
        tw["udid"],
        tw["viewer_id"],
        tw["server_id"],
    )
