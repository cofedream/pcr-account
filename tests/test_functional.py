"""真实功能测试：本地 SQLite 账号生命周期，以及有凭据时的真实登录探活。

默认跳过；运行方式::

    PCR_ACCOUNT_FUNCTIONAL=1 pytest -m functional -q

真实登录探活还需要凭据环境变量（不提供则自动跳过该用例）::

    PCR_FUNCTIONAL_UID=... PCR_FUNCTIONAL_ACCESS_KEY=...
"""

import os
import tempfile
import unittest
from pathlib import Path

import pytest

from pcr_account import AccountService, AccountSettings
from pcr_client import BCRClient, Platform, close_http_clients, configure, probe_client

pytestmark = [
    pytest.mark.functional,
    pytest.mark.skipif(
        os.environ.get("PCR_ACCOUNT_FUNCTIONAL") != "1",
        reason="功能测试：设置 PCR_ACCOUNT_FUNCTIONAL=1 后运行",
    ),
]


class FunctionalTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.data_dir = Path(self._tmp.name) / "data"

    async def test_account_lifecycle_survives_restart(self):
        settings = AccountSettings.load(self.data_dir)
        service = AccountService(settings)
        await service.init()
        first = await service.store.add_account(
            100, {"platform": 0, "viewer_id": 111, "account": "u1", "name": "A"}
        )
        self.assertEqual(first.is_default, 1)

        await service.close()

        # 重新打开同一个数据目录，确认账号与默认标记真实持久化
        restored = AccountService(AccountSettings.load(self.data_dir))
        await restored.init()
        try:
            accounts = await restored.list_accounts(100)
            self.assertEqual([(item.name, item.is_default) for item in accounts], [("A", 1)])
            self.assertIn("A", await restored.list_text(100))
        finally:
            await restored.close()

    async def test_real_login_probe(self):
        uid = os.environ.get("PCR_FUNCTIONAL_UID")
        access_key = os.environ.get("PCR_FUNCTIONAL_ACCESS_KEY")
        if not (uid and access_key):
            self.skipTest("未设置 PCR_FUNCTIONAL_UID / PCR_FUNCTIONAL_ACCESS_KEY")

        configure(data_dir=self.data_dir)
        platform = int(os.environ.get("PCR_FUNCTIONAL_PLATFORM", Platform.b_id.value))
        channel = int(os.environ.get("PCR_FUNCTIONAL_CHANNEL", "1"))
        client = BCRClient(uid, access_key, platform, channel=channel)
        try:
            index, error = await probe_client(client, attempts=1)
            self.assertIsNone(error)
            self.assertIsNotNone(index)
        finally:
            await close_http_clients()


if __name__ == "__main__":
    unittest.main()
