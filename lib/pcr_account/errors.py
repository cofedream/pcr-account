"""账号层自己的异常。"""


class AccountError(Exception):
    """账号操作的基类异常。"""


class BindError(AccountError):
    """绑定失败：凭据可用但拿不到游戏信息，或服务端拒绝。"""


class NoAccountError(AccountError):
    """当前 QQ 没有绑定任何账号。"""


class SessionTakenOverError(AccountError):
    """游戏会话被其他登录顶掉，且本次不会自动登录。

    玩家自己登录游戏后，机器人的会话会失效。这时如果自动登录，会把
    正在游戏的玩家踢下线；所以默认只报错，**强制重登**必须由调用方显式传
    ``is_force=True``（绑定、明确要顶号的监控等场景）。
    """

    def __init__(self, message: str = ""):
        super().__init__(
            message
            or "游戏会话已失效（可能刚在游戏里登录过）。"
            "为避免把正在游戏的你顶下线，本次不会自动登录，请等游戏下线后再试。"
        )
