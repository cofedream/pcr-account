"""ClientSession：TTL 缓存、顶号不重登、每日重置、过期续期、台服分支。"""

import time
import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

from pcr_account import Account, RefreshAccount, SessionTakenOverError
from pcr_account import session as session_module
from pcr_client import (
    AccessKeyExpiredError,
    MaintenanceError,
    NeedRefreshError,
    Platform,
    SessionExpiredError,
)


class FakeClient:
    def __init__(self, fail_login=False):
        self.fail_login = fail_login
        self.login_calls = 0
        self.load_index_calls = 0
        self.viewer_id = 0
        self.session_invalid = False
        self.expired = False
        self.load_index_error = None

    async def login(self):
        self.login_calls += 1
        if self.fail_login:
            raise NeedRefreshError

    async def load_index(self):
        self.load_index_calls += 1
        if self.expired:
            # 真实客户端在 callapi 里同时置位 session_invalid
            self.session_invalid = True
            raise SessionExpiredError()
        if self.load_index_error is not None:
            raise self.load_index_error
        return object()


class FakeStore:
    def __init__(self, refresh=None):
        self.refresh = refresh
        self.updated = []

    async def query_refresh(self, account):
        return self.refresh

    async def add_account(self, user_id, values):
        self.updated.append((user_id, values))
        return None


class MaintenanceClient(FakeClient):
    """登录被维护拦截：不能触发续期、缓存或发布。"""

    def __init__(self):
        super().__init__()
        self.error = MaintenanceError("2026-12-30 18:00:00")

    async def login(self):
        self.login_calls += 1
        raise self.error


def make_account(platform=0, viewer_id=111):
    return Account(
        user_id=100,
        platform=platform,
        viewer_id=viewer_id,
        account="uid",
        password="old-key",
    )


class ClientSessionTests(unittest.IsolatedAsyncioTestCase):
    async def test_cache_hit_within_ttl_skips_all_requests(self):
        cached = FakeClient()
        session = session_module.ClientSession(FakeStore())
        account = make_account()
        session.remember(account, cached)
        with patch.object(session_module, "pcrclient") as pcrclient:
            client = await session.query(account)
        self.assertIs(client, cached)
        self.assertEqual(cached.login_calls, 0)
        self.assertEqual(cached.load_index_calls, 0)
        pcrclient.assert_not_called()

    async def test_cache_hit_after_ttl_probes_once(self):
        cached = FakeClient()
        session = session_module.ClientSession(FakeStore(), verify_ttl=0)
        account = make_account()
        session.remember(account, cached)
        client = await session.query(account)
        self.assertIs(client, cached)
        self.assertEqual(cached.login_calls, 0)
        self.assertEqual(cached.load_index_calls, 1)

    async def test_already_invalid_session_raises_without_network_or_relogin(self):
        cached = FakeClient()
        cached.session_invalid = True
        session = session_module.ClientSession(FakeStore())
        account = make_account()
        session.remember(account, cached)
        with patch.object(session_module, "pcrclient") as pcrclient:
            with self.assertRaises(SessionTakenOverError):
                await session.query(account)
        pcrclient.assert_not_called()
        self.assertEqual(cached.login_calls, 0)
        self.assertEqual(cached.load_index_calls, 0)

    async def test_probe_detects_takeover_and_never_relogins(self):
        cached = FakeClient()
        session = session_module.ClientSession(FakeStore(), verify_ttl=0)
        account = make_account()
        session.remember(account, cached)
        cached.expired = True

        with patch.object(session_module, "pcrclient") as pcrclient:
            with self.assertRaises(SessionTakenOverError):
                await session.query(account)
            # 第二次查询直接用失效标记，不再打游戏服、也不重登
            with self.assertRaises(SessionTakenOverError):
                await session.query(account)

        pcrclient.assert_not_called()
        self.assertEqual(cached.login_calls, 0)
        self.assertEqual(cached.load_index_calls, 1)
        self.assertTrue(session.cache[(111, 0)].invalidated)

    async def test_probe_network_error_keeps_cache(self):
        cached = FakeClient()
        cached.load_index_error = RuntimeError("network")
        session = session_module.ClientSession(FakeStore(), verify_ttl=0)
        account = make_account()
        session.remember(account, cached)
        with patch.object(session_module, "pcrclient") as pcrclient:
            client = await session.query(account)
        self.assertIs(client, cached)
        pcrclient.assert_not_called()
        self.assertEqual(cached.login_calls, 0)
        self.assertEqual(cached.load_index_calls, 1)
        self.assertFalse(session.cache[(111, 0)].invalidated)

    async def test_force_relogin_bypasses_cache_and_replaces_it(self):
        old = FakeClient()
        new = FakeClient()
        session = session_module.ClientSession(FakeStore())
        account = make_account()
        session.remember(account, old)
        with (
            patch.object(session_module, "pcrclient", return_value=new),
            patch.object(
                session_module, "check_client", AsyncMock(return_value=object())
            ),
        ):
            result = await session.query(account, True)
        self.assertIs(result, new)
        self.assertEqual(new.login_calls, 1)
        self.assertIs(session.cache[(111, 0)].client, new)

    async def test_daily_reset_relogins_instead_of_raising(self):
        old = FakeClient()
        new = FakeClient()
        session = session_module.ClientSession(FakeStore())
        account = make_account()
        session.remember(account, old)
        session.cache[(111, 0)].expires_at = int(time.time()) - 1
        with (
            patch.object(session_module, "pcrclient", return_value=new),
            patch.object(
                session_module, "check_client", AsyncMock(return_value=object())
            ),
        ):
            result = await session.query(account)
        self.assertIs(result, new)
        self.assertEqual(new.login_calls, 1)
        self.assertIs(session.cache[(111, 0)].client, new)

    async def test_takeover_before_daily_reset_never_relogins(self):
        cached = FakeClient()
        cached.expired = True
        session = session_module.ClientSession(FakeStore(), verify_ttl=0)
        account = make_account()
        session.remember(account, cached)
        session.cache[(111, 0)].expires_at = int(time.time()) + 3600
        with patch.object(session_module, "pcrclient") as pcrclient:
            with self.assertRaises(SessionTakenOverError):
                await session.query(account)
        pcrclient.assert_not_called()
        self.assertEqual(cached.login_calls, 0)

    async def test_remember_records_daily_reset_from_index(self):
        client = FakeClient()
        reset_at = int(time.time()) + 3600
        index = SimpleNamespace(daily_reset_time=reset_at)
        session = session_module.ClientSession(FakeStore())
        with (
            patch.object(session_module, "pcrclient", return_value=client),
            patch.object(session_module, "check_client", AsyncMock(return_value=index)),
        ):
            await session.query(make_account())
        self.assertEqual(session.cache[(111, 0)].expires_at, reset_at)

    async def test_probe_success_refreshes_daily_reset(self):
        cached = FakeClient()
        reset_at = int(time.time()) + 3600
        index = SimpleNamespace(daily_reset_time=reset_at)
        session = session_module.ClientSession(FakeStore(), verify_ttl=0)
        account = make_account()
        session.remember(account, cached)
        with patch.object(
            session_module, "probe_client", AsyncMock(return_value=(index, None))
        ):
            result = await session.query(account)
        self.assertIs(result, cached)
        self.assertEqual(cached.load_index_calls, 0)
        self.assertEqual(session.cache[(111, 0)].expires_at, reset_at)

    async def test_fresh_query_logs_in_and_caches(self):
        client = FakeClient()
        session = session_module.ClientSession(FakeStore())
        with (
            patch.object(session_module, "pcrclient", return_value=client),
            patch.object(
                session_module, "check_client", AsyncMock(return_value=object())
            ),
        ):
            result = await session.query(make_account())
        self.assertIs(result, client)
        self.assertEqual(client.login_calls, 1)
        self.assertIs(session.cache[(111, 0)].client, client)

    async def test_refresh_updates_credentials_and_retries(self):
        failing = FakeClient(fail_login=True)
        healthy = FakeClient()
        store = FakeStore(refresh=RefreshAccount(account="bili", password="pw"))
        session = session_module.ClientSession(store)
        with (
            patch.object(
                session_module, "pcrclient", side_effect=[failing, healthy]
            ),
            patch.object(
                session_module, "check_client", AsyncMock(return_value=object())
            ),
            patch.object(
                session_module,
                "get_access_key",
                AsyncMock(return_value=("new-uid", "new-key")),
            ) as get_key,
        ):
            account = make_account()
            account.refresh = "bili"
            result = await session.query(account)

        self.assertIs(result, healthy)
        self.assertEqual(account.account, "new-uid")
        self.assertEqual(account.password, "new-key")
        get_key.assert_awaited_once()
        self.assertEqual(store.updated[0][1]["password"], "new-key")
        self.assertIs(session.cache[(111, 0)].client, healthy)

    async def test_refresh_without_saved_password_raises(self):
        failing = FakeClient(fail_login=True)
        store = FakeStore(refresh=None)
        session = session_module.ClientSession(store)
        with (
            patch.object(session_module, "pcrclient", return_value=failing),
            patch.object(session_module, "get_access_key", AsyncMock()) as get_key,
        ):
            with self.assertRaises(AccessKeyExpiredError):
                await session.query(make_account())
        get_key.assert_not_awaited()

    async def test_tw_uses_tw_client_and_viewer_id(self):
        client = FakeClient()
        session = session_module.ClientSession(FakeStore())
        account = make_account(platform=Platform.tw_id.value)
        with (
            patch.object(session_module, "tw_pcrclient", return_value=client) as tw,
            patch.object(session_module, "pcrclient") as bcr,
            patch.object(
                session_module, "check_client", AsyncMock(return_value=object())
            ),
        ):
            await session.query(account)
        tw.assert_called_once_with("uid", "old-key", 111)
        bcr.assert_not_called()

    async def test_remember_without_viewer_id_does_not_cache(self):
        session = session_module.ClientSession(FakeStore())
        session.remember(make_account(viewer_id=None), FakeClient())
        self.assertEqual(session.cache, {})

    async def test_forget_removes_cached_client(self):
        session = session_module.ClientSession(FakeStore())
        session.remember(make_account(), FakeClient())
        session.forget(make_account())
        self.assertEqual(session.cache, {})

    async def test_maintenance_login_does_not_refresh_cache_or_publish(self):
        client = MaintenanceClient()
        store = FakeStore(refresh=RefreshAccount(account="bili", password="pw"))
        session = session_module.ClientSession(store)
        account = make_account()
        account.refresh = "bili"

        with (
            patch.object(session_module, "pcrclient", return_value=client),
            patch.object(
                session_module, "get_access_key", AsyncMock()
            ) as get_key,
        ):
            with self.assertRaises(MaintenanceError) as ctx:
                await session.query(account)

        self.assertIs(ctx.exception, client.error)
        self.assertEqual(client.login_calls, 1)
        get_key.assert_not_awaited()
        self.assertEqual(store.updated, [])
        self.assertEqual(session.cache, {})
        self.assertIsNone(session.shared_sessions.snapshot(111, 0))
        self.assertIsNone(session.shared_sessions.snapshot_key(
            session.shared_sessions.pending_key(0, "uid")
        ))

    async def test_maintenance_login_on_tw_does_not_cache(self):
        client = MaintenanceClient()
        session = session_module.ClientSession(FakeStore())
        account = make_account(platform=Platform.tw_id.value)
        with patch.object(session_module, "tw_pcrclient", return_value=client):
            with self.assertRaises(MaintenanceError):
                await session.query(account)
        self.assertEqual(client.login_calls, 1)
        self.assertEqual(session.cache, {})


if __name__ == "__main__":
    unittest.main()
