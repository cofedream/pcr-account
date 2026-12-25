"""ClientSession 接入共享登录会话：有效会话复用、发布、顶号与每日重置。"""

import asyncio
import json
import tempfile
import time
import unittest
from hashlib import md5
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

from pcr_account import (
    Account,
    AccountService,
    AccountSettings,
    ClientSession,
    SessionTakenOverError,
    SharedSessions,
)
from pcr_account import service as service_module
from pcr_account import session as session_module
from pcr_client import (
    BCRClient,
    Platform,
    SessionExpiredError,
    UnknowError,
)
from pcr_client.request import SourceIniGetMaintenanceStatusRequest


def future() -> int:
    return int(time.time()) + 3600


def past() -> int:
    return int(time.time()) - 1


def session_headers(sid: str = "shared-sid", request_id: str = "shared-req") -> dict:
    return {
        "SID": sid,
        "REQUEST-ID": request_id,
        "DEVICE-ID": "device",
        "APP-VER": "9.9.9",
        "MANIFEST-VER": "manifest",
        "RES-KEY": "res-key",
    }


def make_index(viewer_id: int = 111, reset_at=None):
    return SimpleNamespace(
        user_info=SimpleNamespace(viewer_id=viewer_id, user_name="栞栞"),
        daily_reset_time=reset_at,
    )


def make_account(
    *,
    user_id: int = 100,
    viewer_id=111,
    platform: int = 0,
    account: str = "uid",
    password: str = "old-key",
) -> Account:
    return Account(
        user_id=user_id,
        platform=platform,
        viewer_id=viewer_id,
        account=account,
        password=password,
    )


class FakeStore:
    def __init__(self, refresh=None):
        self.refresh = refresh
        self.updated = []

    async def query_refresh(self, account):
        return self.refresh

    async def add_account(self, user_id, values):
        self.updated.append((user_id, values))
        return None


class FakeClient:
    def __init__(
        self,
        *,
        viewer_id=111,
        headers=None,
        login_headers=None,
        login_error=None,
    ):
        self.viewer_id = viewer_id
        self.headers = dict(headers or {})
        self.login_headers = dict(login_headers or {})
        self.login_error = login_error
        self.session_invalid = False
        self.login_calls = 0
        self.load_index_calls = 0
        self.login_started = None
        self.login_gate = None
        self.shared_link = None

    def bind_shared_session(self, link):
        self.shared_link = link

    async def login(self):
        self.login_calls += 1
        if self.login_started is not None:
            self.login_started.set()
        if self.login_gate is not None:
            await self.login_gate.wait()
        if self.login_error is not None:
            raise self.login_error
        self.headers.update(self.login_headers)

    async def load_index(self):
        self.load_index_calls += 1
        return make_index(self.viewer_id)


class FakeResponse:
    def __init__(self, payload: dict):
        self.content = json.dumps(payload).encode("utf-8")
        self.elapsed = SimpleNamespace(total_seconds=lambda: 0.01)

    def raise_for_status(self):
        pass


class RecordingHttp:
    def __init__(self, payload: dict):
        self.payload = payload
        self.headers = None

    async def post(self, url, data=None, headers=None):
        self.headers = dict(headers)
        return FakeResponse(self.payload)


class SharedClientSessionTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.session = session_module.ClientSession(FakeStore())
        self.account = make_account()
        self.key = self.session.shared_sessions.key(111, 0)

    async def publish(self, sid="shared-sid", expires_at=None, invalidated=False):
        if expires_at is None:
            expires_at = future()
        async with self.session.shared_sessions.login(self.key) as lease:
            lease.publish(session_headers(sid), viewer_id=111, expires_at=expires_at)
            if invalidated:
                lease.invalidate()

    async def test_valid_shared_session_is_adopted_without_login(self):
        await self.publish()
        client = FakeClient(viewer_id=0)
        with (
            patch.object(session_module, "pcrclient", return_value=client) as factory,
            patch.object(session_module, "check_client", AsyncMock()) as check,
            patch.object(session_module, "get_access_key", AsyncMock()) as get_key,
        ):
            result = await self.session.query(self.account)

        self.assertIs(result, client)
        factory.assert_called_once_with("uid", "old-key", 0)
        check.assert_not_awaited()
        get_key.assert_not_awaited()
        self.assertEqual(client.login_calls, 0)
        self.assertEqual(client.load_index_calls, 0)
        self.assertEqual(client.headers["SID"], "shared-sid")
        self.assertEqual(client.headers["REQUEST-ID"], "shared-req")
        self.assertEqual(client.viewer_id, 111)
        self.assertFalse(client.session_invalid)
        self.assertIsNotNone(client.shared_link)
        snapshot = self.session.shared_session(self.account)
        self.assertTrue(snapshot.is_valid())

    async def test_response_from_query_returned_bcrclient_writes_back_to_shared(self):
        await self.publish("old-sid")
        http = RecordingHttp(
            {
                "data_headers": {
                    "result_code": 1,
                    "sid": "new-sid",
                    "request_id": "new-req",
                },
                "data": {"ok": 1},
            }
        )
        with patch("pcr_client.apiclient.get_http_client", return_value=object()):
            client = BCRClient("uid", "old-key", Platform.b_id.value)
        client.client = http
        with (
            patch.object(session_module, "pcrclient", return_value=client),
            patch.object(session_module, "check_client", AsyncMock()) as check,
        ):
            result = await self.session.query(self.account)
        self.assertIs(result, client)
        check.assert_not_awaited()

        await client.callapi(SourceIniGetMaintenanceStatusRequest())

        self.assertEqual(http.headers["SID"], "old-sid")
        snapshot = self.session.shared_sessions.snapshot(111, 0)
        self.assertEqual(
            snapshot.headers["SID"],
            md5(("new-sid" + "c!SID!n").encode("utf8")).hexdigest(),
        )
        self.assertEqual(snapshot.headers["REQUEST-ID"], "new-req")
        self.assertFalse(snapshot.invalidated)

    async def test_bind_flow_merges_pending_key_when_viewer_id_is_learned(self):
        account = make_account(viewer_id=None, password="key")
        reset_at = future()
        client = FakeClient(login_headers=session_headers("sid"))
        with (
            patch.object(session_module, "pcrclient", return_value=client),
            patch.object(
                session_module,
                "check_client",
                AsyncMock(return_value=make_index(111, reset_at)),
            ),
        ):
            result = await self.session.query(account)

        self.assertIs(result, client)
        self.assertEqual(client.login_calls, 1)
        snapshot = self.session.shared_sessions.snapshot(111, 0)
        self.assertEqual(snapshot.headers["SID"], "sid")
        self.assertEqual(snapshot.viewer_id, 111)
        self.assertEqual(snapshot.expires_at, reset_at)
        self.assertIsNone(
            self.session.shared_sessions.snapshot_key(self.session.shared_key(account))
        )

        # 另一条绑定（已知 viewer_id）直接采用，不再登录
        other_account = make_account(user_id=200)
        other_client = FakeClient(viewer_id=111)
        with (
            patch.object(session_module, "pcrclient", return_value=other_client) as factory,
            patch.object(session_module, "check_client", AsyncMock()) as check,
        ):
            second = await self.session.query(other_account)
        self.assertIs(second, other_client)
        factory.assert_called_once()
        check.assert_not_awaited()
        self.assertEqual(other_client.login_calls, 0)

    async def test_cached_client_adopts_new_shared_headers_without_login(self):
        cached = FakeClient(headers={"SID": "old-sid"})
        self.session.remember(
            self.account, cached, make_index(111, future())
        )
        self.assertEqual(
            self.session.shared_session(self.account).headers["SID"], "old-sid"
        )

        # 另一个客户端发布了新会话头
        async with self.session.shared_sessions.request(self.key) as lease:
            lease.publish(session_headers("new-sid", "new-req"), replace=True)

        with patch.object(session_module, "pcrclient") as factory:
            result = await self.session.query(self.account)

        self.assertIs(result, cached)
        factory.assert_not_called()
        self.assertEqual(cached.login_calls, 0)
        self.assertEqual(cached.load_index_calls, 0)
        self.assertEqual(cached.headers["SID"], "new-sid")
        self.assertEqual(cached.headers["REQUEST-ID"], "new-req")
        self.assertTrue(self.session.shared_session(self.account).is_valid())

    async def test_remember_does_not_overwrite_newer_shared_session(self):
        await self.publish("new-sid")
        old_client = FakeClient(headers=session_headers("old-sid"))

        self.session.remember(
            self.account, old_client, make_index(111, future())
        )

        snapshot = self.session.shared_session(self.account)
        self.assertEqual(snapshot.headers["SID"], "new-sid")

    async def test_remember_does_not_clear_invalidated(self):
        await self.publish("sid", invalidated=True)
        client = FakeClient(headers=session_headers("sid"))

        self.session.remember(self.account, client, make_index(111, future()))

        self.assertTrue(self.session.shared_session(self.account).invalidated)

    async def test_forget_keeps_shared_session_for_other_bindings(self):
        await self.publish("sid")
        other_account = make_account(user_id=200)
        self.session.remember(
            self.account,
            FakeClient(headers=session_headers("sid")),
            make_index(111, future()),
        )

        self.session.forget(self.account)

        snapshot = self.session.shared_session(other_account)
        self.assertIsNotNone(snapshot)
        self.assertEqual(snapshot.headers["SID"], "sid")
        self.assertTrue(snapshot.is_valid())

        # 另一个 QQ 仍能直接采用共享会话，不重新登录。
        client = FakeClient()
        with (
            patch.object(session_module, "pcrclient", return_value=client) as factory,
            patch.object(session_module, "check_client", AsyncMock()) as check,
        ):
            result = await self.session.query(other_account)
        self.assertIs(result, client)
        factory.assert_called_once_with("uid", "old-key", 0)
        check.assert_not_awaited()
        self.assertEqual(client.login_calls, 0)
        self.assertEqual(client.headers["SID"], "sid")

    async def test_probe_success_does_not_overwrite_newer_shared_expiry(self):
        self.session = session_module.ClientSession(FakeStore(), verify_ttl=0)
        cached = FakeClient(headers=session_headers("old-sid"))
        reset_at = future()
        self.session.remember(self.account, cached, make_index(111, reset_at))
        probe_started = asyncio.Event()
        release_probe = asyncio.Event()

        async def slow_probe(client, attempts=1):
            probe_started.set()
            await release_probe.wait()
            return make_index(111, reset_at + 100), None

        with patch.object(session_module, "probe_client", slow_probe):
            task = asyncio.create_task(self.session.query(self.account))
            await probe_started.wait()
            # 探活期间另一个客户端发布了更新的会话。
            async with self.session.shared_sessions.login(self.key) as lease:
                lease.publish(
                    session_headers("new-sid"),
                    replace=True,
                    expires_at=reset_at + 500,
                )
            release_probe.set()
            result = await asyncio.wait_for(task, timeout=1)

        self.assertIs(result, cached)
        snapshot = self.session.shared_sessions.snapshot(111, 0)
        self.assertEqual(snapshot.headers["SID"], "new-sid")
        self.assertEqual(snapshot.expires_at, reset_at + 500)

    async def test_query_existing_adopts_valid_shared_session_without_login(self):
        await self.publish("sid")
        client = FakeClient()
        with (
            patch.object(session_module, "pcrclient", return_value=client) as factory,
            patch.object(session_module, "check_client", AsyncMock()) as check,
        ):
            result = await self.session.query_existing(self.account)

        self.assertIs(result, client)
        factory.assert_called_once_with("uid", "old-key", 0)
        check.assert_not_awaited()
        self.assertEqual(client.login_calls, 0)
        self.assertEqual(client.headers["SID"], "sid")
        self.assertEqual(client.viewer_id, 111)
        self.assertTrue(self.session.shared_session(self.account).is_valid())

    async def test_query_existing_returns_none_without_valid_shared_session(self):
        # 没有共享会话
        with patch.object(session_module, "pcrclient") as factory:
            self.assertIsNone(await self.session.query_existing(self.account))
        factory.assert_not_called()

        # 被顶号失效
        await self.publish("sid", invalidated=True)
        with patch.object(session_module, "pcrclient") as factory:
            self.assertIsNone(await self.session.query_existing(self.account))
        factory.assert_not_called()

        # 已过每日重置（等价于检查后恰好跨过重置）
        await self.publish("sid2", expires_at=past())
        with patch.object(session_module, "pcrclient") as factory:
            self.assertIsNone(await self.session.query_existing(self.account))
        factory.assert_not_called()

    async def test_query_existing_does_not_fall_back_to_local_cache_only(self):
        cached = FakeClient(headers=session_headers("sid"))
        self.session.remember(self.account, cached, make_index(111, future()))
        # 模拟共享会话不存在：B服/渠道服没有可复用共享会话时应跳过，而不是用旧缓存。
        self.session.shared_sessions.clear()
        with patch.object(session_module, "pcrclient") as factory:
            self.assertIsNone(await self.session.query_existing(self.account))
        factory.assert_not_called()
        self.assertEqual(cached.login_calls, 0)

    async def test_query_existing_for_tw_uses_live_cache_only(self):
        session = session_module.ClientSession(FakeStore(), verify_ttl=0)
        account = make_account(platform=Platform.tw_id.value)
        cached = FakeClient()
        session.remember(account, cached, make_index(111, future()))
        with (
            patch.object(session_module, "tw_pcrclient") as factory,
            patch.object(session_module, "probe_client", AsyncMock()) as probe,
        ):
            result = await session.query_existing(account)
        self.assertIs(result, cached)
        factory.assert_not_called()
        probe.assert_not_awaited()

        session.cache[(111, Platform.tw_id.value)].expires_at = past()
        with patch.object(session_module, "tw_pcrclient") as factory:
            self.assertIsNone(await session.query_existing(account))
        factory.assert_not_called()

    async def test_query_logs_in_and_publishes_new_session(self):
        reset_at = future()
        client = FakeClient(
            login_headers=session_headers("fresh-sid", "fresh-req")
        )
        with (
            patch.object(session_module, "pcrclient", return_value=client) as factory,
            patch.object(
                session_module,
                "check_client",
                AsyncMock(return_value=make_index(111, reset_at)),
            ) as check,
        ):
            result = await self.session.query(self.account)

        self.assertIs(result, client)
        factory.assert_called_once_with("uid", "old-key", 0)
        check.assert_awaited_once()
        self.assertEqual(client.login_calls, 1)
        snapshot = self.session.shared_sessions.snapshot(111, 0)
        self.assertEqual(snapshot.headers["SID"], "fresh-sid")
        self.assertEqual(snapshot.viewer_id, 111)
        self.assertEqual(snapshot.expires_at, reset_at)
        self.assertFalse(snapshot.invalidated)
        self.assertTrue(snapshot.is_valid())
        self.assertIsNotNone(client.shared_link)

    async def test_daily_reset_allows_safe_relogin_and_clears_invalidated(self):
        await self.publish(expires_at=past(), invalidated=True)
        reset_at = future()
        client = FakeClient(login_headers=session_headers("reset-sid"))
        with (
            patch.object(session_module, "pcrclient", return_value=client),
            patch.object(
                session_module,
                "check_client",
                AsyncMock(return_value=make_index(111, reset_at)),
            ),
        ):
            result = await self.session.query(self.account)

        self.assertIs(result, client)
        self.assertEqual(client.login_calls, 1)
        snapshot = self.session.shared_sessions.snapshot(111, 0)
        self.assertFalse(snapshot.invalidated)
        self.assertEqual(snapshot.headers["SID"], "reset-sid")
        self.assertEqual(snapshot.expires_at, reset_at)

    async def test_takeover_raises_without_login_and_force_relogins(self):
        cached = FakeClient(headers=session_headers("old-sid"))
        self.session.remember(self.account, cached, make_index(111, future()))
        async with self.session.shared_sessions.request(self.key) as lease:
            lease.invalidate()

        with (
            patch.object(session_module, "pcrclient") as factory,
            patch.object(session_module, "check_client", AsyncMock()) as check,
        ):
            with self.assertRaises(SessionTakenOverError):
                await self.session.query(self.account)
            # 第二次仍然快速失败，不重登
            with self.assertRaises(SessionTakenOverError):
                await self.session.query(self.account)
        factory.assert_not_called()
        check.assert_not_awaited()
        self.assertEqual(cached.login_calls, 0)

        reset_at = future()
        fresh = FakeClient(login_headers=session_headers("fresh-sid"))
        with (
            patch.object(session_module, "pcrclient", return_value=fresh),
            patch.object(
                session_module,
                "check_client",
                AsyncMock(return_value=make_index(111, reset_at)),
            ),
        ):
            result = await self.session.query(self.account, True)

        self.assertIs(result, fresh)
        self.assertEqual(fresh.login_calls, 1)
        snapshot = self.session.shared_sessions.snapshot(111, 0)
        self.assertFalse(snapshot.invalidated)
        self.assertEqual(snapshot.headers["SID"], "fresh-sid")
        self.assertIs(self.session.cache[(111, 0)].client, fresh)

    async def test_probe_network_error_keeps_shared_session_and_does_not_relogin(self):
        self.session = session_module.ClientSession(FakeStore(), verify_ttl=0)
        cached = FakeClient(headers=session_headers("sid"))
        reset_at = future()
        self.session.remember(self.account, cached, make_index(111, reset_at))
        with (
            patch.object(
                session_module,
                "probe_client",
                AsyncMock(return_value=(None, RuntimeError("network"))),
            ) as probe,
            patch.object(session_module, "pcrclient") as factory,
        ):
            result = await self.session.query(self.account)

        self.assertIs(result, cached)
        factory.assert_not_called()
        probe.assert_awaited_once()
        self.assertEqual(cached.login_calls, 0)
        snapshot = self.session.shared_sessions.snapshot(111, 0)
        self.assertFalse(snapshot.invalidated)
        self.assertEqual(snapshot.headers["SID"], "sid")
        self.assertEqual(snapshot.expires_at, reset_at)

    async def test_probe_takeover_marks_shared_session_invalidated(self):
        self.session = session_module.ClientSession(FakeStore(), verify_ttl=0)
        cached = FakeClient(headers=session_headers("sid"))
        self.session.remember(
            self.account, cached, make_index(111, future())
        )
        with (
            patch.object(
                session_module,
                "probe_client",
                AsyncMock(return_value=(None, SessionExpiredError())),
            ),
            patch.object(session_module, "pcrclient") as factory,
        ):
            with self.assertRaises(SessionTakenOverError):
                await self.session.query(self.account)

        factory.assert_not_called()
        self.assertEqual(cached.login_calls, 0)
        self.assertTrue(self.session.shared_sessions.snapshot(111, 0).invalidated)

    async def test_failed_force_login_does_not_mark_shared_session_valid(self):
        cached = FakeClient(headers=session_headers("old-sid"))
        self.session.remember(self.account, cached, make_index(111, future()))
        async with self.session.shared_sessions.request(self.key) as lease:
            lease.invalidate()

        failing = FakeClient(login_error=RuntimeError("boom"))
        with (
            patch.object(session_module, "pcrclient", return_value=failing),
            patch.object(session_module, "check_client", AsyncMock()) as check,
        ):
            with self.assertRaises(RuntimeError):
                await self.session.query(self.account, True)

        check.assert_not_awaited()
        snapshot = self.session.shared_sessions.snapshot(111, 0)
        self.assertTrue(snapshot.invalidated)
        self.assertEqual(snapshot.headers["SID"], "old-sid")

    async def test_failed_verification_does_not_publish_shared_session(self):
        client = FakeClient(login_headers=session_headers("partial"))
        with (
            patch.object(session_module, "pcrclient", return_value=client),
            patch.object(
                session_module, "check_client", AsyncMock(return_value=None)
            ),
        ):
            with self.assertRaises(UnknowError):
                await self.session.query(self.account)

        self.assertFalse(self.session.shared_sessions.is_valid(111, 0))

    async def test_same_role_used_by_two_bindings_shares_login(self):
        other_account = make_account(user_id=200)
        reset_at = future()
        client = FakeClient(login_headers=session_headers("sid"))
        with (
            patch.object(session_module, "pcrclient", return_value=client) as factory,
            patch.object(
                session_module,
                "check_client",
                AsyncMock(return_value=make_index(111, reset_at)),
            ),
        ):
            first = await self.session.query(self.account)
            second = await self.session.query(other_account)

        self.assertIs(first, client)
        self.assertIs(second, client)
        factory.assert_called_once()
        self.assertEqual(client.login_calls, 1)

    async def test_concurrent_queries_login_once(self):
        first_account = make_account(user_id=100)
        second_account = make_account(user_id=200)
        started = asyncio.Event()
        gate = asyncio.Event()
        client = FakeClient(login_headers=session_headers("sid"))
        client.login_started = started
        client.login_gate = gate
        other = FakeClient(login_headers=session_headers("other"))
        reset_at = future()
        with (
            patch.object(
                session_module, "pcrclient", side_effect=[client, other]
            ) as factory,
            patch.object(
                session_module,
                "check_client",
                AsyncMock(return_value=make_index(111, reset_at)),
            ),
        ):
            first_task = asyncio.create_task(self.session.query(first_account))
            await started.wait()
            second_task = asyncio.create_task(self.session.query(second_account))
            await asyncio.sleep(0.02)
            # 第一个登录还在进行时，第二个查询在登录锁上等待，不会重复登录
            self.assertEqual(factory.call_count, 1)
            gate.set()
            first, second = await asyncio.wait_for(
                asyncio.gather(first_task, second_task), timeout=1
            )

        self.assertIs(first, client)
        self.assertIs(second, client)
        self.assertEqual(client.login_calls, 1)
        self.assertEqual(factory.call_count, 1)
        self.assertEqual(other.login_calls, 0)

    async def test_new_binding_and_existing_binding_of_same_role_login_once(self):
        """临时键（新绑定）与正式键（已绑定 QQ）并发时也只登录一次。"""
        pending_account = make_account(user_id=100, viewer_id=None)
        formal_account = make_account(user_id=200, viewer_id=111)
        started = asyncio.Event()
        gate = asyncio.Event()
        pending_client = FakeClient(login_headers=session_headers("sid-from-new"))
        pending_client.login_started = started
        pending_client.login_gate = gate
        formal_client = FakeClient()
        reset_at = future()
        with (
            patch.object(
                session_module,
                "pcrclient",
                side_effect=[pending_client, formal_client],
            ) as factory,
            patch.object(
                session_module,
                "check_client",
                AsyncMock(return_value=make_index(111, reset_at)),
            ) as check,
        ):
            first_task = asyncio.create_task(
                self.session.query(pending_account, True)
            )
            await started.wait()
            second_task = asyncio.create_task(
                self.session.query(formal_account)
            )
            await asyncio.sleep(0.02)
            # 正式键登录在等临时键登录的登录权，没有并发创建第二个登录客户端。
            self.assertEqual(factory.call_count, 1)
            self.assertFalse(second_task.done())
            gate.set()
            first, second = await asyncio.wait_for(
                asyncio.gather(first_task, second_task), timeout=2
            )

        self.assertIs(first, pending_client)
        self.assertIs(second, formal_client)
        self.assertEqual(pending_client.login_calls, 1)
        self.assertEqual(formal_client.login_calls, 0)
        self.assertEqual(factory.call_count, 2)
        check.assert_awaited_once()
        snapshot = self.session.shared_sessions.snapshot(111, 0)
        self.assertEqual(snapshot.headers["SID"], "sid-from-new")
        self.assertTrue(snapshot.is_valid())

    async def test_tw_client_does_not_use_shared_session(self):
        account = make_account(platform=Platform.tw_id.value)
        tw = FakeClient(viewer_id=111)
        with (
            patch.object(session_module, "tw_pcrclient", return_value=tw) as tw_factory,
            patch.object(session_module, "pcrclient") as bcr,
            patch.object(
                session_module,
                "check_client",
                AsyncMock(return_value=make_index(111, future())),
            ),
        ):
            result = await self.session.query(account)

        self.assertIs(result, tw)
        tw_factory.assert_called_once_with("uid", "old-key", 111)
        bcr.assert_not_called()
        self.assertEqual(tw.login_calls, 1)
        self.assertIsNone(self.session.shared_sessions.snapshot(111, Platform.tw_id.value))
        self.assertIsNone(self.session.shared_session(account))


class AccountServiceSharedSessionTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)

    def make_service(self, name: str = "data") -> AccountService:
        from pathlib import Path

        settings = AccountSettings(Path(self._tmp.name) / name)
        service = AccountService(settings)
        self.addAsyncCleanup(service.close)
        return service

    async def test_service_exposes_shared_sessions_and_snapshot(self):
        service = self.make_service()
        account = make_account()
        shared = service.shared_sessions
        key = shared.key(111, 0)
        async with shared.login(key) as lease:
            lease.publish(session_headers("sid"), viewer_id=111, expires_at=future())

        snapshot = service.shared_session(account)
        self.assertIsNotNone(snapshot)
        self.assertEqual(snapshot.headers["SID"], "sid")
        self.assertTrue(snapshot.is_valid())
        self.assertTrue(shared.is_valid(111, 0))

    async def test_independent_services_are_isolated(self):
        first = self.make_service("first")
        second = self.make_service("second")
        self.assertIsNot(first.shared_sessions, second.shared_sessions)

        async with first.shared_sessions.login(first.shared_sessions.key(111, 0)) as lease:
            lease.publish(session_headers("sid"), viewer_id=111, expires_at=future())

        self.assertTrue(first.shared_sessions.is_valid(111, 0))
        self.assertIsNone(second.shared_sessions.snapshot(111, 0))
        self.assertIsNone(second.shared_session(make_account()))

    async def test_close_clears_shared_sessions(self):
        service = self.make_service()
        shared = service.shared_sessions
        async with shared.login(shared.key(111, 0)) as lease:
            lease.publish(session_headers("sid"), viewer_id=111, expires_at=future())
        await service.close()
        self.assertIsNone(shared.snapshot(111, 0))

    async def test_bind_publishes_shared_session(self):
        service = self.make_service()
        await service.init()
        reset_at = future()
        index = make_index(111, reset_at)
        client = FakeClient(
            viewer_id=111, login_headers=session_headers("bound-sid")
        )
        check = AsyncMock(return_value=index)
        with (
            patch.object(session_module, "pcrclient", return_value=client),
            patch.object(session_module, "check_client", check),
            patch.object(service_module, "check_client", check),
        ):
            outcome = await service.bind_by_access_key(100, "uid", "key")

        snapshot = service.shared_session(outcome.account)
        self.assertIsNotNone(snapshot)
        self.assertEqual(snapshot.headers["SID"], "bound-sid")
        self.assertEqual(snapshot.viewer_id, 111)
        self.assertEqual(snapshot.expires_at, reset_at)
        self.assertFalse(snapshot.invalidated)

    async def test_service_owns_and_injects_shared_sessions(self):
        from pathlib import Path

        session = ClientSession(FakeStore(), shared_sessions=SharedSessions())
        previous = session.shared_sessions
        service = AccountService(
            AccountSettings(Path(self._tmp.name) / "owned"), session=session
        )
        self.addAsyncCleanup(service.close)

        self.assertIs(service.session, session)
        self.assertIs(session.shared_sessions, service.shared_sessions)
        # AccountService 自己持有并注入，而不是沿用 session 自带的那一份。
        self.assertIsNot(service.shared_sessions, previous)

    async def test_query_existing_delegates_without_login(self):
        service = self.make_service()
        account = make_account()
        shared = service.shared_sessions
        async with shared.login(shared.key(111, 0)) as lease:
            lease.publish(
                session_headers("sid"), viewer_id=111, expires_at=future()
            )

        client = FakeClient()
        with (
            patch.object(session_module, "pcrclient", return_value=client) as factory,
            patch.object(session_module, "check_client", AsyncMock()) as check,
        ):
            result = await service.query_existing(account)

        self.assertIs(result, client)
        factory.assert_called_once_with("uid", "old-key", 0)
        check.assert_not_awaited()
        self.assertEqual(client.login_calls, 0)
        self.assertEqual(client.headers["SID"], "sid")


if __name__ == "__main__":
    unittest.main()
