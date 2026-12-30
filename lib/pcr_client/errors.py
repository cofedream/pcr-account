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


MAINTENANCE_OPEN_TIME_TEXT = "游戏维护中，预计 {open_time} 开服"
MAINTENANCE_GENERIC_TEXT = "游戏正在维护中，请耐心等待维护完成。"
#: 维护响应（``server_error``）里用来兜底识别的关键字。
MAINTENANCE_MESSAGE_HINT = "维护"


def _result_code_int(result_code: object) -> int | None:
    """把枚举 / 整型 / 字符串形式的 ``result_code`` 转成整数。"""
    value = getattr(result_code, "value", result_code)
    try:
        return int(value)  # type: ignore[arg-type]
    except (TypeError, ValueError):
        return None


def is_maintenance(
    result_code: object, title: object = "", message: object = ""
) -> bool:
    """判断一次 API 响应是不是「游戏维护」，而不是会话失效或业务错误。

    判定依据与客户端 11.7.2 的 ``CuteNetworkDefine`` 保持一致：

    - ``result_code`` 为 ``101``（``RESULT_CODE_MAINTENANCE_COMMON``）；
    - ``result_code`` 在 ``2700..2999``（``RESULT_CODE_MAINTENANCE_FROM..TO``）；
    - ``server_error.title`` 或 ``message`` 含「维护」。

    维护期间 ``server_error`` 可能同时带 ``status == 3``（会话失效的标志），
    所以调用方必须先判维护，再判 :func:`is_session_expired`。
    """
    code = _result_code_int(result_code)
    if code is not None:
        if code == CuteResultCode.RESULT_CODE_MAINTENANCE_COMMON.value:
            return True
        if (
            CuteResultCode.RESULT_CODE_MAINTENANCE_FROM.value
            <= code
            <= CuteResultCode.RESULT_CODE_MAINTENANCE_TO.value
        ):
            return True
    if MAINTENANCE_MESSAGE_HINT in str(title or ""):
        return True
    if MAINTENANCE_MESSAGE_HINT in str(message or ""):
        return True
    return False


class MaintenanceError(Exception):
    """游戏正在维护。

    维护不是会话失效：不能标记客户端/共享登录会话失效，也不能触发凭据续期
    或过码。``open_time`` 是开服时间（已知时），``detail`` 保留原始说明文案。
    """

    def __init__(self, open_time: object = None, detail: str = ""):
        self.open_time = open_time
        self.detail = detail
        text = (
            MAINTENANCE_OPEN_TIME_TEXT.format(open_time=open_time)
            if open_time
            else MAINTENANCE_GENERIC_TEXT
        )
        super().__init__(text)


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
