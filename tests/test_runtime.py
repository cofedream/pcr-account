"""进程级 AccountService 单例：多插件共享账号库与登录缓存。"""

import tempfile
import unittest
from pathlib import Path

from pcr_account import Account, AccountSettings
from pcr_account.runtime import (
    close_service,
    configure_service,
    get_ready_service,
    get_service,
    has_service,
)


class RuntimeTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        await close_service()
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)

    async def asyncTearDown(self):
        await close_service()

    def settings(self, name: str = "data") -> AccountSettings:
        return AccountSettings(Path(self._tmp.name) / name)

    async def test_configure_returns_the_same_instance(self):
        settings = self.settings()
        first = configure_service(settings)
        second = configure_service(settings)
        self.assertIs(first, second)
        self.assertIs(get_service(), first)

    async def test_get_ready_service_creates_tables(self):
        configure_service(self.settings())
        service = await get_ready_service()
        self.assertIs(service, get_service())
        # 表已建好时查询不会抛 no such table。
        self.assertEqual(await service.list_accounts(123), [])

    async def test_singleton_shares_the_login_cache(self):
        service = configure_service(self.settings())
        client = object()
        account = Account(user_id=123, platform=0, viewer_id=1001)
        service.session.remember(account, client)

        # 另一个插件拿到的是同一个对象，也就看到同一份已登录客户端。
        self.assertIs(get_service().session.cache[(1001, 0)].client, client)

    async def test_singleton_shares_the_shared_login_session(self):
        service = configure_service(self.settings())
        key = service.shared_sessions.key(1001, 0)
        async with service.shared_sessions.login(key) as lease:
            lease.publish({"SID": "sid", "REQUEST-ID": "req"}, viewer_id=1001)

        # 另一个插件拿到同一个单例，看到同一份共享登录会话，不需要再登录。
        other = await get_ready_service()
        self.assertIs(other.shared_sessions, service.shared_sessions)
        snapshot = other.shared_sessions.snapshot(1001, 0)
        self.assertEqual(snapshot.headers["SID"], "sid")
        self.assertTrue(other.shared_sessions.is_valid(1001, 0))
        account = Account(user_id=123, platform=0, viewer_id=1001)
        self.assertEqual(other.shared_session(account).headers["REQUEST-ID"], "req")

    async def test_singleton_shares_the_account_store(self):
        service = configure_service(self.settings())
        await service.init()
        await service.store.add_account(
            123,
            {
                "platform": 0,
                "viewer_id": 1001,
                "account": "10001",
                "password": "key",
                "name": "测试",
                "is_default": 1,
            },
        )

        other = await get_ready_service()
        accounts = await other.list_accounts(123)
        self.assertEqual([(item.viewer_id, item.name) for item in accounts],
                         [(1001, "测试")])

    async def test_different_data_dir_is_rejected(self):
        configure_service(self.settings("a"))
        with self.assertRaises(RuntimeError):
            configure_service(self.settings("b"))

    async def test_notifier_is_updated_on_the_existing_instance(self):
        async def first_notifier(qq_id, message):
            pass

        async def second_notifier(qq_id, message):
            pass

        service = configure_service(self.settings(), notifier=first_notifier)
        self.assertIs(service.notifier, first_notifier)
        self.assertIs(service.session.notifier, first_notifier)

        same = configure_service(self.settings(), notifier=second_notifier)
        self.assertIs(same, service)
        self.assertIs(service.notifier, second_notifier)
        self.assertIs(service.session.notifier, second_notifier)

    async def test_close_resets_the_singleton(self):
        configure_service(self.settings("a"))
        self.assertTrue(has_service())

        await close_service()
        self.assertFalse(has_service())

        # 关掉之后可以用另一个目录重新初始化，方便测试与进程重启。
        configure_service(self.settings("b"))
        self.assertTrue(has_service())


if __name__ == "__main__":
    unittest.main()
