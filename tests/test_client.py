"""pcr_client 中不依赖网络的纯逻辑。"""

import json
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from pcr_client import (
    ApiException,
    BCRClient,
    BaseClient,
    GamePlatform,
    NeedReLoginError,
    Platform,
    SessionExpiredError,
    check_client,
    configure,
    get_config,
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


class NullKeyTests(unittest.TestCase):
    def test_dict_with_only_none_and_integer_keys_becomes_sorted_list(self):
        value = {None: "x", 2: "b", 1: "a"}
        self.assertEqual(BaseClient.no_null_key(value), ["a", "b"])

    def test_regular_dict_strips_none_keys(self):
        value = {"a": 1, None: 2}
        self.assertEqual(BaseClient.no_null_key(value), {"a": 1})


if __name__ == "__main__":
    unittest.main()
