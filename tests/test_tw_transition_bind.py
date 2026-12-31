"""AccountService：台服「玩家 ID + 引继密码」绑定。

只 mock 协议层入口 ``login_tw_with_transition_code``，不联网、不使用真实凭据；
下面的 UDID / 玩家 ID / 引继密码全部是合成值。重点覆盖：

- 成功入库：account=short_udid、password=新 udid、viewer_id=目标、platform=2；
- 直接复用协议层返回的 client/index：不再次 query(force=True) / check_client；
- 引继密码不落库、不进日志、不进异常；
- 失败不写库、不换缓存；引继提交后失败带「同一引继码重试」提示；
- 同一 viewer 重复绑定原地更新；默认账号语义与现有绑定一致。
"""

import sqlite3
import tempfile
import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

from pcr_account import (
    AccountService,
    AccountSettings,
    AccountStore,
    BindError,
)
from pcr_account import service as service_module
from pcr_account import session as session_module
from pcr_client import Platform

VIEWER = "2222333344"
VIEWER_INT = int(VIEWER)
OTHER_VIEWER = "3333333333"
TRANSFER_PASSWORD = "synthetic-transfer-password-0001"
UDID = "0123456789abcdef0123456789abcdef"
UDID_ALT = "fedcba9876543210fedcba9876543210"
SHORT_UDID = "87654321"
SHORT_UDID_ALT = "87654322"


class FakeTWClient:
    """协议层已经登录好的台服客户端；如果被再次登录会立刻暴露。"""

    def __init__(self, viewer_id=VIEWER_INT):
        self.viewer_id = viewer_id
        self.session_invalid = False
        self.login_calls = 0
        self.load_index_calls = 0

    async def login(self):
        self.login_calls += 1
        raise AssertionError("不应再次登录客户端")

    async def load_index(self):
        self.load_index_calls += 1
        raise AssertionError("不应再次拉取 load_index")


def make_index(viewer_id=VIEWER_INT, user_name="台服玩家"):
    return SimpleNamespace(
        user_info=SimpleNamespace(
            viewer_id=viewer_id, user_name=user_name, team_level=379
        ),
        daily_reset_time=None,
    )


def make_result(
    *,
    viewer_id=VIEWER,
    udid=UDID,
    short_udid=SHORT_UDID,
    user_name="台服玩家",
    client=None,
    index=None,
):
    client = client if client is not None else FakeTWClient()
    if index is None:
        index = make_index(int(viewer_id), user_name)
    return SimpleNamespace(
        credentials=SimpleNamespace(
            udid=udid, short_udid=short_udid, viewer_id=viewer_id
        ),
        client=client,
        index=index,
    )


class RecordingLogger:
    def __init__(self):
        self.records = []

    def _record(self, level, message, *args, **kwargs):
        self.records.append(f"{level}:{message}")

    def debug(self, message, *args, **kwargs):
        self._record("DEBUG", message)

    def info(self, message, *args, **kwargs):
        self._record("INFO", message)

    def warning(self, message, *args, **kwargs):
        self._record("WARNING", message)

    def error(self, message, *args, **kwargs):
        self._record("ERROR", message)

    def exception(self, message, *args, **kwargs):
        self._record("EXCEPTION", message)

    def text(self):
        return "\n".join(self.records)


def database_text(path) -> str:
    """把数据库里所有表的所有行拼成文本，用来断言密码没有出现在任何表里。"""
    connection = sqlite3.connect(str(path))
    try:
        tables = [
            row[0]
            for row in connection.execute(
                "SELECT name FROM sqlite_master WHERE type = 'table'"
            )
        ]
        rows = []
        for table in tables:
            rows.extend(
                str(row) for row in connection.execute(f'SELECT * FROM "{table}"')
            )
        return "\n".join(rows)
    finally:
        connection.close()


class TransitionBindTestCase(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.tmpdir = tempfile.TemporaryDirectory()
        self.settings = AccountSettings.load(self.tmpdir.name)
        self.store = AccountStore(self.settings.db_path)
        await self.store.create_all()
        self.service = AccountService(self.settings, store=self.store)
        self.session = self.service.session
        self.logger = RecordingLogger()

        # 台服绑定成功后必须复用协议层的 client：任何再次建客户端/登录/探活
        # 都会触发下面的哨兵而让测试失败。
        self.guards = [
            patch.object(service_module, "logger", self.logger),
            patch.object(
                service_module,
                "check_client",
                AsyncMock(side_effect=AssertionError("不应再次 check_client")),
            ),
            patch.object(
                session_module,
                "tw_pcrclient",
                side_effect=AssertionError("不应重新创建台服客户端"),
            ),
        ]
        for guard in self.guards:
            guard.start()
            self.addCleanup(guard.stop)

    async def asyncTearDown(self):
        await self.store.close()
        self.tmpdir.cleanup()

    def mock_protocol(self, result=None, side_effect=None):
        protocol = AsyncMock(return_value=result, side_effect=side_effect)
        patcher = patch.object(
            service_module, "login_tw_with_transition_code", protocol
        )
        patcher.start()
        self.addCleanup(patcher.stop)
        return protocol


class SuccessTests(TransitionBindTestCase):
    async def test_success_saves_three_elements_and_reuses_protocol_session(self):
        client = FakeTWClient()
        index = make_index()
        protocol = self.mock_protocol(make_result(client=client, index=index))

        with patch.object(
            self.session, "remember", wraps=self.session.remember
        ) as remember:
            outcome = await self.service.bind_by_tw_transition(
                100, f"  {VIEWER}  ", TRANSFER_PASSWORD
            )

        protocol.assert_awaited_once_with(VIEWER, TRANSFER_PASSWORD)
        account = outcome.account
        self.assertEqual(account.platform, Platform.tw_id.value)
        self.assertEqual(account.viewer_id, VIEWER_INT)
        self.assertEqual(account.account, SHORT_UDID)
        self.assertEqual(account.password, UDID)
        self.assertEqual(account.name, "台服玩家")
        self.assertEqual(account.is_default, 1)
        self.assertIsNotNone(account.id)
        self.assertEqual(outcome.default.id, account.id)

        # 直接复用协议层返回的 client/index，不再 query(force=True)/check_client。
        remember.assert_called_once()
        saved_arg, client_arg, index_arg = remember.call_args.args
        self.assertEqual(saved_arg.id, account.id)
        self.assertIs(client_arg, client)
        self.assertIs(index_arg, index)

        # 新会话按 (viewer_id, platform) 缓存，随后的 query 不会再次登录。
        cached = self.session.cache[(VIEWER_INT, Platform.tw_id.value)]
        self.assertIs(cached.client, client)
        self.assertEqual(client.login_calls, 0)
        self.assertEqual(client.load_index_calls, 0)
        self.assertIs(await self.service.query(account), client)
        self.assertEqual(client.login_calls, 0)
        self.assertEqual(client.load_index_calls, 0)

        accounts = await self.service.list_accounts(100)
        self.assertEqual(len(accounts), 1)
        self.assertEqual(accounts[0].id, account.id)
        self.assertEqual(accounts[0].password, UDID)
        self.assertEqual(accounts[0].account, SHORT_UDID)

    async def test_integer_viewer_id_is_accepted(self):
        protocol = self.mock_protocol(make_result())

        outcome = await self.service.bind_by_tw_transition(
            100, VIEWER_INT, TRANSFER_PASSWORD
        )

        protocol.assert_awaited_once_with(VIEWER, TRANSFER_PASSWORD)
        self.assertEqual(outcome.account.viewer_id, VIEWER_INT)

    async def test_protocol_entry_can_also_be_patched_on_pcr_client_export(self):
        import pcr_client

        protocol = AsyncMock(return_value=make_result())
        with patch.object(
            pcr_client, "login_tw_with_transition_code", protocol, create=True
        ):
            outcome = await self.service.bind_by_tw_transition(
                100, VIEWER, TRANSFER_PASSWORD
            )

        protocol.assert_awaited_once_with(VIEWER, TRANSFER_PASSWORD)
        self.assertEqual(outcome.account.password, UDID)

    async def test_transfer_password_is_never_persisted_or_logged(self):
        self.mock_protocol(make_result())

        outcome = await self.service.bind_by_tw_transition(
            100, VIEWER, TRANSFER_PASSWORD
        )

        accounts = await self.service.list_accounts(100)
        self.assertEqual(len(accounts), 1)
        self.assertEqual(accounts[0].account, SHORT_UDID)
        self.assertEqual(accounts[0].password, UDID)
        self.assertIsNone(accounts[0].refresh)
        self.assertNotIn(TRANSFER_PASSWORD, repr(accounts[0]))
        self.assertNotIn(TRANSFER_PASSWORD, outcome.text())
        # 没有把引继密码当成 B 站帐密存进 refreshaccount。
        self.assertIsNone(await self.store.query_refresh(TRANSFER_PASSWORD))
        self.assertIsNone(await self.store.query_refresh(VIEWER))
        self.assertNotIn(TRANSFER_PASSWORD, database_text(self.settings.db_path))
        # 日志里也不出现。
        self.assertNotIn(TRANSFER_PASSWORD, self.logger.text())


class DefaultSemanticsTests(TransitionBindTestCase):
    async def test_default_flag_and_rebind_semantics_match_existing_bind(self):
        first_result = make_result(
            viewer_id="1111111111",
            udid=UDID,
            short_udid="11111111",
            user_name="账号甲",
        )
        second_result = make_result(
            viewer_id=VIEWER,
            udid=UDID_ALT,
            short_udid=SHORT_UDID,
            user_name="账号乙",
        )
        rebind_result = make_result(
            viewer_id=VIEWER,
            udid="aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa",
            short_udid=SHORT_UDID,
            user_name="账号乙改",
        )
        protocol = self.mock_protocol(
            side_effect=[first_result, second_result, rebind_result]
        )

        first = await self.service.bind_by_tw_transition(
            100, "1111111111", TRANSFER_PASSWORD
        )
        second = await self.service.bind_by_tw_transition(
            100, VIEWER, TRANSFER_PASSWORD
        )
        self.assertEqual(first.account.is_default, 1)
        self.assertEqual(second.account.is_default, 0)
        default = await self.service.default_account(100)
        self.assertEqual(default.id, first.account.id)

        # 同一 viewer 重新绑定并声明默认：原地更新 + 切换默认。
        third = await self.service.bind_by_tw_transition(
            100, VIEWER, TRANSFER_PASSWORD, want_default=True
        )
        self.assertEqual(protocol.await_count, 3)
        self.assertEqual(third.account.id, second.account.id)
        self.assertEqual(third.account.is_default, 1)
        self.assertEqual(third.account.name, "账号乙改")
        self.assertEqual(
            third.account.password, "aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa"
        )
        self.assertEqual(third.default.id, second.account.id)
        self.assertEqual((await self.service.default_account(100)).id, second.account.id)
        self.assertEqual(len(await self.service.list_accounts(100)), 2)


class RebindTests(TransitionBindTestCase):
    async def test_rebinding_same_viewer_updates_in_place_and_replaces_session(self):
        old_client = FakeTWClient()
        new_client = FakeTWClient()
        old_result = make_result(
            udid=UDID,
            short_udid=SHORT_UDID,
            user_name="旧昵称",
            client=old_client,
        )
        new_result = make_result(
            udid=UDID_ALT,
            short_udid=SHORT_UDID_ALT,
            user_name="新昵称",
            client=new_client,
        )
        self.mock_protocol(side_effect=[old_result, new_result])

        first = await self.service.bind_by_tw_transition(
            100, VIEWER, TRANSFER_PASSWORD
        )
        await self.store.change_access(100, 2, Platform.tw_id.value)
        second = await self.service.bind_by_tw_transition(
            100, VIEWER, TRANSFER_PASSWORD
        )

        self.assertEqual(second.account.id, first.account.id)
        accounts = await self.service.list_accounts(100)
        self.assertEqual(len(accounts), 1)
        self.assertEqual(accounts[0].account, SHORT_UDID_ALT)
        self.assertEqual(accounts[0].password, UDID_ALT)
        self.assertEqual(accounts[0].name, "新昵称")
        # 原地更新保留用户的触发权限设置。
        self.assertEqual(accounts[0].allow_others, 2)

        # 同一 (viewer, platform) 键上的旧缓存被新 client 替换。
        cached = self.session.cache[(VIEWER_INT, Platform.tw_id.value)]
        self.assertIs(cached.client, new_client)
        self.assertIs(await self.service.query(accounts[0]), new_client)
        self.assertEqual(old_client.login_calls, 0)
        self.assertEqual(new_client.login_calls, 0)
        self.assertEqual(new_client.load_index_calls, 0)


class FailureTests(TransitionBindTestCase):
    async def test_failure_on_empty_book_writes_nothing(self):
        self.mock_protocol(
            side_effect=RuntimeError(
                "玩家 ID 或引继密码不正确，或账号状态异常（result_code=205）"
            )
        )

        with self.assertRaises(BindError) as ctx:
            await self.service.bind_by_tw_transition(100, VIEWER, TRANSFER_PASSWORD)

        text = str(ctx.exception)
        self.assertIn("玩家 ID 或引继密码不正确", text)
        self.assertIn("result_code=205", text)
        self.assertNotIn(TRANSFER_PASSWORD, text)
        self.assertEqual(await self.service.list_accounts(100), [])
        self.assertIsNone(await self.store.query_default_account(100))
        self.assertEqual(self.session.cache, {})

    async def test_failure_keeps_existing_record_and_cached_session(self):
        old_client = FakeTWClient()
        protocol = self.mock_protocol(
            side_effect=[
                make_result(client=old_client),
                RuntimeError("台服服务器网络请求失败"),
            ]
        )
        first = await self.service.bind_by_tw_transition(
            100, VIEWER, TRANSFER_PASSWORD
        )

        with self.assertRaises(BindError) as ctx:
            await self.service.bind_by_tw_transition(100, VIEWER, TRANSFER_PASSWORD)

        text = str(ctx.exception)
        self.assertIn("台服服务器网络请求失败", text)
        self.assertNotIn(TRANSFER_PASSWORD, text)
        self.assertNotIn("同一引继码", text)
        self.assertEqual(protocol.await_count, 2)
        accounts = await self.service.list_accounts(100)
        self.assertEqual(len(accounts), 1)
        self.assertEqual(accounts[0].id, first.account.id)
        self.assertEqual(accounts[0].account, SHORT_UDID)
        self.assertEqual(accounts[0].password, UDID)
        self.assertEqual(accounts[0].name, "台服玩家")
        cached = self.session.cache[(VIEWER_INT, Platform.tw_id.value)]
        self.assertIs(cached.client, old_client)
        self.assertIs(await self.service.query(first.account), old_client)
        self.assertEqual(old_client.login_calls, 0)

    async def test_chain_submitted_failure_prompts_retry_with_same_code(self):
        error = RuntimeError("台服目标账号复核失败：客户端会话校验不通过")
        error.chain_submitted = True
        self.mock_protocol(side_effect=error)

        with self.assertRaises(BindError) as ctx:
            await self.service.bind_by_tw_transition(100, VIEWER, TRANSFER_PASSWORD)

        text = str(ctx.exception)
        self.assertIn("台服目标账号复核失败", text)
        self.assertIn(service_module.TW_TRANSITION_RETRY_HINT, text)
        self.assertEqual(text.count("同一引继码"), 1)
        self.assertNotIn(TRANSFER_PASSWORD, text)
        self.assertEqual(await self.service.list_accounts(100), [])
        self.assertEqual(self.session.cache, {})

    async def test_hint_in_protocol_message_is_not_duplicated(self):
        error = RuntimeError(
            "台服目标账号复核失败；" + service_module.TW_TRANSITION_RETRY_HINT
        )
        error.chain_submitted = True
        self.mock_protocol(side_effect=error)

        with self.assertRaises(BindError) as ctx:
            await self.service.bind_by_tw_transition(100, VIEWER, TRANSFER_PASSWORD)

        text = str(ctx.exception)
        self.assertEqual(text.count("同一引继码"), 1)
        self.assertEqual(text.count(service_module.TW_TRANSITION_RETRY_HINT), 1)

    async def test_failure_before_submit_has_no_retry_hint(self):
        error = RuntimeError("玩家 ID 或引继密码不正确，或账号状态异常（result_code=205）")
        error.chain_submitted = False
        self.mock_protocol(side_effect=error)

        with self.assertRaises(BindError) as ctx:
            await self.service.bind_by_tw_transition(100, VIEWER, TRANSFER_PASSWORD)

        self.assertNotIn("同一引继码", str(ctx.exception))

    async def test_failure_message_and_logs_never_contain_transfer_password(self):
        self.mock_protocol(
            side_effect=RuntimeError(
                f"场外错误：引继参数 {TRANSFER_PASSWORD} 不应外泄"
            )
        )

        with self.assertRaises(BindError) as ctx:
            await self.service.bind_by_tw_transition(100, VIEWER, TRANSFER_PASSWORD)

        text = str(ctx.exception)
        self.assertNotIn(TRANSFER_PASSWORD, text)
        self.assertIn("***", text)
        self.assertNotIn(TRANSFER_PASSWORD, self.logger.text())
        self.assertEqual(await self.service.list_accounts(100), [])

    async def test_invalid_viewer_id_or_password_is_rejected_before_protocol(self):
        protocol = self.mock_protocol()

        for value in [
            "",
            "12345",
            "1234567890123",
            "abc123456",
            "-123456",
            "0",
            "123 456",
            None,
        ]:
            with self.subTest(viewer=value):
                with self.assertRaises(BindError) as ctx:
                    await self.service.bind_by_tw_transition(
                        100, value, TRANSFER_PASSWORD
                    )
                self.assertIn("玩家 ID", str(ctx.exception))
                self.assertNotIn(TRANSFER_PASSWORD, str(ctx.exception))

        for value in ["", "x" * 513]:
            with self.subTest(password_length=len(value)):
                with self.assertRaises(BindError) as ctx:
                    await self.service.bind_by_tw_transition(100, VIEWER, value)
                self.assertIn("引继密码", str(ctx.exception))
                if value:
                    self.assertNotIn(value, str(ctx.exception))

        protocol.assert_not_awaited()
        self.assertEqual(await self.service.list_accounts(100), [])
        self.assertEqual(self.session.cache, {})


class InconsistentResultTests(TransitionBindTestCase):
    async def assert_rejected_without_writing(self, result, expected="账号未修改"):
        with patch.object(
            service_module,
            "login_tw_with_transition_code",
            AsyncMock(return_value=result),
        ):
            with self.assertRaises(BindError) as ctx:
                await self.service.bind_by_tw_transition(
                    100, VIEWER, TRANSFER_PASSWORD
                )
        self.assertIn(expected, str(ctx.exception))
        self.assertNotIn(TRANSFER_PASSWORD, str(ctx.exception))
        self.assertEqual(await self.service.list_accounts(100), [])
        self.assertEqual(self.session.cache, {})

    async def test_viewer_mismatch_is_rejected(self):
        await self.assert_rejected_without_writing(
            make_result(viewer_id=OTHER_VIEWER), expected="不一致"
        )

    async def test_index_viewer_mismatch_is_rejected(self):
        result = make_result()
        result.index = make_index(int(OTHER_VIEWER), "别的号")
        await self.assert_rejected_without_writing(result, expected="校验不一致")

    async def test_missing_client_or_index_is_rejected(self):
        missing_index = make_result()
        missing_index.index = None
        await self.assert_rejected_without_writing(missing_index, expected="不完整")

        missing_client = make_result()
        missing_client.client = None
        await self.assert_rejected_without_writing(missing_client, expected="不完整")

    async def test_missing_three_elements_is_rejected(self):
        result = make_result()
        result.credentials.udid = ""
        await self.assert_rejected_without_writing(result, expected="三要素不完整")

        result = make_result()
        result.credentials.short_udid = ""
        await self.assert_rejected_without_writing(result, expected="三要素不完整")

    async def test_conflicting_existing_record_is_not_overwritten(self):
        # 先存一个同 viewer 的旧台服账号；协议层返回别的玩家 ID 时不能改到它。
        existing = make_result()
        self.mock_protocol(existing)
        first = await self.service.bind_by_tw_transition(
            100, VIEWER, TRANSFER_PASSWORD
        )
        conflicting = make_result(viewer_id=OTHER_VIEWER)
        with patch.object(
            service_module,
            "login_tw_with_transition_code",
            AsyncMock(return_value=conflicting),
        ):
            with self.assertRaises(BindError):
                await self.service.bind_by_tw_transition(
                    100, VIEWER, TRANSFER_PASSWORD
                )
        accounts = await self.service.list_accounts(100)
        self.assertEqual(len(accounts), 1)
        self.assertEqual(accounts[0].id, first.account.id)
        self.assertEqual(accounts[0].viewer_id, VIEWER_INT)
        self.assertEqual(accounts[0].password, UDID)


if __name__ == "__main__":
    unittest.main()
