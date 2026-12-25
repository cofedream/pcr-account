"""共享登录会话：按游戏角色和服务器共享游戏会话状态与串行锁。

**共享登录会话**（见 GLOSSARY）让同一进程内的多个插件对同一个**游戏角色**
共用一份**游戏登录会话**。各插件仍保留自己的客户端对象和登录实现，只共享
会话状态：

- 键是 ``(viewer_id, platform)``；登录前还不知道 ``viewer_id`` 时用
  :meth:`SharedSessions.pending_key` 临时键串行，发布时拿到 ``viewer_id``
  后合并到正式键。
- 每个会话有一把可重入的异步锁。请求在锁内「采用 → 发送 → 发布」；登录
  在锁内「检查 → 登录 → 发布」。同一个登录任务里的嵌套请求可以重入锁，
  不会自锁。
- 登录权还按服务器串行（同一服务器同一时刻只有一次登录）。登录前
  ``viewer_id`` 未知，临时键无法提前对应到正式键；按服务器串行后，临时键
  登录与正式键登录不会并发，后拿到登录权的一方会重新检查是否已有有效会话。
- 锁内正在登录时，嵌套请求只参与串行，不采用/发布中间状态；登录结果由
  获得登录权的一方在最后一次性发布。这样登录失败不会把共享会话误标为
  有效。
- 状态只在进程内，不落盘、不跨进程。

外部客户端（例如 autopcr 自己的协议客户端）不需要依赖 ``BCRClient``，可以
直接用 :meth:`SharedSessions.request` 和 :meth:`SharedSessions.login`：

.. code-block:: python

    async with shared.request(key) as lease:
        lease.adopt(client.headers)          # 采用当前会话头
        response_headers = await send(...)   # 客户端自己发送请求
        lease.publish(updated_headers)       # 发布响应里的新会话头

    async with shared.login(key) as lease:
        if lease.session is not None and lease.session.is_valid():
            ...                              # 已有有效会话，直接复用
        else:
            ...                              # 登录；中间请求用 request(key)
            lease.publish(headers, viewer_id=viewer_id, expires_at=expires_at)

``BCRClient`` 可以通过 :meth:`SharedSessions.attach` 绑定一个请求钩子，由
``ClientSession`` 或外部接入代码决定何时绑定/解绑；绑定后每次 ``callapi``
自动完成「采用 → 发送 → 发布」。
"""

from __future__ import annotations

import asyncio
from contextlib import asynccontextmanager
from dataclasses import dataclass, field
from time import time
from typing import Any, AsyncIterator, Dict, Mapping, MutableMapping, Optional, Tuple

#: 组成游戏登录会话的请求头。``SID`` 存的是已经 MD5 过的请求头值。
SESSION_HEADER_NAMES: Tuple[str, ...] = (
    "SID",
    "REQUEST-ID",
    "DEVICE-ID",
    "APP-VER",
    "MANIFEST-VER",
    "RES-KEY",
)

_UNSET: Any = object()


def expires_at_from_daily_reset(value: object) -> Optional[int]:
    """把 ``LoadIndex.daily_reset_time`` 转成共享会话的 ``expires_at``。

    已经过去的时间视为「未知」，避免登录后立刻又被判定为过期而再次登录。
    """
    try:
        expires_at = int(value)  # type: ignore[arg-type]
    except (TypeError, ValueError):
        return None
    return expires_at if expires_at > int(time()) else None


def _coerce_viewer_id(value: object) -> Any:
    try:
        return int(value)  # type: ignore[arg-type]
    except (TypeError, ValueError):
        return value


@dataclass(frozen=True)
class SharedSessionKey:
    """共享会话的键：正式键 ``(viewer_id, platform)``，或登录前的临时键。"""

    viewer_id: Optional[int]
    platform: int
    pending_id: Optional[str] = None

    @classmethod
    def for_viewer(cls, viewer_id: int, platform: int) -> "SharedSessionKey":
        return cls(viewer_id=int(viewer_id), platform=int(platform))

    @classmethod
    def for_pending(cls, platform: int, identifier: object) -> "SharedSessionKey":
        return cls(
            viewer_id=None,
            platform=int(platform),
            pending_id=str(identifier),
        )

    @property
    def is_pending(self) -> bool:
        return self.viewer_id is None


@dataclass
class SharedSessionState:
    """一份共享登录会话的快照（读取方拿到的是副本）。

    是否「有效」由 :meth:`is_valid` 判断：未失效、未过每日重置、有
    ``viewer_id`` 且带 ``SID`` 会话头。``expires_at`` 为 ``None`` 表示未知
    每日重置时间，不按过期处理。
    """

    viewer_id: Optional[int] = None
    platform: int = 0
    headers: Dict[str, str] = field(default_factory=dict)
    expires_at: Optional[int] = None
    invalidated: bool = False

    def is_expired(self, now: Optional[float] = None) -> bool:
        if self.expires_at is None:
            return False
        return (time() if now is None else now) >= self.expires_at

    def is_valid(self, now: Optional[float] = None) -> bool:
        if self.invalidated or self.is_expired(now):
            return False
        if self.viewer_id is None:
            return False
        return bool(self.headers.get("SID"))

    def copy(self) -> "SharedSessionState":
        return SharedSessionState(
            viewer_id=self.viewer_id,
            platform=self.platform,
            headers=dict(self.headers),
            expires_at=self.expires_at,
            invalidated=self.invalidated,
        )


class _ReentrantAsyncLock:
    """同一个 asyncio 任务可重入的互斥锁。

    登录流程会在持锁期间发出嵌套请求；这些请求属于同一个任务，必须能重入，
    否则会自锁。其他任务仍然串行等待。
    """

    def __init__(self) -> None:
        self._lock = asyncio.Lock()
        self._owner: Optional[asyncio.Task] = None
        self._depth = 0
        self._waiters = 0

    async def acquire(self) -> None:
        task = asyncio.current_task()
        if task is not None and self._owner is task:
            self._depth += 1
            return
        self._waiters += 1
        try:
            await self._lock.acquire()
        finally:
            self._waiters -= 1
        self._owner = task
        self._depth = 1

    def release(self) -> None:
        task = asyncio.current_task()
        if self._owner is not task:
            raise RuntimeError("共享会话锁不是由当前任务持有")
        self._depth -= 1
        if self._depth == 0:
            self._owner = None
            self._lock.release()

    @property
    def in_use(self) -> bool:
        """是否有任务持有或正在等待这把锁；清理内部表时只看空闲的锁。"""
        return self._owner is not None or self._waiters > 0


def _select_session_headers(headers: Mapping[str, object]) -> Dict[str, str]:
    selected: Dict[str, str] = {}
    for name in SESSION_HEADER_NAMES:
        value = headers.get(name)
        if value is None:
            continue
        text = str(value)
        if text:
            selected[name] = text
    return selected


class SharedSessionLease:
    """在锁内使用共享会话的句柄。由 ``request`` / ``login`` 产生。"""

    def __init__(
        self,
        sessions: "SharedSessions",
        key: SharedSessionKey,
        state: Optional[SharedSessionState],
        *,
        kind: str,
        login_nested: bool = False,
    ) -> None:
        self._sessions = sessions
        self._key = key
        self._state = state
        self._kind = kind
        # 登录过程中同一任务的嵌套请求：只参与串行，不采用/发布中间状态。
        self._login_nested = login_nested
        # 进入租约时的全局发布序号：临时键发布 viewer_id 时据此判断正式键
        # 是否在本次登录期间已经被更新的登录发布过。
        self._start_seq = sessions._sequence

    @property
    def key(self) -> SharedSessionKey:
        return self._key

    @property
    def session(self) -> Optional[SharedSessionState]:
        if self._state is None:
            return None
        return self._state.copy()

    @property
    def headers(self) -> Dict[str, str]:
        if self._state is None:
            return {}
        return dict(self._state.headers)

    @property
    def viewer_id(self) -> Optional[int]:
        return None if self._state is None else self._state.viewer_id

    @property
    def expires_at(self) -> Optional[int]:
        return None if self._state is None else self._state.expires_at

    @property
    def invalidated(self) -> bool:
        return False if self._state is None else self._state.invalidated

    def adopt(self, target: MutableMapping[str, str]) -> None:
        """把当前共享会话的会话头采用到 ``target``（通常是客户端的请求头）。

        只覆盖共享会话负责的会话头；``target`` 里其它请求头保持不变。
        登录过程中的嵌套请求没有可采用的共享状态。
        """
        if self._login_nested or self._state is None:
            return
        for name in SESSION_HEADER_NAMES:
            value = self._state.headers.get(name)
            if value:
                target[name] = value

    def publish(
        self,
        headers: Optional[Mapping[str, object]] = None,
        *,
        viewer_id: object = _UNSET,
        expires_at: object = _UNSET,
        replace: bool = False,
        clear_invalidated: Optional[bool] = None,
    ) -> Optional[SharedSessionState]:
        """发布会话状态并返回发布后的快照。

        - ``headers`` 可以传客户端完整的请求头；只保存 :data:`SESSION_HEADER_NAMES`
          里的会话头。``replace=True`` 时用它们替换旧会话头，否则只更新给出的键。
        - ``viewer_id`` 给出且当前是临时键时，状态会合并到正式键。
        - ``expires_at`` 更新每日重置时间；传 ``None`` 表示未知。
        - 登录权的发布默认清除 ``invalidated``；请求的发布默认保留它。也可显式
          传 ``clear_invalidated`` 覆盖。
        - 登录过程中同一任务的嵌套请求不会发布中间状态；旧请求在更新的登录
          发布后也不会覆盖新会话。
        """
        if self._login_nested:
            return self.session
        state = self._target(create=True)
        if state is None:
            # 这个请求发出后已经有更新的登录发布到同一个键，丢弃过期回写。
            return self._sessions.snapshot_key(self._key)
        if headers is not None:
            selected = _select_session_headers(headers)
            if replace:
                state.headers = selected
            else:
                state.headers.update(selected)
        if viewer_id is not _UNSET and viewer_id is not None:
            state.viewer_id = _coerce_viewer_id(viewer_id)
        if expires_at is not _UNSET:
            state.expires_at = expires_at  # type: ignore[assignment]
        if clear_invalidated is None:
            clear_invalidated = self._kind == "login"
        if clear_invalidated:
            state.invalidated = False
        if self._key.is_pending and state.viewer_id is not None:
            result = self._merge_pending(state)
        else:
            self._sessions._states[self._key] = state
            self._sessions._mark_mutated(
                self._key, login=self._kind == "login"
            )
            result = state
        return result.copy()

    def invalidate(self, *, expires_at: object = _UNSET) -> None:
        """标记会话失效（顶号或探活失败）；``expires_at`` 可同时记录重置时间。"""
        if self._login_nested:
            return
        state = self._target(create=True)
        if state is None:
            return
        state.invalidated = True
        if expires_at is not _UNSET and expires_at is not None:
            state.expires_at = expires_at  # type: ignore[assignment]
        self._sessions._mark_mutated(self._key, login=False)

    def _merge_pending(self, state: SharedSessionState) -> SharedSessionState:
        if not self._key.is_pending or state.viewer_id is None:
            return state
        formal = SharedSessionKey.for_viewer(state.viewer_id, self._key.platform)
        self._sessions._redirects[self._key] = formal
        if self._sessions._states.get(self._key) is state:
            self._sessions._states.pop(self._key, None)
        if self._sessions._newer_login_published(formal, self._start_seq):
            # 正式键在本次临时键登录期间已经有更新的登录发布：保留正式会话，
            # 丢弃旧的临时键登录结果，只留下指向正式键的别名。
            effective = self._sessions._states.get(formal) or state
        else:
            self._sessions._states[formal] = state
            self._sessions._mark_mutated(
                formal, login=self._kind == "login"
            )
            effective = state
        self._sessions._bump(self._key)
        self._key = formal
        return effective

    def _target(self, *, create: bool) -> Optional[SharedSessionState]:
        """取得本次发布应写入的状态对象。

        请求持有的是进入锁时看到的状态；如果它已经被更新的登录替换，返回
        ``None``，避免旧请求把新会话覆盖回去。
        """
        if self._kind == "login":
            if self._state is None:
                if not create:
                    return None
                state = SharedSessionState(
                    viewer_id=self._key.viewer_id,
                    platform=self._key.platform,
                )
                self._sessions._states[self._key] = state
                self._state = state
            else:
                # 登录方是权威发布者；即使中间有临时键合并，也以本次登录为准。
                self._sessions._states[self._key] = self._state
            return self._state

        if self._state is None:
            if self._sessions._states.get(self._key) is not None:
                return None
            if not create:
                return None
            state = SharedSessionState(
                viewer_id=self._key.viewer_id,
                platform=self._key.platform,
            )
            self._sessions._states[self._key] = state
            self._state = state
            return state
        if self._sessions._states.get(self._key) is not self._state:
            return None
        return self._state


class SharedSessionLink:
    """绑定到某个共享会话键的请求钩子，供 ``BCRClient`` 这类客户端使用。

    ``BCRClient.bind_shared_session(shared.attach(key))`` 之后，每次
    ``callapi`` 都通过 :meth:`request` 在锁内采用/发布会话头。登录成功后如果
    键从临时键变成正式键，可用 :meth:`bind` 切换到正式键。
    """

    def __init__(self, sessions: "SharedSessions", key: SharedSessionKey) -> None:
        self._sessions = sessions
        self._key = key

    @property
    def key(self) -> SharedSessionKey:
        return self._key

    def bind(self, key: SharedSessionKey) -> "SharedSessionLink":
        self._key = key
        return self

    def request(self):
        return self._sessions.request(self._key)


class SharedSessions:
    """一个 ``AccountService`` 实例持有的共享登录会话集合。"""

    def __init__(self) -> None:
        self._states: Dict[SharedSessionKey, SharedSessionState] = {}
        self._locks: Dict[SharedSessionKey, _ReentrantAsyncLock] = {}
        self._login_depth: Dict[SharedSessionKey, int] = {}
        # 登录权按服务器串行：登录前 viewer_id 未知，临时键无法提前对应到
        # 正式键；同服务器同一时刻只允许一个登录，避免并发登录互相覆盖。
        self._login_gates: Dict[int, _ReentrantAsyncLock] = {}
        # 临时键合并到正式键后保留一个内部别名：已在临时键上等待的登录/请求
        # 拿到锁后能解析到正式键，不再重复登录。临时键本身不再有状态。
        self._redirects: Dict[SharedSessionKey, SharedSessionKey] = {}
        # 全局发布序号与每个键的最近一次发布序号、最近一次登录发布序号。
        self._sequence = 0
        self._revisions: Dict[SharedSessionKey, int] = {}
        self._login_seq: Dict[SharedSessionKey, int] = {}

    # ------------------------------------------------------------ 键与读取

    def key(self, viewer_id: int, platform: int) -> SharedSessionKey:
        return SharedSessionKey.for_viewer(viewer_id, platform)

    def pending_key(self, platform: int, identifier: object) -> SharedSessionKey:
        return SharedSessionKey.for_pending(platform, identifier)

    def snapshot(self, viewer_id: int, platform: int) -> Optional[SharedSessionState]:
        """按正式键读取共享会话快照；不存在返回 ``None``。只读，不触发登录。"""
        return self.snapshot_key(self.key(viewer_id, platform))

    def snapshot_key(self, key: SharedSessionKey) -> Optional[SharedSessionState]:
        state = self._states.get(key)
        return state.copy() if state is not None else None

    def is_valid(
        self, viewer_id: int, platform: int, *, now: Optional[float] = None
    ) -> bool:
        state = self.snapshot(viewer_id, platform)
        return bool(state is not None and state.is_valid(now))

    def login_generation(self, key: SharedSessionKey) -> int:
        """该键最近一次登录发布的序号；只读，用于确认期间没有新的登录。"""
        return self._login_seq.get(self.resolve_key(key), 0)

    def attach(self, key: SharedSessionKey) -> SharedSessionLink:
        return SharedSessionLink(self, key)

    def resolve_key(self, key: SharedSessionKey) -> SharedSessionKey:
        """把已合并的临时键解析成正式键；其它键原样返回。"""
        seen = set()
        while key not in seen:
            target = self._redirects.get(key)
            if target is None:
                break
            seen.add(key)
            key = target
        return key

    # ------------------------------------------------------------ 锁内作用域

    @asynccontextmanager
    async def request(self, key: SharedSessionKey) -> AsyncIterator[SharedSessionLease]:
        """请求作用域：锁内「采用 → 发送 → 发布」。

        同一任务嵌套在 :meth:`login` 里时只参与串行，不采用/发布中间状态。
        """
        key, lock = await self._acquire(key)
        try:
            if self._login_depth.get(key, 0) > 0:
                yield SharedSessionLease(
                    self, key, None, kind="request", login_nested=True
                )
            else:
                yield SharedSessionLease(
                    self, key, self._states.get(key), kind="request"
                )
        finally:
            lock.release()

    @asynccontextmanager
    async def login(self, key: SharedSessionKey) -> AsyncIterator[SharedSessionLease]:
        """登录权作用域：锁内「检查 → 登录 → 发布」。

        进入时返回当前状态快照；是否跳过登录由调用方根据 ``lease.session``
        决定。只有调用方最后调用 ``lease.publish(...)`` 才会更新共享会话。
        登录权按服务器串行（``key.platform``），临时键与正式键不会并发登录。
        """
        key, lock = await self._acquire(key)
        gate = self._login_gate_for(key.platform)
        try:
            await gate.acquire()
        except BaseException:
            lock.release()
            raise
        self._login_depth[key] = self._login_depth.get(key, 0) + 1
        try:
            yield SharedSessionLease(self, key, self._states.get(key), kind="login")
        finally:
            depth = self._login_depth.get(key, 0) - 1
            if depth <= 0:
                self._login_depth.pop(key, None)
            else:
                self._login_depth[key] = depth
            gate.release()
            lock.release()

    # ------------------------------------------------------------ 同步登记/清理

    def record(
        self,
        key: SharedSessionKey,
        headers: Optional[Mapping[str, object]] = None,
        *,
        viewer_id: object = _UNSET,
        expires_at: object = _UNSET,
        replace: bool = True,
        clear_invalidated: bool = False,
        force: bool = False,
    ) -> Optional[SharedSessionState]:
        """同步登记一次已经确认成功的会话（给同步接口如 ``remember`` 用）。

        正常请求/登录请走 :meth:`request` / :meth:`login` 的锁内作用域。
        同步路径无法等锁，因此这里只做状态保护：已经有不同的 ``SID`` 时拒绝
        用旧会话覆盖新会话（``force=True`` 才允许强制替换），并且默认保留
        ``invalidated``——只有登录权作用域里的发布会清除失效标记。
        """
        key = self.resolve_key(key)
        state = self._states.get(key)
        selected = (
            _select_session_headers(headers) if headers is not None else None
        )
        incoming_sid = selected.get("SID") if selected else None
        if state is not None and not force:
            current_sid = state.headers.get("SID")
            if incoming_sid and current_sid and incoming_sid != current_sid:
                return state.copy()
        if state is None:
            state = SharedSessionState(
                viewer_id=key.viewer_id,
                platform=key.platform,
            )
            self._states[key] = state
        if selected is not None:
            if replace:
                state.headers = selected
            else:
                state.headers.update(selected)
        if viewer_id is not _UNSET and viewer_id is not None:
            state.viewer_id = _coerce_viewer_id(viewer_id)
        if expires_at is not _UNSET:
            state.expires_at = expires_at  # type: ignore[assignment]
        if clear_invalidated:
            state.invalidated = False
        if key.is_pending and state.viewer_id is not None:
            formal = SharedSessionKey.for_viewer(state.viewer_id, key.platform)
            self._redirects[key] = formal
            existing = self._states.get(formal)
            if existing is not None and not force:
                existing_sid = existing.headers.get("SID")
                if incoming_sid and existing_sid and incoming_sid != existing_sid:
                    self._bump(key)
                    return existing.copy()
            self._states.pop(key, None)
            self._states[formal] = state
            # 同步登记也视为一次会话发布：探活途中的旧结果不能覆盖它。
            self._mark_mutated(formal, login=True)
            self._bump(key)
        else:
            self._states[key] = state
            self._mark_mutated(key, login=True)
        return state.copy()

    def forget(self, key: SharedSessionKey) -> None:
        """清除指定键自己的共享会话（不解析临时键别名）。

        解绑账号时调用方只应清理该账号自己的临时键，不能顺带清掉整个游戏
        角色被其他 QQ / 插件共用的正式键共享会话。
        """
        self._states.pop(key, None)
        self._redirects.pop(key, None)
        self._revisions.pop(key, None)
        self._login_seq.pop(key, None)
        if not key.is_pending:
            for source, target in list(self._redirects.items()):
                if target == key:
                    self._redirects.pop(source, None)
                    self._revisions.pop(source, None)
        self._drop_idle_lock(key)

    def clear(self) -> None:
        """清空所有共享会话（``AccountService.close`` 用）。"""
        self._states.clear()
        self._redirects.clear()
        self._revisions.clear()
        self._login_seq.clear()
        # 只清理空闲的锁；仍在使用的锁/登录深度留给正在退出的任务自行释放。
        self._locks = {
            key: lock for key, lock in self._locks.items() if lock.in_use
        }
        self._login_depth = {
            key: depth
            for key, depth in self._login_depth.items()
            if key in self._locks
        }
        self._login_gates = {
            platform: gate
            for platform, gate in self._login_gates.items()
            if gate.in_use
        }

    # ------------------------------------------------------------ 内部

    def _lock_for(self, key: SharedSessionKey) -> _ReentrantAsyncLock:
        lock = self._locks.get(key)
        if lock is None:
            lock = _ReentrantAsyncLock()
            self._locks[key] = lock
        return lock

    def _login_gate_for(self, platform: int) -> _ReentrantAsyncLock:
        gate = self._login_gates.get(platform)
        if gate is None:
            gate = _ReentrantAsyncLock()
            self._login_gates[platform] = gate
        return gate

    def _drop_idle_lock(self, key: SharedSessionKey) -> None:
        lock = self._locks.get(key)
        if lock is None or lock.in_use:
            return
        self._locks.pop(key, None)
        self._login_depth.pop(key, None)

    def _bump(self, key: SharedSessionKey) -> int:
        self._sequence += 1
        self._revisions[key] = self._sequence
        return self._sequence

    def _mark_mutated(self, key: SharedSessionKey, *, login: bool) -> None:
        seq = self._bump(key)
        if login:
            self._login_seq[key] = seq

    def _newer_login_published(
        self, key: SharedSessionKey, start_seq: int
    ) -> bool:
        return self._login_seq.get(key, 0) > start_seq

    async def _acquire(
        self, key: SharedSessionKey
    ) -> Tuple[SharedSessionKey, _ReentrantAsyncLock]:
        """获取键当前对应的锁；等锁期间临时键被合并到正式键时切换过去。"""
        while True:
            key = self.resolve_key(key)
            lock = self._lock_for(key)
            await lock.acquire()
            resolved = self.resolve_key(key)
            if resolved == key:
                return key, lock
            lock.release()
            key = resolved


__all__ = [
    "SESSION_HEADER_NAMES",
    "SharedSessionKey",
    "SharedSessionLease",
    "SharedSessionLink",
    "SharedSessionState",
    "SharedSessions",
    "expires_at_from_daily_reset",
]
