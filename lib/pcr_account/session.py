"""登录会话：按账号创建客户端、缓存、access_key 过期后自动续期。

业务插件（kanna、jjckiller、support_query）只依赖这里的 ``query(account)``，
不需要知道 B 站帐密、过码或客户端类型。

缓存、共享登录会话与「顶号」保护：

- 登录成功后客户端按 ``(游戏ID, 服务器)`` 缓存在进程内；``verify_ttl`` 秒内
  直接复用，不再请求游戏服，省掉每条指令一次的 ``load_index``；
- 超过 TTL 才拉一次 ``load_index`` 探活；
- B服/渠道服的会话状态同时登记到 :class:`~pcr_account.SharedSessions`：
  共享会话有效时，即使本地没有缓存客户端，也直接创建或复用 ``BCRClient``
  并**采用**共享会话，不登录；请求响应会继续回写共享会话；登录在共享
  登录锁内「检查 → 登录 → 发布」；
- 玩家自己登录游戏会让机器人的会话失效（服务端返回 201 / 4 / 6002 或
  「回到标题界面」）。这时**不自动登录**：自动登录会把正在游戏的玩家踢下线。
  默认抛 :class:`~pcr_account.errors.SessionTakenOverError`，只有调用方显式传
  ``is_force=True``（绑定、明确要顶号的监控）才**强制重登**；
- 游戏每天 5:00 的每日重置也会让旧会话失效，但这是游戏本身的行为。记下
  ``load_index`` 里的 ``daily_reset_time`` 后，到点按原流程登录，不会把玩家踢下线；
- 探活遇到网络错误时不丢缓存、不登录、不标记会话失效，把客户端直接交给调用方；
- 台服（``TWClient``）不参与共享登录会话，行为与以前一致。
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
from .shared_session import (
    SharedSessionKey,
    SharedSessionState,
    SharedSessions,
    expires_at_from_daily_reset,
)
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
    「被顶号」，按原流程登录是游戏客户端本身的行为，不会把玩家踢下线。已经
    过去的时间视为无效，避免登录后立刻又触发过期登录。
    """
    return expires_at_from_daily_reset(getattr(index, "daily_reset_time", None))


def _viewer_id_from_index(index: object) -> Optional[int]:
    user_info = getattr(index, "user_info", None)
    value = getattr(user_info, "viewer_id", None)
    if value is None:
        return None
    try:
        return int(value)
    except (TypeError, ValueError):
        return None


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
        shared_sessions: Optional[SharedSessions] = None,
    ):
        self.store = store
        self.notifier = notifier
        self.verify_ttl = float(verify_ttl)
        self.cache: Dict[Tuple[int, int], CachedSession] = {}
        #: 这个 ``AccountService`` 实例持有的共享登录会话。
        self.shared_sessions = (
            shared_sessions if shared_sessions is not None else SharedSessions()
        )

    # ------------------------------------------------------------ 共享会话读取

    def _pending_identifier(self, account: Account) -> str:
        identifier = account.account
        if not identifier:
            identifier = f"user:{account.user_id}:{getattr(account, 'id', None)}"
        return str(identifier)

    def shared_key(self, account: Account) -> SharedSessionKey:
        """账号对应的共享会话键；登录前不知道 viewer_id 时用临时键。"""
        if account.viewer_id is not None:
            return self.shared_sessions.key(account.viewer_id, account.platform)
        return self.shared_sessions.pending_key(
            account.platform, self._pending_identifier(account)
        )

    def shared_session(self, account: Account) -> Optional[SharedSessionState]:
        """只读读取账号的共享登录会话快照；台服和没有会话时返回 ``None``。

        不触发登录、不请求游戏服。后台任务（例如 support_query 的定时刷新）
        可以先用它判断会话是否有效。
        """
        if account.platform == Platform.tw_id.value:
            return None
        key = self.shared_sessions.resolve_key(self.shared_key(account))
        return self.shared_sessions.snapshot_key(key)

    # ------------------------------------------------------------ 查询

    async def query(self, account: Account, is_force: bool = False) -> BaseClient:
        """返回已登录的客户端。

        ``is_force=True`` 是「显式顶号」：忽略缓存和共享会话**强制重登**。默认
        路径不会在会话被顶号后自动登录，见模块文档。
        """
        if account.platform == Platform.tw_id.value:
            return await self._query_tw(account, is_force)
        return await self._query_shared(account, is_force)

    async def query_existing(self, account: Account) -> Optional[BaseClient]:
        """只采用当前已经存在的登录会话，绝不登录、也不发探活请求。

        后台只读任务（例如 kanna 的 support_query 定时刷新）用它拿客户端：
        共享会话有效时创建/复用客户端并采用会话；没有有效会话时返回
        ``None``。台服不参与共享会话，只复用本地缓存里仍有效的客户端。
        到达每日重置边界时这里返回 ``None`` 而不是触发登录，调用方跳过即可。
        """
        if account.platform == Platform.tw_id.value:
            player = (account.viewer_id, account.platform)
            cached = self.cache.get(player)
            if cached is None or cached.invalidated:
                return None
            client = cached.client
            if getattr(client, "session_invalid", False) or self._expired(cached):
                return None
            return client

        key = self.shared_sessions.resolve_key(self.shared_key(account))
        async with self.shared_sessions.request(key) as lease:
            state = lease.session
            if state is None or not state.is_valid():
                return None
            viewer_id = (
                state.viewer_id
                if account.viewer_id is None
                else account.viewer_id
            )
            player = (viewer_id, account.platform)
            cached = self.cache.get(player)
            client = (
                cached.client if cached is not None else self._new_client(account)
            )
            self._apply_shared(client, state)
            self._attach_shared(client, key)
            self.cache[player] = CachedSession(
                client,
                monotonic(),
                expires_at=state.expires_at,
                invalidated=False,
            )
            return client

    async def _query_tw(self, account: Account, is_force: bool) -> BaseClient:
        """台服不参与共享登录会话，保持原有的按实例缓存行为。"""
        player = (account.viewer_id, account.platform)
        if not is_force:
            cached = self.cache.get(player)
            if cached is not None:
                client = await self._reuse(account, player, cached)
                if client is not None:
                    return client

        client, index = await self._perform_login(account)
        if account.viewer_id is not None:
            self._remember(player, client, index)
        return client

    async def _query_shared(self, account: Account, is_force: bool) -> BaseClient:
        player = (account.viewer_id, account.platform)
        key = self.shared_sessions.resolve_key(self.shared_key(account))

        if not is_force:
            state = self.shared_sessions.snapshot_key(key)
            if state is not None:
                if state.is_expired():
                    # 每日重置：旧会话过期，按原流程登录是安全的，并清除失效标记。
                    self.cache.pop(player, None)
                    return await self._login_shared(account, key, player, force=False)
                if state.invalidated:
                    cached = self.cache.get(player)
                    if cached is not None:
                        cached.invalidated = True
                    raise SessionTakenOverError()
                if state.is_valid():
                    client = await self._use_shared(account, key, player, state)
                    if client is not None:
                        return client
                    return await self._login_shared(account, key, player, force=False)

            cached = self.cache.get(player)
            if cached is not None:
                client = await self._reuse(account, player, cached, key=key)
                if client is not None:
                    return client

        return await self._login_shared(account, key, player, force=is_force)

    async def _login_shared(
        self,
        account: Account,
        key: SharedSessionKey,
        player: Tuple[Optional[int], int],
        *,
        force: bool,
    ) -> BaseClient:
        """在共享登录锁内「检查 → 登录 → 发布」。

        等锁期间别的客户端可能已经登录并发布了有效会话，拿到锁后要再检查
        一次；有效就采用，不再重复登录。
        """
        while True:
            candidate: Optional[SharedSessionState] = None
            async with self.shared_sessions.login(key) as lease:
                key = lease.key
                if not force:
                    state = lease.session
                    if state is not None:
                        if state.is_expired():
                            pass  # 每日重置：可以安全登录
                        elif state.invalidated:
                            raise SessionTakenOverError()
                        elif state.is_valid():
                            candidate = state

                if candidate is None:
                    client, index = await self._perform_login(account)
                    viewer_id = _viewer_id_from_index(index)
                    if viewer_id is None:
                        viewer_id = account.viewer_id
                    headers = getattr(client, "headers", None)
                    publish_kwargs = {
                        "expires_at": _session_expires_at(index),
                        "replace": True,
                    }
                    if viewer_id is not None:
                        publish_kwargs["viewer_id"] = viewer_id
                    published = lease.publish(
                        headers if isinstance(headers, dict) else None,
                        **publish_kwargs,
                    )
                    if published is not None:
                        # 如果正式键在本次登录期间已被更新的登录发布，发布会
                        # 返回正式键的现有会话；让客户端采用它，避免拿着旧
                        # 会话头继续请求。
                        self._apply_shared(client, published)
                    # 临时键发布 viewer_id 后会合并到正式键，钩子要跟着切过去。
                    self._attach_shared(client, lease.key)
                    if account.viewer_id is not None:
                        self._remember(player, client, index)
                    return client

            # 别人已经发布了有效会话：出了登录锁再采用，避免被当成登录中的
            # 嵌套请求而跳过采用/发布。
            current = self.shared_sessions.snapshot_key(key)
            if current is None:
                continue
            if current.is_expired():
                continue
            if current.invalidated:
                raise SessionTakenOverError()
            if not current.is_valid():
                continue
            client = await self._use_shared(account, key, player, current)
            if client is not None:
                return client
            # 采用过程中刚好过了每日重置，回到循环里按原流程登录。

    def _attach_shared(self, client: BaseClient, key: SharedSessionKey) -> None:
        """把共享会话请求钩子绑到支持它的客户端（``BCRClient``）。"""
        bind = getattr(client, "bind_shared_session", None)
        if bind is None:
            return
        bind(self.shared_sessions.attach(key))

    @staticmethod
    def _apply_shared(client: BaseClient, state: SharedSessionState) -> None:
        headers = getattr(client, "headers", None)
        if isinstance(headers, dict):
            for name, value in state.headers.items():
                if value:
                    headers[name] = value
        if state.viewer_id is not None:
            try:
                client.viewer_id = state.viewer_id
            except AttributeError:  # pragma: no cover - 非标准客户端
                pass
        if hasattr(client, "session_invalid"):
            client.session_invalid = False

    async def _use_shared(
        self,
        account: Account,
        key: SharedSessionKey,
        player: Tuple[Optional[int], int],
        state: SharedSessionState,
    ) -> Optional[BaseClient]:
        """有效共享会话：创建/复用客户端并采用会话，不执行完整登录。

        返回 ``None`` 表示探活期间刚好过了每日重置，调用方应按原流程登录。
        """
        cached = self.cache.get(player)
        if cached is None:
            client = self._new_client(account)
            self._apply_shared(client, state)
            self._attach_shared(client, key)
            self.cache[player] = CachedSession(
                client,
                monotonic(),
                expires_at=state.expires_at,
                invalidated=False,
            )
            return client

        client = cached.client
        login_seq = self.shared_sessions.login_generation(key)
        self._apply_shared(client, state)
        cached.invalidated = False
        cached.expires_at = state.expires_at
        if monotonic() - cached.verified_at < self.verify_ttl:
            return client

        index, error = await probe_client(client, attempts=1)
        if index is not None:
            cached.verified_at = monotonic()
            cached.expires_at = _session_expires_at(index)
            await self._update_shared(
                key,
                expires_at=cached.expires_at,
                expected=state,
                login_seq=login_seq,
            )
            return client
        if client.session_invalid or isinstance(
            error, (NeedReLoginError, SessionExpiredError)
        ):
            if self._expired(cached):
                # 探活期间正好过了每日重置，按原流程登录是游戏本身的行为
                self.cache.pop(player, None)
                return None
            self._mark_invalid(account, cached)
            await self._mark_shared_invalidated(
                key,
                expires_at=cached.expires_at,
                expected=state,
                login_seq=login_seq,
            )
            raise SessionTakenOverError()

        logger.warning(
            f"pcr账号：{account.viewer_id} 会话探活失败，继续使用缓存：{error!r}"
        )
        return client

    async def _update_shared(
        self,
        key: SharedSessionKey,
        *,
        expires_at: Optional[int],
        expected: Optional[SharedSessionState] = None,
        login_seq: Optional[int] = None,
    ) -> None:
        """只更新共享会话的每日重置时间（探活成功后）。

        探活期间如果另一个客户端发布了新的登录，共享会话已经不是同一份，
        不能用这次旧探活结果改写新会话的 ``expires_at``。
        """
        if expected is None:
            return
        async with self.shared_sessions.request(key) as lease:
            if lease.session is None:
                return
            if login_seq is not None and (
                self.shared_sessions.login_generation(key) != login_seq
            ):
                return
            lease.publish(None, expires_at=expires_at)

    async def _mark_shared_invalidated(
        self,
        key: SharedSessionKey,
        *,
        expires_at: Optional[int],
        expected: Optional[SharedSessionState] = None,
        login_seq: Optional[int] = None,
    ) -> None:
        async with self.shared_sessions.request(key) as lease:
            current = lease.session
            if expected is None:
                # 我们开始探测/校验时还没有共享会话；如果期间别的客户端已经
                # 发布了新会话，不能把新会话误标成顶号失效。
                if current is not None:
                    return
            elif current is None:
                return
            if login_seq is not None and (
                self.shared_sessions.login_generation(key) != login_seq
            ):
                # 探活期间已经发布了更新的登录会话，不能把它标成顶号失效。
                return
            if expires_at is not None:
                lease.invalidate(expires_at=expires_at)
            else:
                lease.invalidate()

    def _new_client(self, account: Account):
        if account.platform != Platform.tw_id.value:
            return pcrclient(account.account, account.password, account.platform)
        return tw_pcrclient(
            account.account,
            account.password,
            account.viewer_id,
        )

    async def _perform_login(self, account: Account):
        client = self._new_client(account)
        try:
            await client.login()
        except NeedRefreshError:
            client = await self._refresh(account)
            await client.login()

        index = await check_client(client)
        if index:
            return client, index
        raise UnknowError("登录失败，请重试，很可能是网络问题")

    async def _reuse(
        self,
        account: Account,
        player: Tuple[int, int],
        cached: CachedSession,
        *,
        key: Optional[SharedSessionKey] = None,
    ) -> Optional[BaseClient]:
        """复用缓存客户端；必要时探活，但绝不因「被顶号」而自动登录。

        返回 ``None`` 表示会话到了每日重置时间、可以安全登录；调用方会走
        正常登录流程。``key`` 用于同步共享登录会话的失效/过期状态；台服
        传 ``None``。
        """
        client = cached.client
        shared_state = (
            self.shared_sessions.snapshot_key(key) if key is not None else None
        )
        login_seq = (
            self.shared_sessions.login_generation(key)
            if key is not None
            else None
        )
        if self._expired(cached):
            logger.info(
                f"pcr账号：{account.viewer_id} 的会话已过每日重置时间，按原流程登录"
            )
            self.cache.pop(player, None)
            return None
        if cached.invalidated or client.session_invalid:
            self._mark_invalid(account, cached)
            if key is not None:
                await self._mark_shared_invalidated(
                    key,
                    expires_at=cached.expires_at,
                    expected=shared_state,
                    login_seq=login_seq,
                )
            raise SessionTakenOverError()

        if monotonic() - cached.verified_at < self.verify_ttl:
            return client

        index, error = await probe_client(client, attempts=1)
        if index is not None:
            cached.verified_at = monotonic()
            cached.expires_at = _session_expires_at(index)
            if key is not None:
                await self._update_shared(
                    key,
                    expires_at=cached.expires_at,
                    expected=shared_state,
                    login_seq=login_seq,
                )
            return client
        if client.session_invalid or isinstance(
            error, (NeedReLoginError, SessionExpiredError)
        ):
            if self._expired(cached):
                # 探活期间正好过了每日重置，按原流程登录是游戏本身的行为
                self.cache.pop(player, None)
                return None
            self._mark_invalid(account, cached)
            if key is not None:
                await self._mark_shared_invalidated(
                    key,
                    expires_at=cached.expires_at,
                    expected=shared_state,
                    login_seq=login_seq,
                )
            raise SessionTakenOverError()

        # 网络/服务端临时错误：保留缓存与会话，不登录。调用方紧接着的真实
        # 请求会给出最终结果，网络恢复后也不用再次登录。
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
                "按顶号处理，不自动登录"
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
        """解绑后清掉这个账号自己的缓存；不清整个游戏角色的共享会话。

        同一个**游戏角色**可能还被其他 QQ / 插件绑定并使用同一份共享登录
        会话；解绑其中一个账号只应清理它自己的本地缓存和临时键别名，否则会
        让其他绑定下次请求被迫再次登录（可能把正在游戏的玩家顶下线）。
        """
        if account.viewer_id is not None:
            self.cache.pop((account.viewer_id, account.platform), None)
        if account.platform == Platform.tw_id.value:
            return
        if account.viewer_id is not None:
            identifier = account.account
            if not identifier:
                return
            pending = self.shared_sessions.pending_key(
                account.platform, identifier
            )
            self.shared_sessions.forget(pending)
            return
        pending = self.shared_sessions.pending_key(
            account.platform, self._pending_identifier(account)
        )
        self.shared_sessions.forget(pending)

    def remember(
        self, account: Account, client: BaseClient, index: Optional[object] = None
    ) -> None:
        """账号拿到 viewer_id 后，把客户端登记到正确的缓存键。

        ``index`` 是刚拉到的 ``LoadIndexResponse``；传入时会记下每日重置时间，
        到点后按原流程登录（这是游戏本身的重置，不会顶掉玩家）。B服/渠道服同时
        把会话头发布到共享登录会话。
        """
        if account.viewer_id is None:
            return
        player = (account.viewer_id, account.platform)
        self._remember(player, client, index)
        if account.platform == Platform.tw_id.value:
            return
        key = self.shared_sessions.key(account.viewer_id, account.platform)
        headers = getattr(client, "headers", None)
        # 只有客户端确实带着游戏会话头时才替换共享会话，避免一个没有会话头
        # 的客户端把别的客户端已经发布的会话清掉。
        if not isinstance(headers, dict) or not headers.get("SID"):
            headers = None
        publish_kwargs = {"viewer_id": account.viewer_id, "replace": True}
        if index is not None:
            publish_kwargs["expires_at"] = _session_expires_at(index)
        self.shared_sessions.record(
            key,
            headers,
            **publish_kwargs,
        )
        self._attach_shared(client, key)

    def clear(self) -> None:
        self.cache.clear()
        self.shared_sessions.clear()
