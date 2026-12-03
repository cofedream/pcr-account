"""账号层自己的异常。"""


class AccountError(Exception):
    """账号操作的基类异常。"""


class BindError(AccountError):
    """绑定失败：凭据可用但拿不到游戏信息，或服务端拒绝。"""


class NoAccountError(AccountError):
    """当前 QQ 没有绑定任何账号。"""
