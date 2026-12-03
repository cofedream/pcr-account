"""ClientSession：缓存、过期续期、台服分支。"""

import unittest
from unittest.mock import AsyncMock, patch

from pcr_account import Account, RefreshAccount
from pcr_account import session as session_module
from pcr_client import AccessKeyExpiredError, NeedRefreshError, Platform


class FakeClient:
    def __init__(self, fail_login=False):
        self.fail_login = fail_login
        self.login_calls = 0
        self.viewer_id = 0

    async def login(self):
        self.login_calls += 1
        if self.fail_login:
            raise NeedRefreshError


class FakeStore:
    def __init__(self, refresh=None):
        self.refresh = refresh
        self.updated = []

    async def query_refresh(self, account):
        return self.refresh

    async def add_account(self, user_id, values):
        self.updated.append((user_id, values))
        return None


def make_account(platform=0, viewer_id=111):
    return Account(
        user_id=100,
        platform=platform,
        viewer_id=viewer_id,
        account="uid",
        password="old-key",
    )


class ClientSessionTests(unittest.IsolatedAsyncioTestCase):
    async def test_cache_hit_skips_login(self):
        cached = FakeClient()
        store = FakeStore()
        session = session_module.ClientSession(store)
        session.cache[(111, 0)] = cached
        with patch.object(session_module, "check_client", AsyncMock(return_value=object())):
            client = await session.query(make_account())
        self.assertIs(client, cached)
        self.assertEqual(cached.login_calls, 0)

    async def test_fresh_query_logs_in_and_caches(self):
        client = FakeClient()
        store = FakeStore()
        session = session_module.ClientSession(store)
        with (
            patch.object(session_module, "pcrclient", return_value=client),
            patch.object(session_module, "check_client", AsyncMock(return_value=object())),
        ):
            result = await session.query(make_account())
        self.assertIs(result, client)
        self.assertEqual(client.login_calls, 1)
        self.assertIs(session.cache[(111, 0)], client)

    async def test_refresh_updates_credentials_and_retries(self):
        failing = FakeClient(fail_login=True)
        healthy = FakeClient()
        store = FakeStore(refresh=RefreshAccount(account="bili", password="pw"))
        session = session_module.ClientSession(store)
        with (
            patch.object(
                session_module, "pcrclient", side_effect=[failing, healthy]
            ),
            patch.object(session_module, "check_client", AsyncMock(return_value=object())),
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
        self.assertIs(session.cache[(111, 0)], healthy)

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
        store = FakeStore()
        session = session_module.ClientSession(store)
        account = make_account(platform=Platform.tw_id.value)
        with (
            patch.object(session_module, "tw_pcrclient", return_value=client) as tw,
            patch.object(session_module, "pcrclient") as bcr,
            patch.object(session_module, "check_client", AsyncMock(return_value=object())),
        ):
            await session.query(account)
        tw.assert_called_once_with("uid", "old-key", 111)
        bcr.assert_not_called()

    async def test_forget_removes_cached_client(self):
        session = session_module.ClientSession(FakeStore())
        session.cache[(111, 0)] = FakeClient()
        session.forget(make_account())
        self.assertEqual(session.cache, {})


if __name__ == "__main__":
    unittest.main()
