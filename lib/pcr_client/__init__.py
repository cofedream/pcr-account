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

from .apiclient import BCRClient, TWClient
from .apiclient import BCRClient as pcrclient
from .apiclient import TWClient as tw_pcrclient
from .apiclient import close_http_clients
from .base import BaseClient
from .bilbili_login import get_access_key
from .config import (
    DEFAULT_VERSION,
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
    TutorialError,
    UnknowError,
)
from .platforms import GamePlatform, Platform
from .playerpref import decrypt_access_key, decryptxml
from .response import LoadIndexResponse

__all__ = [
    "AccessKeyExpiredError",
    "ApiException",
    "BCRClient",
    "BaseClient",
    "CaptchaConfig",
    "CaptchaNotifier",
    "ClientConfig",
    "CuteResultCode",
    "DEFAULT_VERSION",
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
    "TWClient",
    "TutorialError",
    "UnknowError",
    "check_client",
    "close_http_clients",
    "configure",
    "decrypt_access_key",
    "decryptxml",
    "get_access_key",
    "get_config",
    "load_token_config",
    "pcrclient",
    "read_version",
    "tw_pcrclient",
    "write_version",
]


async def check_client(client: BaseClient) -> LoadIndexResponse:
    """登录后先拉一次 index，确认凭据真的可用。

    与原实现一致：网络类错误最多重试 3 次；``NeedReLoginError`` 直接上抛，
    因为重试也不会好。
    """
    for _ in range(3):
        try:
            return await client.load_index()
        except NeedReLoginError:
            raise
        except Exception:
            pass
    return None
