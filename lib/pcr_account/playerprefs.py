"""从 Unity 的 ``playerprefs`` / ``base.track`` 文件里提取账号凭据。

三种文件格式对应三种绑定：

- ``bilibili.priconne`` 的 playerprefs：渠道服 access_key + viewer_id；
- ``base.track``：渠道服 22 位 uid（login_id）；
- 其他 playerprefs：台服 UDID / SHORT_UDID / VIEWER_ID（含当前
  ``*_lowBits`` / ``*_highBits`` 键）。
"""

from __future__ import annotations

import re
from typing import Dict

from pcr_client import Platform, decode_tw_playerprefs, decryptxml


def parse_playerprefs(filename: str, content: str) -> Dict[str, object]:
    """把上传文件解析成 ``Account`` 字段；不认识的格式抛 ``ValueError``。"""
    name = filename or ""
    fields: Dict[str, object] = {}

    if "bilibili.priconne" in name:
        access_key, viewer_id = decryptxml(content, Platform.qu_id.value)
        fields["password"] = access_key
        fields["viewer_id"] = viewer_id
        fields["platform"] = Platform.qu_id.value
        return fields

    if "base.track" in name:
        match = re.search(r'<string name="(.*)">(\d{22})</string>', content)
        if match is None:
            raise ValueError("base.track 里没有找到 22 位 uid")
        fields["account"] = match.groups()[1]
        fields["platform"] = Platform.qu_id.value
        return fields

    tw = decode_tw_playerprefs(content)
    fields["account"] = tw["short_udid"]
    fields["password"] = tw["udid"]
    fields["viewer_id"] = tw["viewer_id"]
    fields["platform"] = Platform.tw_id.value
    return fields
