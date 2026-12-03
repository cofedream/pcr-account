from enum import Enum


class CuteResultCode(Enum):
    API_RESULT_SUCCESS_CODE = 1
    RESULT_CODE_MAINTENANCE_COMMON = 101
    RESULT_CODE_SERVER_ERROR = 102
    API_RESULT_SESSION_ERROR = 201
    RESULT_CODE_ACCOUNT_BLOCK_ERROR = 203
    API_RESULT_VERSION_ERROR = 204
    RESULT_CODE_PROCESSED_ERROR = 213
    RESULT_CODE_DMM_ONETIMETOKEN_EXPIRED = 318
    API_RESULT_APPRES_VERSION_ERROR = 217
    API_RESULT_REQUEST_DECODE_ERROR = 218
    API_RESULT_RESPONSE_DECODE_ERROR = 219
    RESULT_CODE_MAINTENANCE_FROM = 2700
    RESULT_CODE_MAINTENANCE_TO = 2999


class PasswordError(Exception):
    def __init__(self, message: str):
        super().__init__("用户名或密码错误")


class NeedCaptchError(Exception):
    def __init__(self):
        super().__init__("需要过码")


class PassCaptchError(Exception):
    def __init__(self, msg=""):
        super().__init__(f"过码失败{msg}")


class NeedRefreshError(Exception):
    def __init__(self):
        super().__init__("access_key过期，重新登录，可能需要重绑")


class NeedReLoginError(Exception):
    def __init__(self):
        super().__init__("需要重新登录")


class AccessKeyExpiredError(Exception):
    """access_key/token 失效，且没有可用于自动续期的帐密"""

    def __init__(self, message: str):
        super().__init__(message)


class RiskControlError(Exception):
    def __init__(self):
        super().__init__("账号存在风险，请改密码后重新登录")


class TutorialError(Exception):
    def __init__(self):
        super().__init__("该账号没过完教程!")


class MaintenanceError(Exception):
    def __init__(self, message: str):
        super().__init__(f"维护中，预计{message}开服")


class DetailHttpError(Exception):
    def __init__(self, message: str):
        super().__init__(f"网络异常，请稍后再试：{message}")


class UnknowError(Exception):
    def __init__(self, message: str):
        super().__init__(f"未知错误：{message}")


#: 服务端拒绝请求时，表示「会话已失效」的 ``result_code``。
#:
#: - ``201``：协议枚举里的 ``API_RESULT_SESSION_ERROR``；
#: - ``4`` / ``6002``：B 服实际会返回的会话过期 / 断线码（autopcr 也在重登这两个）。
SESSION_EXPIRED_RESULT_CODES = frozenset(
    {CuteResultCode.API_RESULT_SESSION_ERROR.value, 4, 6002}
)

#: ``server_error.status == 3`` 表示会话过期（autopcr 据此重新登录）。
SESSION_EXPIRED_STATUS = 3

#: 服务端要求「回到标题界面」时，消息里会带这几个字。
SESSION_EXPIRED_MESSAGE_HINT = "回到标题界面"


def is_session_expired(
    result_code: object, status: object = None, message: object = ""
) -> bool:
    """判断一次 API 失败是不是「会话失效」，而不是普通业务错误。

    「会话失效」和「凭据过期」是两回事：前者往往意味着玩家正在游戏里，
    自动重登会把玩家踢下线，所以要把这个信号交给会话层单独处理。
    """
    try:
        code = int(result_code)  # type: ignore[arg-type]
    except (TypeError, ValueError):
        code = None
    if code is not None and code in SESSION_EXPIRED_RESULT_CODES:
        return True
    try:
        if status is not None and int(status) == SESSION_EXPIRED_STATUS:  # type: ignore[arg-type]
            return True
    except (TypeError, ValueError):
        pass
    return SESSION_EXPIRED_MESSAGE_HINT in str(message or "")


class ApiException(Exception):
    def __init__(
        self,
        message: str,
        header: dict,
        result_code: int,
        status: object = None,
    ):
        super().__init__(message)
        self.header = header
        self.status = status
        try:
            self.result_code = CuteResultCode(result_code)
        except ValueError:
            self.result_code = result_code


class SessionExpiredError(ApiException):
    """游戏会话已失效：被其他设备顶号，或会话超时。

    「被顶号」和「凭据过期」是两回事：凭据（access_key）过期可以续期后重登，
    而会话失效往往意味着玩家正在游戏里，这时自动重登会把玩家踢下线。会话层
    （``pcr_account.ClientSession``）据此拒绝自动重登。
    """

    def __init__(
        self,
        message: str = "游戏会话已失效",
        header: dict | None = None,
        result_code: int = CuteResultCode.API_RESULT_SESSION_ERROR.value,
        status: object = None,
    ):
        super().__init__(message, header or {}, result_code, status=status)


class NoneResponseError(Exception):
    def __init__(self, message: dict):
        super().__init__(str(message))


class CancelledError(Exception):
    pass
