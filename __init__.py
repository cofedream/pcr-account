"""Hoshino 插件入口。

仓库根目录是插件壳，真正的库在 ``lib/pcr_client`` 和 ``lib/pcr_account``。
Hoshino 的插件加载器会把模块目录下的每个包当成子插件导入；把库放在没有
``__init__.py`` 的 ``lib/`` 里，既能让 ``import pcr_client`` 成立，又不会
被加载器重复导入成 ``hoshino.modules.pcr_account.pcr_client``。
"""

import sys
from pathlib import Path

_LIB = Path(__file__).resolve().parent / "lib"
if str(_LIB) not in sys.path:
    sys.path.insert(0, str(_LIB))

if __package__:
    from .service import sv  # noqa: E402  (必须在 sys.path 调整之后)
else:  # pytest 把仓库根当成普通模块导入时会走到这里
    sv = None

__all__ = ["sv"]
