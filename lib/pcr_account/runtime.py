"""进程级 ``AccountService`` 单例：让多个插件共享账号库、登录缓存和过码通知。

为什么需要这一层：

- ``AccountService`` 自带 ``AccountStore``（SQLAlchemy engine）和
  ``ClientSession``（已登录客户端缓存）。如果每个插件各建一个，账号库虽然是
  同一个 SQLite 文件，但登录缓存各一份，同一个账号会被重复登录。
- 过码通知也只能有一个入口；多个插件各自注入 notifier 会互相覆盖。

约定：

- **一个进程一个单例**。Hoshino 是单进程事件循环，直接共享内存即可；多进程
  部署不在这一层的覆盖范围内。
- **其他插件不要在 import 阶段调用** :func:`get_service` /
  :func:`get_ready_service` / :func:`configure_service`。Hoshino 按插件名排序
  加载，先加载的插件此时可能还没拿到 ``PCR_ACCOUNT_DATA_DIR``。在
  ``on_startup`` 或指令处理函数里取。pcr-account 插件壳自己会先设置好该
  环境变量，再在 import 时注册单例。
- 数据目录必须一致。推荐部署时统一设置 ``PCR_ACCOUNT_DATA_DIR``；如果已有
  单例的数据库路径和后续传入的 ``AccountSettings`` 不一致，
  :func:`configure_service` 会直接报错，而不是让两个插件各连一个库还以为
  在共享。
"""

from __future__ import annotations

from pathlib import Path
from typing import Optional

from pcr_client import CaptchaNotifier

from .service import AccountService
from .settings import AccountSettings

__all__ = [
    "close_service",
    "configure_service",
    "get_ready_service",
    "get_service",
    "has_service",
]

_service: Optional[AccountService] = None


def _same_path(left: Optional[Path], right: Optional[Path]) -> bool:
    if left is None or right is None:
        return left is right
    return Path(left).expanduser().resolve() == Path(right).expanduser().resolve()


def _check_same_settings(service: AccountService, settings: AccountSettings) -> None:
    current = service.settings
    if _same_path(current.db_path, settings.db_path) and _same_path(
        current.data_dir, settings.data_dir
    ):
        return
    raise RuntimeError(
        "pcr-account 已经用另一个数据目录初始化，不能再切换：\n"
        f"  已初始化：data_dir={current.data_dir} db={current.db_path}\n"
        f"  本次传入：data_dir={settings.data_dir} db={settings.db_path}\n"
        "请统一设置 PCR_ACCOUNT_DATA_DIR（以及可选的 PCR_ACCOUNT_DB），"
        "并确保各个插件不要在 import 阶段就调用 get_service()。"
    )


def configure_service(
    settings: Optional[AccountSettings] = None,
    *,
    notifier: Optional[CaptchaNotifier] = None,
) -> AccountService:
    """创建或返回进程级单例；重复调用只更新过码通知回调。

    第一次调用决定数据目录、数据库路径和过码配置；后续调用只更新
    ``notifier``。如果后续传入的 ``AccountSettings`` 的 ``data_dir`` /
    ``db_path`` 与已有单例不同，会抛 ``RuntimeError``。``settings`` 为空时
    使用 :meth:`AccountSettings.load` 的默认值（``PCR_ACCOUNT_DATA_DIR`` 或
    ``~/.pcr_account``）。
    """
    global _service

    if _service is None:
        _service = AccountService(
            settings or AccountSettings.load(),
            notifier=notifier,
        )
        return _service

    if settings is not None:
        _check_same_settings(_service, settings)

    if notifier is not None:
        # ClientSession 在构造时复制了一份 notifier，两边都要更新。
        _service.notifier = notifier
        _service.session.notifier = notifier
    return _service


def get_service() -> AccountService:
    """取进程级单例；还没有人初始化时按默认配置创建。

    只返回对象，不建表。需要直接执行查询的插件请用
    :func:`get_ready_service`，或自己 ``await service.init()``。
    """
    return configure_service()


async def get_ready_service() -> AccountService:
    """取单例并确保表已建好（``init`` 幂等）。"""
    service = get_service()
    await service.init()
    return service


def has_service() -> bool:
    """当前进程是否已经创建过单例。"""
    return _service is not None


async def close_service() -> None:
    """关闭并重置单例；供进程退出或测试清理使用。"""
    global _service
    if _service is None:
        return
    service, _service = _service, None
    await service.close()
