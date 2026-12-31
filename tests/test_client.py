"""pcr_client 中不依赖网络的纯逻辑。"""

import json
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

from pcr_client import (
    ApiException,
    BCRClient,
    BaseClient,
    CuteResultCode,
    DetailHttpError,
    GamePlatform,
    MaintenanceError,
    NeedRefreshError,
    NeedReLoginError,
    Platform,
    SessionExpiredError,
    TWClient,
    check_client,
    configure,
    get_config,
    is_maintenance,
    is_session_expired,
    load_token_config,
    probe_client,
    read_version,
    write_version,
)
from pcr_client.apiclient import ServerManager
from pcr_client.request import SourceIniGetMaintenanceStatusRequest


class PlatformTests(unittest.TestCase):
    def test_storage_and_game_platform_are_different(self):
        self.assertEqual(
            [item.value for item in Platform],
            [0, 1, 2],
        )
        self.assertEqual(GamePlatform.b_id.value, "2")
        self.assertEqual(GamePlatform.qu_id.value, "4")


class ConfigTests(unittest.TestCase):
    def test_version_round_trip(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            configure(data_dir=tmpdir, version="1.2.3")
            self.assertEqual(get_config().version, "1.2.3")
            write_version("1.2.4")
            self.assertEqual(get_config().version, "1.2.4")
            self.assertEqual(read_version(), "1.2.4")
            self.assertEqual(
                Path(tmpdir, "version.txt").read_text(encoding="utf-8"), "1.2.4"
            )

    def test_configure_reads_version_file(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            Path(tmpdir, "version.txt").write_text("9.8.7", encoding="utf-8")
            configure(data_dir=tmpdir)
            self.assertEqual(get_config().version, "9.8.7")

    def test_load_token_config(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            path = Path(tmpdir, "token.json")
            path.write_text(
                json.dumps(
                    {
                        "lulu_token": "lulu",
                        "ellye_token": "ellye",
                        "lulu_public": False,
                        "captcha_wait": 30,
                    }
                ),
                encoding="utf-8",
            )
            captcha = load_token_config(path)
            self.assertEqual(captcha.lulu_token, "lulu")
            self.assertEqual(captcha.ellye_token, "ellye")
            self.assertFalse(captcha.lulu_public)
            self.assertEqual(captcha.wait_seconds, 30)

    def test_load_token_config_missing_file(self):
        captcha = load_token_config("/nonexistent/token.json")
        self.assertEqual(captcha.lulu_token, "")
        self.assertTrue(captcha.lulu_public)
        self.assertEqual(captcha.wait_seconds, 90)


class ServerManagerTests(unittest.TestCase):
    def test_selects_fastest_server(self):
        manager = ServerManager(["a", "b"])
        manager.record_response_time("a", 0.5)
        manager.record_response_time("b", 0.1)
        self.assertEqual(manager.select_best_server(), "b")

    def test_ignores_servers_with_infinite_response_time(self):
        manager = ServerManager(["a", "b"])
        manager.record_response_time("a", float("inf"))
        manager.record_response_time("b", 0.3)
        self.assertEqual(manager.select_best_server(), "b")

    def test_falls_back_to_random_when_no_samples(self):
        manager = ServerManager(["a", "b"])
        self.assertIn(manager.select_best_server(), {"a", "b"})

    def test_reset_statistics(self):
        manager = ServerManager(["a", "b"])
        manager.record_response_time("a", 0.1)
        manager.reset_statistics()
        self.assertTrue(all(not times for times in manager.response_times.values()))


class ClientHelperTests(unittest.IsolatedAsyncioTestCase):
    async def test_check_client_retries_three_times(self):
        class FlakyClient:
            def __init__(self):
                self.calls = 0

            async def load_index(self):
                self.calls += 1
                if self.calls < 3:
                    raise RuntimeError("network")
                return "index"

        client = FlakyClient()
        self.assertEqual(await check_client(client), "index")
        self.assertEqual(client.calls, 3)

    async def test_check_client_gives_up_after_three_failures(self):
        class BrokenClient:
            def __init__(self):
                self.calls = 0

            async def load_index(self):
                self.calls += 1
                raise RuntimeError("network")

        client = BrokenClient()
        self.assertIsNone(await check_client(client))
        self.assertEqual(client.calls, 3)

    async def test_check_client_does_not_retry_need_relogin(self):
        class ExpiredClient:
            def __init__(self):
                self.calls = 0

            async def load_index(self):
                self.calls += 1
                raise NeedReLoginError

        client = ExpiredClient()
        with self.assertRaises(NeedReLoginError):
            await check_client(client)
        self.assertEqual(client.calls, 1)

    async def test_probe_client_reports_session_error_without_retry(self):
        class ExpiredClient:
            def __init__(self):
                self.calls = 0

            async def load_index(self):
                self.calls += 1
                raise SessionExpiredError()

        client = ExpiredClient()
        index, error = await probe_client(client)
        self.assertIsNone(index)
        self.assertIsInstance(error, SessionExpiredError)
        self.assertEqual(client.calls, 1)

    async def test_check_client_treats_session_error_as_unusable(self):
        class ExpiredClient:
            def __init__(self):
                self.calls = 0

            async def load_index(self):
                self.calls += 1
                raise SessionExpiredError()

        client = ExpiredClient()
        self.assertIsNone(await check_client(client))
        self.assertEqual(client.calls, 1)

    async def test_probe_client_skips_request_for_invalidated_client(self):
        class InvalidatedClient:
            session_invalid = True

            def __init__(self):
                self.calls = 0

            async def load_index(self):
                self.calls += 1
                raise AssertionError("不应再请求游戏服")

        client = InvalidatedClient()
        index, error = await probe_client(client)
        self.assertIsNone(index)
        self.assertIsInstance(error, SessionExpiredError)
        self.assertEqual(client.calls, 0)

    async def test_probe_client_returns_last_network_error(self):
        class BrokenClient:
            def __init__(self):
                self.calls = 0

            async def load_index(self):
                self.calls += 1
                raise RuntimeError("network")

        client = BrokenClient()
        index, error = await probe_client(client)
        self.assertIsNone(index)
        self.assertIsInstance(error, RuntimeError)
        self.assertEqual(client.calls, 3)

    async def test_probe_client_attempts_is_configurable(self):
        class BrokenClient:
            def __init__(self):
                self.calls = 0

            async def load_index(self):
                self.calls += 1
                raise RuntimeError("network")

        client = BrokenClient()
        await probe_client(client, attempts=1)
        self.assertEqual(client.calls, 1)


class SessionExpiredClassificationTests(unittest.TestCase):
    def test_known_result_codes(self):
        for code in (201, 4, 6002):
            self.assertTrue(is_session_expired(code), code)

    def test_expired_status(self):
        self.assertTrue(is_session_expired(1, 3))

    def test_title_screen_message(self):
        self.assertTrue(is_session_expired(1, None, "服务器要求你回到标题界面"))

    def test_regular_error_is_not_session_expiry(self):
        self.assertFalse(is_session_expired(102, 1, "服务器错误"))
        self.assertFalse(is_session_expired(None, None, ""))


class MaintenanceClassificationTests(unittest.TestCase):
    def test_maintenance_result_codes(self):
        for code in (101, 2700, 2800, 2999):
            self.assertTrue(is_maintenance(code), code)

    def test_accepts_result_code_enum(self):
        self.assertTrue(
            is_maintenance(CuteResultCode.RESULT_CODE_MAINTENANCE_COMMON)
        )
        self.assertTrue(is_maintenance(CuteResultCode.RESULT_CODE_MAINTENANCE_FROM))
        self.assertTrue(is_maintenance(CuteResultCode.RESULT_CODE_MAINTENANCE_TO))

    def test_maintenance_text_in_title_or_message(self):
        self.assertTrue(is_maintenance(1, title="维护"))
        self.assertTrue(
            is_maintenance(1, message="现在正在维护。\n请耐心等待维护完成。")
        )

    def test_non_maintenance_errors_are_not_classified_as_maintenance(self):
        self.assertFalse(is_maintenance(201))
        self.assertFalse(is_maintenance(4))
        self.assertFalse(is_maintenance(6002))
        self.assertFalse(is_maintenance(102, message="服务器错误"))
        self.assertFalse(is_maintenance(1, message="服务器要求你回到标题界面"))
        self.assertFalse(is_maintenance(2699))
        self.assertFalse(is_maintenance(3000))
        self.assertFalse(is_maintenance(None))
        self.assertFalse(is_maintenance(""))


class MaintenanceErrorTests(unittest.TestCase):
    def test_text_with_open_time(self):
        error = MaintenanceError("2026-12-30 18:00:00")
        self.assertEqual(str(error), "游戏维护中，预计 2026-12-30 18:00:00 开服")
        self.assertEqual(error.open_time, "2026-12-30 18:00:00")

    def test_text_without_open_time(self):
        error = MaintenanceError()
        self.assertEqual(str(error), "游戏正在维护中，请耐心等待维护完成。")
        self.assertIsNone(error.open_time)
        self.assertEqual(error.detail, "")

    def test_detail_is_kept_without_changing_text(self):
        error = MaintenanceError(detail="现在正在维护。\n请耐心等待维护完成。")
        self.assertEqual(str(error), "游戏正在维护中，请耐心等待维护完成。")
        self.assertEqual(error.detail, "现在正在维护。\n请耐心等待维护完成。")

    def test_open_time_and_detail_are_attributes(self):
        error = MaintenanceError("2026-12-30 18:00:00", detail="维护通知")
        self.assertEqual(error.open_time, "2026-12-30 18:00:00")
        self.assertEqual(error.detail, "维护通知")


class FakeResponse:
    def __init__(self, payload: dict):
        self.content = json.dumps(payload).encode("utf-8")
        self.elapsed = SimpleNamespace(total_seconds=lambda: 0.01)

    def raise_for_status(self):
        pass


class FakeHttp:
    def __init__(self, payload: dict):
        self.payload = payload

    async def post(self, url, data=None, headers=None):
        return FakeResponse(self.payload)


class ServerErrorMappingTests(unittest.IsolatedAsyncioTestCase):
    """协议层把 result_code 201 标记成会话失效，供会话层拒绝自动重登。"""

    def make_client(self, payload: dict) -> BCRClient:
        with patch("pcr_client.apiclient.get_http_client", return_value=object()):
            client = BCRClient("uid", "access-key", Platform.b_id.value)
        client.client = FakeHttp(payload)
        return client

    async def test_session_error_marks_client_and_raises_typed_error(self):
        client = self.make_client(
            {
                "data_headers": {"result_code": 201},
                "data": {"server_error": {"message": "session error", "status": 201}},
            }
        )
        with self.assertRaises(SessionExpiredError):
            await client.callapi(SourceIniGetMaintenanceStatusRequest())
        self.assertTrue(client.session_invalid)

    async def test_cache_expired_code_marks_client(self):
        client = self.make_client(
            {
                "data_headers": {"result_code": 4},
                "data": {"server_error": {"message": "会话已过期", "status": 1}},
            }
        )
        with self.assertRaises(SessionExpiredError):
            await client.callapi(SourceIniGetMaintenanceStatusRequest())
        self.assertTrue(client.session_invalid)

    async def test_other_api_error_keeps_client_valid(self):
        client = self.make_client(
            {
                "data_headers": {"result_code": 999},
                "data": {"server_error": {"message": "boom", "status": 999}},
            }
        )
        with self.assertRaises(ApiException) as ctx:
            await client.callapi(SourceIniGetMaintenanceStatusRequest())
        self.assertNotIsInstance(ctx.exception, SessionExpiredError)
        self.assertFalse(client.session_invalid)

    async def test_empty_success_data_returns_empty_response(self):
        # friend/accept、friend/reject、friend/cancel、friend/remove 成功时
        # data 为空（[] 或 {}）；result_code=1 时这是正常响应，不能报网络异常。
        for data in ([], {}):
            with self.subTest(data=data):
                client = self.make_client(
                    {"data_headers": {"result_code": 1}, "data": data}
                )
                result = await client.callapi(
                    SourceIniGetMaintenanceStatusRequest()
                )
                self.assertEqual(result, {})

    async def test_empty_non_success_data_is_still_an_error(self):
        client = self.make_client(
            {"data_headers": {"result_code": 999}, "data": []}
        )
        with self.assertRaises(DetailHttpError):
            await client.callapi(SourceIniGetMaintenanceStatusRequest())

    async def test_maintenance_101_with_session_status_raises_maintenance_error(self):
        client = self.make_client(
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
        with patch("pcr_client.apiclient.logger") as log:
            with self.assertRaises(MaintenanceError) as ctx:
                await client.callapi(SourceIniGetMaintenanceStatusRequest())
        self.assertNotIsInstance(ctx.exception, SessionExpiredError)
        self.assertEqual(str(ctx.exception), "游戏正在维护中，请耐心等待维护完成。")
        self.assertFalse(client.session_invalid)
        log.warning.assert_called_once()
        log.error.assert_not_called()

    async def test_maintenance_range_codes_raise_maintenance_error(self):
        for code in (2700, 2850, 2999):
            with self.subTest(code=code):
                client = self.make_client(
                    {
                        "data_headers": {"result_code": code},
                        "data": {
                            "server_error": {"status": 3, "message": "maintenance"}
                        },
                    }
                )
                with self.assertRaises(MaintenanceError):
                    await client.callapi(SourceIniGetMaintenanceStatusRequest())
                self.assertFalse(client.session_invalid)

    async def test_maintenance_text_beats_session_expired_status(self):
        # status 3 通常是会话失效，但带「维护」文案时必须优先判维护。
        client = self.make_client(
            {
                "data_headers": {"result_code": 1},
                "data": {
                    "server_error": {
                        "status": 3,
                        "title": "维护",
                        "message": "现在正在维护。\n请耐心等待维护完成。",
                    }
                },
            }
        )
        with self.assertRaises(MaintenanceError) as ctx:
            await client.callapi(SourceIniGetMaintenanceStatusRequest())
        self.assertNotIsInstance(ctx.exception, SessionExpiredError)
        self.assertFalse(client.session_invalid)

    async def test_check_dangerous_keeps_maintenance_error(self):
        client = self.make_client({})
        error = ApiException(
            "现在正在维护。\n请耐心等待维护完成。",
            {"result_code": 101},
            CuteResultCode.RESULT_CODE_MAINTENANCE_COMMON.value,
            status=3,
        )
        with patch.object(client, "callapi", AsyncMock(side_effect=error)):
            with self.assertRaises(MaintenanceError) as ctx:
                await client.check_dangerous()
        self.assertNotIsInstance(ctx.exception, NeedRefreshError)
        self.assertEqual(str(ctx.exception), "游戏正在维护中，请耐心等待维护完成。")

    async def test_check_dangerous_uses_maintenance_result_code_as_well(self):
        client = self.make_client({})
        error = ApiException("boom", {"result_code": 2701}, 2701, status=1)
        with patch.object(client, "callapi", AsyncMock(side_effect=error)):
            with self.assertRaises(MaintenanceError):
                await client.check_dangerous()

    async def test_check_maintenance_parses_open_time(self):
        client = self.make_client({})
        manifest = {
            "maintenance_message": "维护中，预计2026-12-30 18:00:00开服",
            "manifest_ver": "1",
            "res_key": "res",
        }
        with patch.object(client, "callapi", AsyncMock(return_value=manifest)):
            with self.assertRaises(MaintenanceError) as ctx:
                await client.check_maintenance()
        self.assertEqual(
            str(ctx.exception), "游戏维护中，预计 2026-12-30 18:00:00 开服"
        )
        self.assertEqual(ctx.exception.open_time, "2026-12-30 18:00:00")

    async def test_check_maintenance_without_open_time_does_not_crash(self):
        client = self.make_client({})
        manifest = {
            "maintenance_message": "现在正在维护，请稍后再试。",
            "manifest_ver": "1",
            "res_key": "res",
        }
        with patch.object(client, "callapi", AsyncMock(return_value=manifest)):
            with self.assertRaises(MaintenanceError) as ctx:
                await client.check_maintenance()
        self.assertEqual(str(ctx.exception), "游戏正在维护中，请耐心等待维护完成。")
        self.assertIsNone(ctx.exception.open_time)


class TWServerErrorMappingTests(unittest.IsolatedAsyncioTestCase):
    """台服 callapi 同样先判维护，再判会话失效。"""

    async def call_tw(self, payload: dict):
        with patch("pcr_client.apiclient.get_tw_http_client", return_value=FakeHttp({})):
            client = TWClient("short-udid", "0" * 32, 123456789)
        with (
            patch(
                "pcr_client.apiclient.get_tw_http_client",
                return_value=FakeHttp({}),
            ),
            patch.object(client, "unpack", return_value=(payload, b"")),
        ):
            try:
                await client.callapi(SourceIniGetMaintenanceStatusRequest())
            except Exception as exc:  # noqa: BLE001 - 测试要把异常和客户端状态带出来
                return client, exc
        return client, None

    async def test_tw_maintenance_response_raises_maintenance_error(self):
        client, error = await self.call_tw(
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
        self.assertIsInstance(error, MaintenanceError)
        self.assertNotIsInstance(error, SessionExpiredError)
        self.assertFalse(client.session_invalid)

    async def test_tw_maintenance_logs_warning_not_error(self):
        with patch("pcr_client.apiclient.logger") as log:
            await self.call_tw(
                {
                    "data_headers": {"result_code": 2700},
                    "data": {"server_error": {"status": 1, "message": "维护"}},
                }
            )
        log.warning.assert_called_once()
        log.error.assert_not_called()

    async def test_tw_real_session_expiry_still_marks_invalid(self):
        client, error = await self.call_tw(
            {
                "data_headers": {"result_code": 201},
                "data": {"server_error": {"status": 201, "message": "session error"}},
            }
        )
        self.assertIsInstance(error, SessionExpiredError)
        self.assertTrue(client.session_invalid)


class NullKeyTests(unittest.TestCase):
    def test_dict_with_only_none_and_integer_keys_becomes_sorted_list(self):
        value = {None: "x", 2: "b", 1: "a"}
        self.assertEqual(BaseClient.no_null_key(value), ["a", "b"])

    def test_regular_dict_strips_none_keys(self):
        value = {"a": 1, None: 2}
        self.assertEqual(BaseClient.no_null_key(value), {"a": 1})


if __name__ == "__main__":
    unittest.main()
