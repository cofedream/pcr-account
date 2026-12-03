"""登录会话：按账号创建客户端、缓存、access_key 过期后自动续期。

业务插件（kanna、jjckiller、support_query）只依赖这里的 ``query(account)``，
不需要知道 B 站帐密、过码或客户端类型。

缓存与「顶号」保护：

- 登录成功后客户端按 ``(游戏ID, 服务器)`` 缓存在进程内；``verify_ttl`` 秒内
  直接复用，不再请求游戏服，省掉每条指令一次的 ``load_index``；
- 超过 TTL 才拉一次 ``load_index`` 探活；
- 玩家自己登录游戏会让机器人的会话失效（服务端返回 201 / 4 / 6002 或
  「回到标题界面」）。这时**不自动重登**：自动登录会把正在游戏的玩家踢下线。
  默认抛 :class:`~pcr_account.errors.SessionTakenOverError`，只有调用方显式传
  ``is_force=True``（绑定、明确要顶号的监控）才重新登录；
- 游戏每天 5:00 的每日重置也会让旧会话失效，但这是游戏本身的行为。记下
  ``load_index`` 里的 ``daily_reset_time`` 后，到点自动重登，不会把玩家踢下线；
- 探活遇到网络错误时不丢缓存、不重登，把客户端直接交给调用方。
"""

from __future__ import annotations

from dataclasses import dataclass
from time import monotonic, time
from typing import Dict, Optional, Tuple

from loguru import logger

from pcr_client import (
    AccessKeyExpiredError,
    BaseClient,
    CaptchaNotifier,
    NeedRefreshError,
    NeedReLoginError,
    Platform,
    SessionExpiredError,
    UnknowError,
    check_client,
    get_access_key,
    pcrclient,
    probe_client,
    tw_pcrclient,
)
from .errors import SessionTakenOverError
from .models import Account
from .store import AccountStore

#: 缓存里的客户端多久重新探活一次（秒）。TTL 内的查询完全不碰游戏服。
DEFAULT_VERIFY_TTL = 300.0


def _dump(account: Account) -> dict:
    if hasattr(account, "model_dump"):
        return account.model_dump(exclude_none=True)
    return account.dict(exclude_none=True)  # pragma: no cover - pydantic v1


def rebind_hint(account: Account) -> str:
    """凭据失效且没有帐密可自动续期时的重新绑定提示。"""
    if account.platform == Platform.qu_id.value:
        return (
            "登录凭据已失效（token 过期或填写有误），"
            "请重新提取 login_id 和 token 后重新绑定"
        )
    return (
        "登录凭据已失效（access_key 过期或填写有误），"
        "请重新提取 uid 和 access_key 后重新绑定"
    )


def _session_expires_at(index: object) -> Optional[int]:
    """从 ``load_index`` 的 ``daily_reset_time`` 取本次会话的过期时间。

    游戏会话每天 5:00（服务器时间）重置一次，重置后旧会话必然失效。这不是
    「被顶号」，重登是游戏客户端本身的行为，不会把玩家踢下线。已经过去的
    时间视为无效，避免登录后立刻又触发过期重登。
    """
    value = getattr(index, "daily_reset_time", None)
    try:
        expires_at = int(value)  # type: ignore[arg-type]
    except (TypeError, ValueError):
        return None
    return expires_at if expires_at > int(time()) else None


@dataclass
class CachedSession:
    """一个已登录客户端及其探活状态。"""

    client: BaseClient
    verified_at: float
    expires_at: Optional[int] = None
    invalidated: bool = False


class ClientSession:
    def __init__(
        self,
        store: AccountStore,
        notifier: Optional[CaptchaNotifier] = None,
        *,
        verify_ttl: float = DEFAULT_VERIFY_TTL,
    ):
        self.store = store
        self.notifier = notifier
        self.verify_ttl = float(verify_ttl)
        self.cache: Dict[Tuple[int, int], CachedSession] = {}

    async def query(self, account: Account, is_force: bool = False) -> BaseClient:
        """返回已登录的客户端。

        ``is_force=True`` 是「显式顶号」：忽略缓存重新登录。默认路径不会在
        会话被顶号后自动重登，见模块文档。
        """
        player = (account.viewer_id, account.platform)
        if not is_force:
            cached = self.cache.get(player)
            if cached is not None:
                client = await self._reuse(account, player, cached)
                if client is not None:
                    return client

        if account.platform != Platform.tw_id.value:
            client = pcrclient(account.account, account.password, account.platform)
        else:
            client = tw_pcrclient(
                account.account,
                account.password,
                account.viewer_id,
            )
        try:
            await client.login()
        except NeedRefreshError:
            client = await self._refresh(account)
            await client.login()

        index = await check_client(client)
        if index:
            # 新绑定时 viewer_id 还是 None，此时缓存没有意义；绑定完成后
            # _finish_bind 会调用 remember() 用真实 viewer_id 再登记一次。
            if account.viewer_id is not None:
                self._remember(player, client, index)
            return client
        raise UnknowError("登录失败，请重试，很可能是网络问题")

    async def _reuse(
        self,
        account: Account,
        player: Tuple[int, int],
        cached: CachedSession,
    ) -> Optional[BaseClient]:
        """复用缓存客户端；必要时探活，但绝不因「被顶号」而自动重登。

        返回 ``None`` 表示会话到了每日重置时间、可以安全重登；调用方会走
        正常登录流程。
        """
        client = cached.client
        if self._expired(cached):
            logger.info(
                f"pcr账号：{account.viewer_id} 的会话已过每日重置时间，重新登录"
            )
            self.cache.pop(player, None)
            return None
        if cached.invalidated or client.session_invalid:
            self._mark_invalid(account, cached)
            raise SessionTakenOverError()

        if monotonic() - cached.verified_at < self.verify_ttl:
            return client

        index, error = await probe_client(client, attempts=1)
        if index is not None:
            cached.verified_at = monotonic()
            cached.expires_at = _session_expires_at(index)
            return client
        if client.session_invalid or isinstance(
            error, (NeedReLoginError, SessionExpiredError)
        ):
            if self._expired(cached):
                # 探活期间正好过了每日重置，重登是游戏本身的行为
                self.cache.pop(player, None)
                return None
            self._mark_invalid(account, cached)
            raise SessionTakenOverError()

        # 网络/服务端临时错误：保留缓存，不重登。调用方紧接着的真实请求
        # 会给出最终结果，网络恢复后也不用重新登录。
        logger.warning(
            f"pcr账号：{account.viewer_id} 会话探活失败，继续使用缓存：{error!r}"
        )
        return client

    @staticmethod
    def _expired(cached: CachedSession) -> bool:
        return cached.expires_at is not None and time() >= cached.expires_at

    @staticmethod
    def _mark_invalid(account: Account, cached: CachedSession) -> None:
        if not cached.invalidated:
            cached.invalidated = True
            logger.warning(
                f"pcr账号：{account.viewer_id} 的游戏会话已失效（可能被用户自己登录顶掉），"
                "按顶号处理，不自动重登"
            )

    def _remember(
        self,
        player: Tuple[int, int],
        client: BaseClient,
        index: Optional[object] = None,
    ) -> None:
        self.cache[player] = CachedSession(
            client,
            monotonic(),
            expires_at=_session_expires_at(index),
        )

    async def _refresh(self, account: Account) -> BaseClient:
        bili_account = (
            await self.store.query_refresh(account.refresh)
            if account.refresh
            else None
        )
        if not bili_account:
            raise AccessKeyExpiredError(rebind_hint(account)) from None

        uid, access_key = await get_access_key(
            bili_account.account,
            bili_account.password,
            account.user_id,
            notifier=self.notifier,
        )
        account.account = str(uid)
        account.password = access_key
        await self.store.add_account(account.user_id, _dump(account))
        return pcrclient(account.account, account.password, account.platform)

    def forget(self, account: Account) -> None:
        """解绑后清掉登录缓存，避免后续指令继续复用旧凭据。"""
        self.cache.pop((account.viewer_id, account.platform), None)

    def remember(
        self, account: Account, client: BaseClient, index: Optional[object] = None
    ) -> None:
        """账号拿到 viewer_id 后，把客户端登记到正确的缓存键。

        ``index`` 是刚拉到的 ``LoadIndexResponse``；传入时会记下每日重置时间，
        到点后自动重登（这是游戏本身的重置，不会顶掉玩家）。
        """
        if account.viewer_id is not None:
            self._remember((account.viewer_id, account.platform), client, index)

    def clear(self) -> None:
        self.cache.clear()
