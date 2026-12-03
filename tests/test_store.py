"""AccountStore：默认账号、多账号 upsert/删除、旧库导入。"""

import sqlite3
import tempfile
import unittest
from pathlib import Path

from pcr_account import AccountStore, RefreshAccount


class StoreTestCase(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.tmpdir = tempfile.TemporaryDirectory()
        self.db_path = str(Path(self.tmpdir.name) / "test.db")
        self.store = AccountStore(self.db_path)
        await self.store.create_all()

    async def asyncTearDown(self):
        await self.store.close()
        self.tmpdir.cleanup()

    async def account_names(self, user_id):
        return [
            (item.name, item.is_default)
            for item in await self.store.query_account(user_id)
        ]


class AccountDefaultTests(StoreTestCase):
    async def test_first_account_becomes_default(self):
        account = await self.store.add_account(
            100, {"platform": 0, "viewer_id": 111, "account": "u1", "name": "A"}
        )
        self.assertEqual(account.is_default, 1)
        self.assertIs((await self.store.query_default_account(100)).id, account.id)

    async def test_multi_account_same_platform(self):
        first = await self.store.add_account(
            100, {"platform": 0, "viewer_id": 111, "account": "u1", "name": "A"}
        )
        second = await self.store.add_account(
            100, {"platform": 0, "viewer_id": 222, "account": "u2", "name": "B"}
        )
        self.assertEqual(await self.account_names(100), [("A", 1), ("B", 0)])
        self.assertNotEqual(first.id, second.id)

    async def test_bind_default_flag_switches_default(self):
        await self.store.add_account(
            100, {"platform": 0, "viewer_id": 111, "account": "u1", "name": "A"}
        )
        await self.store.add_account(
            100,
            {
                "platform": 1,
                "viewer_id": 222,
                "account": "u2",
                "name": "B",
                "is_default": 1,
            },
        )
        self.assertEqual(await self.account_names(100), [("A", 0), ("B", 1)])
        self.assertEqual((await self.store.query_default_account(100)).name, "B")

    async def test_rebind_same_viewer_updates_in_place(self):
        await self.store.add_account(
            100, {"platform": 0, "viewer_id": 111, "account": "u1", "name": "A"}
        )
        await self.store.add_account(
            100,
            {
                "platform": 0,
                "viewer_id": 111,
                "account": "u1",
                "password": "new-key",
                "name": "A2",
            },
        )
        accounts = await self.store.query_account(100)
        self.assertEqual(len(accounts), 1)
        self.assertEqual(accounts[0].name, "A2")
        self.assertEqual(accounts[0].password, "new-key")

    async def test_update_by_explicit_id_keeps_default(self):
        first = await self.store.add_account(
            100, {"platform": 0, "viewer_id": 111, "account": "u1", "name": "A"}
        )
        await self.store.add_account(
            100, {"platform": 1, "viewer_id": 222, "account": "u2", "name": "B"}
        )
        await self.store.add_account(100, {"id": first.id, "name": "A3"})
        self.assertEqual(await self.account_names(100), [("A3", 1), ("B", 0)])

    async def test_set_default_account(self):
        first = await self.store.add_account(
            100, {"platform": 0, "viewer_id": 111, "account": "u1", "name": "A"}
        )
        second = await self.store.add_account(
            100, {"platform": 0, "viewer_id": 222, "account": "u2", "name": "B"}
        )
        await self.store.set_default_account(100, second.id)
        self.assertEqual(await self.account_names(100), [("A", 0), ("B", 1)])
        self.assertEqual((await self.store.query_default_account(100)).id, second.id)
        # 别人的账号不允许被切换
        self.assertIsNone(await self.store.set_default_account(101, first.id))

    async def test_delete_default_promotes_next_account(self):
        first = await self.store.add_account(
            100, {"platform": 0, "viewer_id": 111, "account": "u1", "name": "A"}
        )
        second = await self.store.add_account(
            100, {"platform": 0, "viewer_id": 222, "account": "u2", "name": "B"}
        )
        deleted = await self.store.delete_account(100, first.id)
        self.assertEqual(deleted.id, first.id)
        self.assertEqual(await self.account_names(100), [("B", 1)])
        self.assertEqual((await self.store.query_default_account(100)).id, second.id)

    async def test_delete_other_users_account_is_ignored(self):
        first = await self.store.add_account(
            100, {"platform": 0, "viewer_id": 111, "account": "u1", "name": "A"}
        )
        self.assertIsNone(await self.store.delete_account(101, first.id))
        self.assertEqual(len(await self.store.query_account(100)), 1)

    async def test_delete_last_account_cleans_refresh_credentials(self):
        await self.store.add_account(
            100,
            {
                "platform": 0,
                "viewer_id": 111,
                "account": "u1",
                "name": "A",
                "refresh": "bili-account",
            },
        )
        await self.store.add_refresh(
            RefreshAccount(account="bili-account", password="pw")
        )
        account = (await self.store.query_account(100))[0]
        await self.store.delete_account(100, account.id)
        self.assertIsNone(await self.store.query_refresh("bili-account"))

    async def test_change_access_by_platform(self):
        first = await self.store.add_account(
            100, {"platform": 0, "viewer_id": 111, "account": "u1", "name": "A"}
        )
        second = await self.store.add_account(
            100, {"platform": 1, "viewer_id": 222, "account": "u2", "name": "B"}
        )
        await self.store.change_access(100, 2, platform=0)
        accounts = await self.store.query_account(100)
        self.assertEqual(accounts[0].allow_others, 2)
        self.assertEqual(accounts[1].allow_others, 0)
        self.assertEqual(first.id, accounts[0].id)
        self.assertEqual(second.id, accounts[1].id)

    async def test_query_accounts_by_users(self):
        await self.store.add_account(
            100, {"platform": 0, "viewer_id": 111, "account": "u1", "name": "A"}
        )
        await self.store.add_account(
            200, {"platform": 0, "viewer_id": 222, "account": "u2", "name": "B"}
        )
        self.assertEqual(
            {item.user_id for item in await self.store.query_accounts_by_users([100, 200])},
            {100, 200},
        )
        self.assertEqual(await self.store.query_accounts_by_users([]), [])
        self.assertEqual(await self.store.count_accounts(), 2)


class LegacyMigrationTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.tmpdir = tempfile.TemporaryDirectory()
        self.db_path = str(Path(self.tmpdir.name) / "legacy.db")

    async def asyncTearDown(self):
        self.tmpdir.cleanup()

    def _create_legacy_table(self, with_default: bool = False):
        connection = sqlite3.connect(self.db_path)
        extra = ", is_default INTEGER NOT NULL DEFAULT 0" if with_default else ""
        connection.execute(
            "CREATE TABLE account ("
            "id INTEGER PRIMARY KEY, user_id INTEGER NOT NULL, "
            "platform INTEGER NOT NULL, viewer_id INTEGER, allow_others INTEGER, "
            f"account VARCHAR, password VARCHAR, name VARCHAR, refresh VARCHAR{extra})"
        )
        connection.execute(
            "INSERT INTO account (user_id, platform, viewer_id, name) VALUES (1, 0, 111, 'A')"
        )
        connection.execute(
            "INSERT INTO account (user_id, platform, viewer_id, name) VALUES (1, 1, 222, 'B')"
        )
        connection.execute(
            "INSERT INTO account (user_id, platform, viewer_id, name) VALUES (2, 0, 333, 'C')"
        )
        connection.commit()
        connection.close()

    async def test_create_all_backfills_default_accounts(self):
        self._create_legacy_table()
        store = AccountStore(self.db_path)
        await store.create_all()
        try:
            first_user = await store.query_account(1)
            self.assertEqual(
                [(item.name, item.is_default) for item in first_user],
                [("A", 1), ("B", 0)],
            )
            self.assertEqual((await store.query_default_account(2)).name, "C")
            # 再跑一次迁移不应该改变结果
            await store.create_all()
            self.assertEqual(
                [(item.name, item.is_default) for item in await store.query_account(1)],
                [("A", 1), ("B", 0)],
            )
        finally:
            await store.close()

    def _create_legacy_db(self):
        connection = sqlite3.connect(self.db_path)
        connection.execute(
            "CREATE TABLE account ("
            "id INTEGER PRIMARY KEY, user_id INTEGER NOT NULL, "
            "platform INTEGER NOT NULL, viewer_id INTEGER, allow_others INTEGER, "
            "account VARCHAR, password VARCHAR, name VARCHAR, refresh VARCHAR, "
            "is_default INTEGER NOT NULL DEFAULT 0)"
        )
        connection.execute(
            "INSERT INTO account (user_id, platform, viewer_id, account, password, name, refresh, is_default) "
            "VALUES (1, 0, 111, 'u1', 'k1', 'A', 'bili-a', 0)"
        )
        connection.execute(
            "INSERT INTO account (user_id, platform, viewer_id, account, password, name, refresh, is_default) "
            "VALUES (1, 1, 222, 'u2', 'k2', 'B', NULL, 1)"
        )
        connection.execute(
            "CREATE TABLE refreshaccount (account VARCHAR PRIMARY KEY, password VARCHAR NOT NULL)"
        )
        connection.execute(
            "INSERT INTO refreshaccount (account, password) VALUES ('bili-a', 'pw-a')"
        )
        connection.commit()
        connection.close()

    async def test_import_legacy_preserves_accounts_and_refresh(self):
        self._create_legacy_db()
        new_path = str(Path(self.tmpdir.name) / "new.db")
        store = AccountStore(new_path)
        await store.create_all()
        try:
            result = await store.import_legacy(self.db_path)
            self.assertEqual(result.accounts, 2)
            self.assertEqual(result.refresh_accounts, 1)

            accounts = await store.query_account(1)
            self.assertEqual(
                [(item.name, item.is_default) for item in accounts],
                [("A", 0), ("B", 1)],
            )
            self.assertEqual((await store.query_default_account(1)).name, "B")
            self.assertEqual(
                (await store.query_refresh("bili-a")).password,
                "pw-a",
            )

            # 重复导入不会翻倍
            await store.import_legacy(self.db_path)
            self.assertEqual(len(await store.query_account(1)), 2)
        finally:
            await store.close()

    async def test_import_legacy_is_noop_when_source_has_no_tables(self):
        Path(self.db_path).write_text("", encoding="utf-8")
        store = AccountStore(str(Path(self.tmpdir.name) / "new.db"))
        await store.create_all()
        try:
            result = await store.import_legacy(self.db_path)
            self.assertEqual(result.total, 0)
        finally:
            await store.close()

    async def test_import_legacy_rejects_same_file(self):
        store = AccountStore(self.db_path)
        await store.create_all()
        try:
            with self.assertRaises(ValueError):
                await store.import_legacy(self.db_path)
        finally:
            await store.close()


if __name__ == "__main__":
    unittest.main()
