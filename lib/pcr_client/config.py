"""pcr_client 的运行时配置。

协议客户端本身不依赖 bot 框架，但有几样东西必须由使用方注入：

- **数据目录**：游戏版本号缓存（``version.txt``）会写回磁盘；pip 安装后包目录
  可能只读，所以不能写回包内。
- **过码通知**：B 站登录触发验证码时，需要有人把验证链接私聊给用户。过码失败
  或没人收得到消息时要能干净地失败，不能静默等待。
- **过码 token**：路路 / 怡宝的自动过码 token，属于部署配置，不属于代码。

默认值面向「独立跑一个脚本」：数据目录在 ``~/.pcr_client``，没有通知回调时
手动过码会直接报错。Hoshino 插件会在启动时用插件自己的 data 目录和
``multicq_send.private_send`` 覆盖这些默认值。
"""

from __future__ import annotations

import json
import os
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Awaitable, Callable, Optional

#: 没有配置过版本号时使用的版本；游戏版本更新后 ``check_gamestart`` 会自动改。
DEFAULT_VERSION = "99.9.9"

#: 台服 APP-VER 的独立默认值。台服与国服版本节奏不同，不能共用
#: ``DEFAULT_VERSION`` / ``version.txt``，否则国服版本更新会连带改坏台服请求头。
DEFAULT_TW_VERSION = "6.0.1"

#: 过码通知回调：``(qq_id, message)``，真正把消息发出去。
CaptchaNotifier = Callable[[int, str], Awaitable[None]]

_UNSET = object()


def default_data_dir() -> Path:
    """未显式配置时 pcr_client 的运行时目录。"""
    override = os.environ.get("PCR_CLIENT_DATA_DIR")
    if override:
        return Path(override).expanduser()
    return Path.home() / ".pcr_client"


@dataclass(frozen=True)
class CaptchaConfig:
    """B 站登录二次验证的配置。"""

    lulu_token: str = ""
    ellye_token: str = ""
    lulu_public: bool = True
    wait_seconds: int = 90

    @classmethod
    def from_dict(cls, data: Optional[dict[str, Any]]) -> "CaptchaConfig":
        data = data or {}
        return cls(
            lulu_token=str(data.get("lulu_token") or ""),
            ellye_token=str(data.get("ellye_token") or ""),
            lulu_public=bool(data.get("lulu_public", True)),
            wait_seconds=int(data.get("captcha_wait", 90)),
        )


@dataclass
class ClientConfig:
    data_dir: Path = field(default_factory=default_data_dir)
    version: str = DEFAULT_VERSION
    tw_version: str = DEFAULT_TW_VERSION
    timeout: float = 20.0
    captcha: CaptchaConfig = field(default_factory=CaptchaConfig)
    notifier: Optional[CaptchaNotifier] = None


_config = ClientConfig()


def get_config() -> ClientConfig:
    return _config


def configure(
    *,
    data_dir: str | os.PathLike[str] | None = None,
    version: Optional[str] = None,
    tw_version: Optional[str] = None,
    timeout: Optional[float] = None,
    captcha: Optional[CaptchaConfig] = None,
    notifier: Any = _UNSET,
) -> ClientConfig:
    """更新全局配置，返回更新后的配置。

    ``notifier`` 传 ``None`` 表示清空通知回调；不传表示保持原值。
    版本号不传时会尝试从 ``data_dir/version.txt`` 读取（只影响国服）。
    ``tw_version`` 是台服独立的 APP-VER，不读取 ``version.txt``。
    """
    global _config

    if data_dir is not None:
        _config.data_dir = Path(data_dir).expanduser()
    if timeout is not None:
        _config.timeout = float(timeout)
    if captcha is not None:
        _config.captcha = captcha
    if notifier is not _UNSET:
        _config.notifier = notifier
    if version is not None:
        _config.version = version
    elif data_dir is not None:
        _config.version = read_version(_config.data_dir) or DEFAULT_VERSION
    if tw_version is not None:
        _config.tw_version = tw_version
    return _config


def version_file(data_dir: Optional[Path] = None) -> Path:
    return Path(data_dir or _config.data_dir) / "version.txt"


def read_version(data_dir: Optional[Path] = None) -> str:
    """读取缓存的游戏版本号；文件不存在或损坏时返回空字符串。"""
    try:
        version = version_file(data_dir).read_text(encoding="utf-8").strip()
    except OSError:
        return ""
    return version if version else ""


def write_version(version: str, data_dir: Optional[Path] = None) -> None:
    """把游戏版本号写回数据目录，同时更新内存里的配置。"""
    global _config

    _config.version = version
    path = version_file(data_dir)
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(version, encoding="utf-8")
    except OSError:
        # 只读部署下版本号仍可在内存里生效，不值得让登录失败。
        pass


def load_token_config(path: str | os.PathLike[str]) -> CaptchaConfig:
    """从 ``token.json`` 读取消码配置。

    兼容 kanna 原来的字段名：``lulu_token`` / ``ellye_token`` / ``lulu_public``，
    另外认 ``captcha_wait``。
    """
    try:
        with open(path, encoding="utf-8") as fp:
            data = json.load(fp)
    except (OSError, ValueError):
        data = {}
    return CaptchaConfig.from_dict(data if isinstance(data, dict) else {})
