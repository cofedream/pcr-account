"""AccountService：绑定编排、默认账号、解绑、文件绑定、旧库自动导入。"""

import sqlite3
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

from pcr_account import AccountService, AccountSettings, AccountStore
from pcr_account import service as service_module
from pcr_client import Platform

async def fake_check_client(client):
    """check_client 的替身：按 client.viewer_id 返回对应的 index。"""
    return SimpleNamespace(
        user_info=SimpleNamespace(viewer_id=client.viewer_id, user_name="栞栞")
    )


class FakeSession:
    def __init__(self):
        self.forgotten = []
        self.remembered = []
        self.viewer_by_account = {}

    async def query(self, account, is_force=False):
        if account.viewer_id is None:
            account.viewer_id = self.viewer_by_account.setdefault(
                account.account, 111 + len(self.viewer_by_account)
            )
        account.name = "栞栞"
        return SimpleNamespace(viewer_id=account.viewer_id)

    def remember(self, account, client, index=None):
        self.remembered.append((account, client, index))

    def forget(self, account):
        self.forgotten.append(account)

    def clear(self):
        pass


class ServiceTestCase(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.tmpdir = tempfile.TemporaryDirectory()
        self.settings = AccountSettings.load(self.tmpdir.name)
        self.store = AccountStore(self.settings.db_path)
        await self.store.create_all()
        self.session = FakeSession()
        self.service = AccountService(
            self.settings, store=self.store, session=self.session
        )

    async def asyncTearDown(self):
        await self.store.close()
        self.tmpdir.cleanup()


class BindTests(ServiceTestCase):
    async def test_bind_by_access_key_saves_profile(self):
        with patch.object(
            service_module, "check_client", fake_check_client
        ):
            outcome = await self.service.bind_by_access_key(100, "123456", "key")
        self.assertEqual(outcome.account.name, "栞栞")
        self.assertEqual(outcome.account.viewer_id, 111)
        self.assertEqual(outcome.account.is_default, 1)
        self.assertIsNotNone(outcome.default)
        self.assertEqual(outcome.default.id, outcome.account.id)

    async def test_bind_by_password_saves_refresh_credentials(self):
        with (
            patch.object(
                service_module,
                "get_access_key",
                AsyncMock(return_value=("999", "access-key")),
            ),
            patch.object(
                service_module, "check_client", fake_check_client
            ),
        ):
            outcome = await self.service.bind_by_password(100, "bili", "pw")
        self.assertEqual(outcome.account.account, "999")
        self.assertEqual(outcome.account.password, "access-key")
        self.assertEqual(outcome.account.refresh, "bili")
        refresh = await self.store.query_refresh("bili")
        self.assertEqual(refresh.password, "pw")

    async def test_access_key_bind_clears_stale_refresh(self):
        with (
            patch.object(
                service_module,
                "get_access_key",
                AsyncMock(return_value=("999", "access-key")),
            ),
            patch.object(
                service_module, "check_client", fake_check_client
            ),
        ):
            await self.service.bind_by_password(100, "bili", "pw")
            await self.service.bind_by_access_key(100, "999", "new-key")
        accounts = await self.service.list_accounts(100)
        self.assertEqual(len(accounts), 1)
        self.assertIsNone(accounts[0].refresh)
        self.assertEqual(accounts[0].password, "new-key")

    async def test_bind_tw_uses_viewer_id_and_tw_platform(self):
        with patch.object(
            service_module, "check_client", fake_check_client
        ):
            outcome = await self.service.bind_by_tw(100, "short", "udid", 111)
        self.assertEqual(outcome.account.platform, Platform.tw_id.value)
        self.assertEqual(outcome.account.viewer_id, 111)

    async def test_second_bind_does_not_steal_default(self):
        with patch.object(
            service_module, "check_client", fake_check_client
        ):
            first = await self.service.bind_by_access_key(100, "111", "k1")
            second = await self.service.bind_by_access_key(100, "222", "k2")
        self.assertEqual(first.account.is_default, 1)
        self.assertEqual(second.account.is_default, 0)
        self.assertEqual((await self.service.default_account(100)).id, first.account.id)

    async def test_bind_with_default_flag_switches_default(self):
        with patch.object(
            service_module, "check_client", fake_check_client
        ):
            await self.service.bind_by_access_key(100, "111", "k1")
            second = await self.service.bind_by_access_key(
                100, "222", "k2", want_default=True
            )
        self.assertEqual(second.account.is_default, 1)
        self.assertEqual((await self.service.default_account(100)).id, second.account.id)


class DefaultAndUnbindTests(ServiceTestCase):
    async def test_unbind_by_platform_and_promote(self):
        with patch.object(
            service_module, "check_client", fake_check_client
        ):
            first = await self.service.bind_by_access_key(100, "111", "k1")
            await self.service.bind_by_access_key(100, "222", "k2")
        text = await self.service.unbind_text(100, "B服 1")
        self.assertIn("已解绑", text)
        self.assertEqual(len(await self.service.list_accounts(100)), 1)
        self.assertEqual(len(self.session.forgotten), 1)

    async def test_unbind_default_reports_promoted_account(self):
        with patch.object(
            service_module, "check_client", fake_check_client
        ):
            await self.service.bind_by_access_key(100, "111", "k1")
            await self.service.bind_by_access_key(100, "222", "k2")
        text = await self.service.unbind_text(100, "1")
        self.assertIn("已将", text)
        self.assertIn("设为默认账号", text)

    async def test_unbind_unknown_platform_does_not_touch_database(self):
        text = await self.service.unbind_text(100, "日服")
        self.assertIn("无法识别服务器", text)
        self.assertEqual(self.session.forgotten, [])

    async def test_switch_default_by_index(self):
        with patch.object(
            service_module, "check_client", fake_check_client
        ):
            await self.service.bind_by_access_key(100, "111", "k1")
            second = await self.service.bind_by_access_key(100, "222", "k2")
        text = await self.service.switch_default_text(100, "2")
        self.assertIn("已将默认账号切换为", text)
        self.assertEqual((await self.service.default_account(100)).id, second.account.id)

    async def test_switch_default_without_accounts(self):
        text = await self.service.switch_default_text(100, "1")
        self.assertIn("还没有绑定账号", text)

    async def test_select_account_uses_default_and_selector(self):
        with patch.object(
            service_module, "check_client", fake_check_client
        ):
            first = await self.service.bind_by_access_key(100, "111", "k1")
            await self.service.bind_by_access_key(100, "222", "k2")
        account, error = await self.service.select_account(100, "")
        self.assertIsNone(error)
        self.assertEqual(account.id, first.account.id)

        account, error = await self.service.select_account(100, "2")
        self.assertIsNone(error)
        self.assertEqual(account.viewer_id, 112)

        account, error = await self.service.select_account(100, "日服")
        self.assertIsNone(account)
        self.assertIn("无法识别账号", error)


class PlayerPrefsTests(ServiceTestCase):
    async def test_base_track_is_saved_and_verified(self):
        content = '<string name="uid">1234567890123456789012</string>'
        with patch.object(
            service_module, "check_client", fake_check_client
        ):
            outcome = await self.service.save_playerprefs(
                100, "base.track", content
            )
        self.assertIsNotNone(outcome.saved)
        self.assertTrue(outcome.verified)
        self.assertEqual(outcome.saved.platform, Platform.qu_id.value)
        accounts = await self.service.list_accounts(100)
        self.assertEqual(accounts[0].account, "1234567890123456789012")
        self.assertEqual(accounts[0].name, "栞栞")

    async def test_parse_failure_does_not_save(self):
        with self.assertRaises(ValueError):
            await self.service.save_playerprefs(100, "base.track", "no uid")
        self.assertEqual(await self.service.list_accounts(100), [])


class LegacyAutoImportTests(unittest.IsolatedAsyncioTestCase):
    async def test_init_imports_legacy_when_new_db_empty(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            legacy = Path(tmpdir) / "data.db"
            connection = sqlite3.connect(legacy)
            connection.execute(
                "CREATE TABLE account (id INTEGER PRIMARY KEY, user_id INTEGER, "
                "platform INTEGER, viewer_id INTEGER, account VARCHAR, "
                "password VARCHAR, name VARCHAR, refresh VARCHAR, is_default INTEGER)"
            )
            connection.execute(
                "INSERT INTO account (user_id, platform, viewer_id, account, password, name, refresh, is_default) "
                "VALUES (100, 0, 111, 'u1', 'k1', 'A', NULL, 1)"
            )
            connection.commit()
            connection.close()

            settings = AccountSettings.load(
                Path(tmpdir) / "account-data", legacy_db_path=legacy
            )
            service = AccountService(settings)
            try:
                result = await service.init()
                self.assertIsNotNone(result)
                self.assertEqual(result.accounts, 1)
                self.assertEqual(len(await service.list_accounts(100)), 1)
                # 第二次 init 是幂等的，不会重复导入
                self.assertIsNone(await service.init())
                self.assertEqual(len(await service.list_accounts(100)), 1)
            finally:
                await service.close()


if __name__ == "__main__":
    unittest.main()
