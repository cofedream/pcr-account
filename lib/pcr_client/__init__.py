"""公主连结游戏客户端：B 站登录 + 游戏协议。

这个包不 import ``hoshino`` / ``nonebot``，可以被独立脚本、pcr-query 或
autopcr 适配层复用。运行时的数据目录、过码通知等通过 :func:`configure`
注入，默认值见 :mod:`pcr_client.config`。

典型用法::

    from pcr_client import BCRClient, Platform, check_client, configure

    configure(data_dir="/var/lib/pcr-account")
    client = BCRClient(uid, access_key, Platform.b_id.value)
    await client.login()
    index = await check_client(client)
"""

from importlib.metadata import PackageNotFoundError, version as _dist_version
from typing import Optional, Tuple

from .apiclient import BCRClient, TWClient
from .apiclient import BCRClient as pcrclient
from .apiclient import TWClient as tw_pcrclient
from .apiclient import close_http_clients
from .base import BaseClient
from .bilbili_login import get_access_key
from .config import (
    DEFAULT_VERSION,
    DEFAULT_TW_VERSION,
    CaptchaConfig,
    CaptchaNotifier,
    ClientConfig,
    configure,
    get_config,
    load_token_config,
    read_version,
    write_version,
)
from .errors import (
    AccessKeyExpiredError,
    ApiException,
    CuteResultCode,
    DetailHttpError,
    MaintenanceError,
    NeedCaptchError,
    NeedRefreshError,
    NeedReLoginError,
    NoneResponseError,
    PassCaptchError,
    PasswordError,
    RiskControlError,
    SessionExpiredError,
    TutorialError,
    UnknowError,
    is_maintenance,
    is_session_expired,
)
from .platforms import GamePlatform, Platform
from .playerpref import decode_tw_playerprefs, decrypt_access_key, decryptxml
from .response import LoadIndexResponse
from .tw_login import (
    TWLoginCredentials,
    TWLoginResult,
    login_tw_with_transition_code,
)

try:
    __version__ = _dist_version("pcr-account")
except PackageNotFoundError:  # 源码目录直接运行（未安装）时的兜底
    __version__ = "0.0.0+unknown"

__all__ = [
    "__version__",
    "AccessKeyExpiredError",
    "ApiException",
    "BCRClient",
    "BaseClient",
    "CaptchaConfig",
    "CaptchaNotifier",
    "ClientConfig",
    "CuteResultCode",
    "DEFAULT_VERSION",
    "DEFAULT_TW_VERSION",
    "DetailHttpError",
    "GamePlatform",
    "LoadIndexResponse",
    "MaintenanceError",
    "NeedCaptchError",
    "NeedRefreshError",
    "NeedReLoginError",
    "NoneResponseError",
    "PassCaptchError",
    "PasswordError",
    "Platform",
    "RiskControlError",
    "SessionExpiredError",
    "TWClient",
    "TWLoginCredentials",
    "TWLoginResult",
    "TutorialError",
    "UnknowError",
    "check_client",
    "close_http_clients",
    "configure",
    "decode_tw_playerprefs",
    "decrypt_access_key",
    "decryptxml",
    "get_access_key",
    "get_config",
    "is_maintenance",
    "is_session_expired",
    "login_tw_with_transition_code",
    "load_token_config",
    "pcrclient",
    "probe_client",
    "read_version",
    "tw_pcrclient",
    "write_version",
]


async def probe_client(
    client: BaseClient, attempts: int = 3
) -> Tuple[Optional[LoadIndexResponse], Optional[BaseException]]:
    """拉一次 ``load_index`` 探活，返回 ``(index, error)``，不抛异常。

    和 :func:`check_client` 的区别是把失败原因交还调用方：调用方需要区分
    「会话失效（被顶号）」和「网络抖动」，前者不能自动重登。

    ``NeedReLoginError`` / :class:`SessionExpiredError` 不重试：会话已经
    失效，再试也是同一个结果。其它错误最多尝试 ``attempts`` 次。
    """
    if getattr(client, "session_invalid", False):
        # 同一个客户端上已经确认过会话失效，没必要再打一次游戏服。
        return None, SessionExpiredError()
    error: Optional[BaseException] = None
    for _ in range(max(1, attempts)):
        try:
            return await client.load_index(), None
        except (NeedReLoginError, SessionExpiredError) as exc:
            return None, exc
        except Exception as exc:  # noqa: BLE001 - 探活要把所有失败原因带回去
            error = exc
    return None, error


async def check_client(client: BaseClient) -> LoadIndexResponse:
    """登录后先拉一次 index，确认凭据真的可用。

    兼容旧行为：网络类错误最多重试 3 次；``NeedReLoginError`` 直接上抛；
    其它失败（包括会话失效）返回 ``None``，调用方按「不可用」处理。
    """
    index, error = await probe_client(client)
    if isinstance(error, NeedReLoginError):
        raise error
    return index
