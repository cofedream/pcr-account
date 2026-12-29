"""公主连结账号核心：多账号绑定、默认账号、凭据续期与登录会话。

不依赖 Hoshino / NoneBot。Hoshino 插件壳在仓库根目录的 ``service.py``；
kanna 等业务插件只需 ``from pcr_account import AccountService``。

同一个进程里多个插件要共享账号库和登录缓存时，用 ``get_ready_service()``
取进程级单例，不要各自 ``AccountService(...)``。

B服 / 渠道服的**共享登录会话**由 ``AccountService`` 实例持有
（``service.shared_sessions``）；外部客户端可用 ``SharedSessions`` 的
``request`` / ``login`` 在锁内采用/发布会话，不依赖 ``BCRClient``。

低层 API 也可以单独用：

    from pcr_account import AccountStore, ClientSession

    store = AccountStore("data/pcr_account.db")
    await store.create_all()
    session = ClientSession(store)
    try:
        client = await session.query(account)
    finally:
        await store.close()
"""

from importlib.metadata import PackageNotFoundError, version as _dist_version

from .errors import AccountError, BindError, NoAccountError, SessionTakenOverError
from .models import Account, RefreshAccount
from .playerprefs import parse_playerprefs
from .service import AccountService, BindOutcome, PlayerPrefsOutcome
from .session import ClientSession, rebind_hint
from .settings import AccountSettings
from .shared_session import (
    SESSION_HEADER_NAMES,
    SharedSessionKey,
    SharedSessionLease,
    SharedSessionLink,
    SharedSessionState,
    SharedSessions,
    expires_at_from_daily_reset,
)
from .runtime import (
    close_service,
    configure_service,
    get_ready_service,
    get_service,
    has_service,
)
from .store import AccountStore, LegacyImportResult
from .texts import (
    NOT_BOUND_TEXT,
    format_account_list,
    format_bind_success,
    format_default_done,
    format_not_bound,
    format_relogin_done,
    format_unbind_done,
    group_default_accounts,
    is_default_account,
    parse_platform,
    pick_default_account,
    platform_name,
    resolve_account_selector,
    resolve_monitor_account,
    resolve_unbind_target,
    sort_accounts,
    split_default_flag,
)

try:
    __version__ = _dist_version("pcr-account")
except PackageNotFoundError:  # 源码目录直接运行（未安装）时的兜底
    __version__ = "0.0.0+unknown"

__all__ = [
    "__version__",
    "NOT_BOUND_TEXT",
    "Account",
    "AccountError",
    "AccountService",
    "AccountSettings",
    "AccountStore",
    "BindError",
    "BindOutcome",
    "ClientSession",
    "LegacyImportResult",
    "NoAccountError",
    "PlayerPrefsOutcome",
    "RefreshAccount",
    "SESSION_HEADER_NAMES",
    "SessionTakenOverError",
    "SharedSessionKey",
    "SharedSessionLease",
    "SharedSessionLink",
    "SharedSessionState",
    "SharedSessions",
    "close_service",
    "configure_service",
    "expires_at_from_daily_reset",
    "format_account_list",
    "format_bind_success",
    "format_default_done",
    "format_not_bound",
    "format_relogin_done",
    "format_unbind_done",
    "get_ready_service",
    "get_service",
    "group_default_accounts",
    "has_service",
    "is_default_account",
    "parse_platform",
    "parse_playerprefs",
    "pick_default_account",
    "platform_name",
    "rebind_hint",
    "resolve_account_selector",
    "resolve_monitor_account",
    "resolve_unbind_target",
    "sort_accounts",
    "split_default_flag",
]
