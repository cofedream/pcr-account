"""Hoshino 插件入口。

仓库根目录是插件壳，真正的库在 ``lib/pcr_client`` 和 ``lib/pcr_account``。
Hoshino 的插件加载器会把模块目录下的每个包当成子插件导入；把库放在没有
``__init__.py`` 的 ``lib/`` 里，既能让 ``import pcr_client`` 成立，又不会
被加载器重复导入成 ``hoshino.modules.pcr_account.pcr_client``。

插件壳还负责在 import 阶段把默认数据目录写进 ``PCR_ACCOUNT_DATA_DIR``：
这样其他插件（kanna、pcr-query 等）通过 ``pcr_account.runtime.get_service()``
拿到的账号库和登录缓存，和本插件是同一份。部署时显式设置该环境变量可以覆盖。
"""

import os
import sys
from pathlib import Path

_ROOT = Path(__file__).resolve().parent
_LIB = _ROOT / "lib"
if str(_LIB) not in sys.path:
    sys.path.insert(0, str(_LIB))

# 必须在 import .service（进而 import pcr_account）之前设置：
# 否则库会退回 ~/.pcr_account，和其他插件各用一份库。
os.environ.setdefault("PCR_ACCOUNT_DATA_DIR", str(_ROOT / "data"))

if __package__:
    from .service import sv  # noqa: E402  (必须在 sys.path 调整之后)
else:  # pytest 把仓库根当成普通模块导入时会走到这里
    sv = None

__all__ = ["sv"]
