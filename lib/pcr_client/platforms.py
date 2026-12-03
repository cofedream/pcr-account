"""服务器平台编号。

分成两组，别混用：

- :class:`Platform`：账号库里保存的服务器编号（B服 0 / 渠道服 1 / 台服 2）。
  它同时也被账号层的 ``Account.platform`` 使用。
- :class:`GamePlatform`：登录游戏时放进 ``PLATFORM`` 请求头的值（B服 "2" /
  渠道服 "4"）。台服不走这套头，见 ``TWClient``。

两组编号的含义不同，历史上经常有人把 ``Platform`` 直接当登录平台用，这里
单独放一个模块并写清楚。
"""

from enum import Enum


class Platform(Enum):
    """账号归属的服务器，仅用于存储和展示，与游戏登录无关。"""

    b_id = 0
    qu_id = 1
    tw_id = 2


class GamePlatform(Enum):
    """游戏登录请求头里的平台编号。"""

    b_id = "2"
    qu_id = "4"
