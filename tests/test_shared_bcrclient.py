"""BCRClient 接入共享登录会话：采用、回写、失效与重入。"""

import asyncio
import json
import time
import unittest
from hashlib import md5
from types import SimpleNamespace
from unittest.mock import patch

import httpx

from pcr_account import SharedSessions
from pcr_client import (
    ApiException,
    BCRClient,
    DetailHttpError,
    MaintenanceError,
    Platform,
    SessionExpiredError,
)
from pcr_client.request import (
    ClanBattleTopRequest,
    SourceIniGetMaintenanceStatusRequest,
)


def future() -> int:
    return int(time.time()) + 3600


def hashed_sid(raw_sid: str) -> str:
    return md5((raw_sid + "c!SID!n").encode("utf8")).hexdigest()


class FakeResponse:
    def __init__(self, payload: dict):
        self.content = json.dumps(payload).encode("utf-8")
        self.elapsed = SimpleNamespace(total_seconds=lambda: 0.01)

    def raise_for_status(self):
        pass


class RecordingHttp:
    def __init__(self, payload=None, error=None):
        self.payload = payload
        self.error = error
        self.headers = None

    async def post(self, url, data=None, headers=None):
        self.headers = dict(headers)
        if self.error is not None:
            raise self.error
        return FakeResponse(self.payload)


def make_client(http) -> BCRClient:
    with patch("pcr_client.apiclient.get_http_client", return_value=object()):
        client = BCRClient("uid", "access-key", Platform.b_id.value)
    client.client = http
    return client


class SharedBCRClientTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.shared = SharedSessions()
        self.key = self.shared.key(111, 0)
        self.reset_at = future()
        async with self.shared.login(self.key) as lease:
            lease.publish(
                {
                    "SID": "old-sid",
                    "REQUEST-ID": "old-req",
                    "DEVICE-ID": "shared-device",
                    "APP-VER": "9.9.9",
                    "MANIFEST-VER": "shared-manifest",
                    "RES-KEY": "shared-res",
                },
                viewer_id=111,
                expires_at=self.reset_at,
            )

    async def test_bound_client_adopts_and_publishes_session_headers(self):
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
        client = make_client(http)
        client.bind_shared_session(self.shared.attach(self.key))

        data = await client.callapi(SourceIniGetMaintenanceStatusRequest())

        self.assertEqual(data, {"ok": 1})
        self.assertEqual(client.viewer_id, 111)
        # 发送前采用了共享会话头
        self.assertEqual(http.headers["SID"], "old-sid")
        self.assertEqual(http.headers["REQUEST-ID"], "old-req")
        self.assertEqual(http.headers["DEVICE-ID"], "shared-device")
        self.assertEqual(http.headers["MANIFEST-VER"], "shared-manifest")
        self.assertEqual(http.headers["RES-KEY"], "shared-res")
        self.assertEqual(http.headers["APP-VER"], "9.9.9")
        # 响应后把新会话头回写到共享会话
        snapshot = self.shared.snapshot(111, 0)
        self.assertEqual(snapshot.headers["SID"], hashed_sid("new-sid"))
        self.assertEqual(snapshot.headers["REQUEST-ID"], "new-req")
        self.assertEqual(snapshot.headers["DEVICE-ID"], "shared-device")
        self.assertEqual(snapshot.headers["MANIFEST-VER"], "shared-manifest")
        self.assertEqual(snapshot.headers["RES-KEY"], "shared-res")
        self.assertEqual(snapshot.expires_at, self.reset_at)
        self.assertFalse(snapshot.invalidated)

    async def test_session_error_marks_shared_session_invalidated(self):
        http = RecordingHttp(
            {
                "data_headers": {"result_code": 201},
                "data": {"server_error": {"message": "session error", "status": 201}},
            }
        )
        client = make_client(http)
        client.bind_shared_session(self.shared.attach(self.key))

        with self.assertRaises(SessionExpiredError):
            await client.callapi(SourceIniGetMaintenanceStatusRequest())

        self.assertTrue(client.session_invalid)
        self.assertTrue(self.shared.snapshot(111, 0).invalidated)

    async def test_clan_battle_top_coin_error_does_not_invalidate_shared_session(self):
        # /clan_battle/top 在行会币数过旧时会返回 status 3 /「回到标题界面」，
        # 这是业务错误；不能让共享会话以「被顶号」为由永久失效。
        class PlainClanBattleTopRequest(ClanBattleTopRequest):
            @property
            def crypted(self) -> bool:
                return False

        http = RecordingHttp(
            {
                "data_headers": {
                    "result_code": 1,
                    "sid": "sid-after-coin-error",
                    "request_id": "req-after-coin-error",
                },
                "data": {
                    "server_error": {
                        "status": 3,
                        "message": "发生了错误。\\n回到标题界面。",
                    }
                },
            }
        )
        client = make_client(http)
        client.bind_shared_session(self.shared.attach(self.key))

        with self.assertRaises(ApiException) as ctx:
            await client.callapi(
                PlainClanBattleTopRequest(clan_id=1, current_clan_battle_coin=123)
            )

        self.assertNotIsInstance(ctx.exception, SessionExpiredError)
        self.assertFalse(client.session_invalid)
        snapshot = self.shared.snapshot(111, 0)
        self.assertFalse(snapshot.invalidated)
        self.assertEqual(snapshot.headers["REQUEST-ID"], "req-after-coin-error")

    async def test_clan_battle_top_coin_error_logs_warning_not_error(self):
        class PlainClanBattleTopRequest(ClanBattleTopRequest):
            @property
            def crypted(self) -> bool:
                return False

        http = RecordingHttp(
            {
                "data_headers": {"result_code": 1},
                "data": {
                    "server_error": {
                        "status": 3,
                        "message": "发生了错误。\\n回到标题界面。",
                    }
                },
            }
        )
        client = make_client(http)
        client.bind_shared_session(self.shared.attach(self.key))

        with patch("pcr_client.apiclient.logger") as log:
            with self.assertRaises(ApiException):
                await client.callapi(
                    PlainClanBattleTopRequest(
                        clan_id=1, current_clan_battle_coin=123
                    )
                )

        log.warning.assert_called_once()
        self.assertIn("business error", log.warning.call_args.args[0])
        log.error.assert_not_called()

    async def test_session_error_still_logs_error(self):
        http = RecordingHttp(
            {
                "data_headers": {"result_code": 201},
                "data": {"server_error": {"message": "session error", "status": 201}},
            }
        )
        client = make_client(http)
        client.bind_shared_session(self.shared.attach(self.key))

        with patch("pcr_client.apiclient.logger") as log:
            with self.assertRaises(SessionExpiredError):
                await client.callapi(SourceIniGetMaintenanceStatusRequest())

        log.error.assert_called_once()
        log.warning.assert_not_called()

    async def test_maintenance_response_keeps_shared_session_valid(self):
        http = RecordingHttp(
            {
                "data_headers": {"result_code": 101},
                "data": {
                    "server_error": {
                        "status": 3,
                        "title": "维护",
                        "message": "现在正在维护。\n请耐心等待维护完成。",
                    }
                },
            }
        )
        client = make_client(http)
        client.bind_shared_session(self.shared.attach(self.key))

        with patch("pcr_client.apiclient.logger") as log:
            with self.assertRaises(MaintenanceError):
                await client.callapi(SourceIniGetMaintenanceStatusRequest())

        self.assertFalse(client.session_invalid)
        snapshot = self.shared.snapshot(111, 0)
        self.assertFalse(snapshot.invalidated)
        self.assertTrue(snapshot.is_valid())
        self.assertEqual(snapshot.headers["SID"], "old-sid")
        log.warning.assert_called_once()
        log.error.assert_not_called()

    async def test_all_takeover_signals_mark_shared_session_invalidated(self):
        cases = [
            ("code-4", {"result_code": 4}, "会话已过期"),
            ("code-6002", {"result_code": 6002}, "会话已过期"),
            (
                "title-screen",
                {"result_code": 1},
                "服务器要求你回到标题界面",
            ),
        ]
        for label, data_headers, message in cases:
            with self.subTest(label=label):
                shared = SharedSessions()
                key = shared.key(111, 0)
                async with shared.login(key) as lease:
                    lease.publish(
                        {"SID": "old-sid"},
                        viewer_id=111,
                        expires_at=future(),
                    )
                http = RecordingHttp(
                    {
                        "data_headers": data_headers,
                        "data": {
                            "server_error": {"message": message, "status": 1}
                        },
                    }
                )
                client = make_client(http)
                client.bind_shared_session(shared.attach(key))

                with self.assertRaises(SessionExpiredError):
                    await client.callapi(SourceIniGetMaintenanceStatusRequest())

                self.assertTrue(shared.snapshot(111, 0).invalidated)

    async def test_other_api_error_still_publishes_headers_without_invalidating(self):
        http = RecordingHttp(
            {
                "data_headers": {
                    "result_code": 999,
                    "sid": "new-sid",
                    "request_id": "new-req",
                },
                "data": {"server_error": {"message": "boom", "status": 999}},
            }
        )
        client = make_client(http)
        client.bind_shared_session(self.shared.attach(self.key))

        with self.assertRaises(ApiException) as ctx:
            await client.callapi(SourceIniGetMaintenanceStatusRequest())

        self.assertNotIsInstance(ctx.exception, SessionExpiredError)
        snapshot = self.shared.snapshot(111, 0)
        self.assertEqual(snapshot.headers["SID"], hashed_sid("new-sid"))
        self.assertEqual(snapshot.headers["REQUEST-ID"], "new-req")
        self.assertFalse(snapshot.invalidated)

    async def test_network_error_does_not_invalidate_or_publish(self):
        http = RecordingHttp(error=httpx.ConnectError("boom"))
        client = make_client(http)
        client.bind_shared_session(self.shared.attach(self.key))

        with self.assertRaises(DetailHttpError):
            await client.callapi(SourceIniGetMaintenanceStatusRequest())

        snapshot = self.shared.snapshot(111, 0)
        self.assertFalse(snapshot.invalidated)
        self.assertEqual(snapshot.headers["SID"], "old-sid")
        self.assertEqual(snapshot.viewer_id, 111)

    async def test_request_nested_in_login_does_not_deadlock_or_publish_partial(self):
        http = RecordingHttp(
            {
                "data_headers": {
                    "result_code": 1,
                    "sid": "during-login",
                    "request_id": "during-req",
                },
                "data": {"ok": 1},
            }
        )
        client = make_client(http)
        login_key = self.shared.pending_key(0, "uid")
        client.bind_shared_session(self.shared.attach(login_key))

        async def login_flow():
            async with self.shared.login(login_key) as lease:
                await client.callapi(SourceIniGetMaintenanceStatusRequest())
                # 登录还没发布，嵌套请求不能把中间状态写进共享会话
                self.assertIsNone(self.shared.snapshot_key(login_key))
                lease.publish(
                    client.headers,
                    viewer_id=111,
                    expires_at=self.reset_at,
                    replace=True,
                )

        # wait_for 会新建任务；整段登录流程在同一个任务里，嵌套请求才能重入锁
        await asyncio.wait_for(login_flow(), timeout=1)

        snapshot = self.shared.snapshot(111, 0)
        self.assertIsNotNone(snapshot)
        self.assertEqual(snapshot.headers["SID"], hashed_sid("during-login"))
        self.assertTrue(snapshot.is_valid())


if __name__ == "__main__":
    unittest.main()
