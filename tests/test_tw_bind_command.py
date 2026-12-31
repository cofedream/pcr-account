"""账号管理插件壳：台引继绑定账号 指令的离线测试。

在测试进程里注入最小的 hoshino / nonebot 桩，直接把仓库根目录的
``service.py`` 当模块加载；账号服务用假对象替换，不连数据库、游戏服或
真实凭据。所有玩家 ID / 引继密码均为合成值。
"""

import importlib.util
import sys
import types
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock

ROOT = Path(__file__).resolve().parents[1]

TRANSFER_PASSWORD = "synthetic-transfer-password-0001"
VIEWER = "2222333344"


class FakeLogger:
    def __init__(self):
        self.errors = []
        self.warnings = []
        self.infos = []

    def error(self, message, *args, **kwargs):
        self.errors.append(str(message))

    def warning(self, message, *args, **kwargs):
        self.warnings.append(str(message))

    def info(self, message, *args, **kwargs):
        self.infos.append(str(message))


def load_shell():
    """加载插件壳并返回它注册的触发器、命令与依赖桩。"""
    logger = FakeLogger()
    commands = []
    services = []

    class Service:
        def __init__(self, name, help_="", visible=True, bundle=""):
            self.name = name
            self.help_ = help_
            self.visible = visible
            self.bundle = bundle
            self.fullmatches = {}
            self.startups = []
            services.append(self)

        def on_fullmatch(self, *words, only_to_me=False):
            if len(words) == 1 and not isinstance(words[0], str):
                words = words[0]

            def deco(func):
                for word in words:
                    self.fullmatches[word] = func
                return func

            return deco

        def on_prefix(self, *prefixes, only_to_me=False):
            def deco(func):
                return func

            return deco

    def on_command(name, aliases=(), **kwargs):
        def deco(func):
            commands.append(
                SimpleNamespace(
                    name=name, aliases=tuple(aliases), func=func, kwargs=kwargs
                )
            )
            return func

        return deco

    def noop_decorator(*args, **kwargs):
        def deco(func):
            return func

        return deco

    nonebot = types.ModuleType("nonebot")
    nonebot.CommandSession = type("CommandSession", (), {})
    nonebot.NoticeSession = type("NoticeSession", (), {})
    nonebot.logger = logger
    nonebot.on_command = on_command
    nonebot.on_notice = noop_decorator
    nonebot.on_startup = noop_decorator

    hoshino = types.ModuleType("hoshino")
    hoshino.Service = Service
    typing_module = types.ModuleType("hoshino.typing")
    typing_module.CommandSession = nonebot.CommandSession
    typing_module.CQEvent = type("CQEvent", (), {})
    typing_module.HoshinoBot = type("HoshinoBot", (), {})
    hoshino.typing = typing_module

    names = ("hoshino", "hoshino.typing", "nonebot")
    saved = {name: sys.modules.get(name) for name in names}
    sys.modules["hoshino"] = hoshino
    sys.modules["hoshino.typing"] = typing_module
    sys.modules["nonebot"] = nonebot
    try:
        spec = importlib.util.spec_from_file_location(
            "pcr_account_shell_under_test_tw_bind", ROOT / "service.py"
        )
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
    finally:
        for name, value in saved.items():
            if value is None:
                sys.modules.pop(name, None)
            else:
                sys.modules[name] = value

    return SimpleNamespace(
        module=module,
        sv=services[-1],
        commands=commands,
        logger=logger,
    )


def make_outcome(want_default=False):
    from pcr_account import Account, BindOutcome

    account = Account(
        id=7,
        user_id=100,
        platform=2,
        viewer_id=int(VIEWER),
        account="87654321",
        password="0123456789abcdef0123456789abcdef",
        name="台服玩家",
        is_default=1 if want_default else 0,
    )
    default = account if want_default else account
    return BindOutcome(account=account, default=default)


class FakeAccountService:
    def __init__(self, outcome=None, error=None, tw_outcome=None):
        self.outcome = outcome if outcome is not None else make_outcome()
        self.error = error
        self.tw_outcome = tw_outcome if tw_outcome is not None else make_outcome()
        self.init_calls = 0
        self.transition_calls = []
        self.tw_calls = []

    async def init(self):
        self.init_calls += 1

    async def bind_by_tw_transition(
        self, user_id, viewer_id, transfer_password, want_default=False
    ):
        self.transition_calls.append(
            (user_id, viewer_id, transfer_password, want_default)
        )
        if self.error is not None:
            raise self.error
        return self.outcome

    async def bind_by_tw(self, user_id, short_udid, udid, viewer_id, want_default=False):
        self.tw_calls.append(
            (user_id, short_udid, udid, viewer_id, want_default)
        )
        return self.tw_outcome


def bind_account_service(shell, service):
    shell.module.configure_service = lambda **kwargs: service
    return service


def make_session(text, user_id=100, detail_type="private"):
    return SimpleNamespace(
        ctx=SimpleNamespace(
            detail_type=detail_type,
            user_id=user_id,
            message=SimpleNamespace(extract_plain_text=lambda: text),
        ),
        send=AsyncMock(),
    )


def handler_for(shell, name):
    matches = [c for c in shell.commands if c.name == name]
    assert len(matches) == 1, [c.name for c in shell.commands]
    return matches[0]


class RegistrationTests(unittest.TestCase):
    def test_command_is_registered_once_without_touching_old_tw_bind(self):
        shell = load_shell()

        new_command = handler_for(shell, "台引继绑定账号")
        self.assertEqual(new_command.aliases, ())
        self.assertTrue(new_command.func.__name__ == "bind_support_tw_transition")

        old_command = handler_for(shell, "台绑定账号")
        self.assertEqual(old_command.aliases, ())
        self.assertEqual(old_command.func.__name__, "bind_support_tw")
        self.assertIsNot(old_command.func, new_command.func)
        # 旧指令仍只按三要素绑定，不会被新指令接管。
        self.assertNotIn("台引继绑定账号", shell.sv.fullmatches)

    def test_help_mentions_private_use_credentials_and_retry_semantics(self):
        shell = load_shell()
        help_text = shell.module.sv_help

        self.assertIn("台引继绑定账号", help_text)
        self.assertIn("玩家ID", help_text)
        self.assertIn("引继密码", help_text)
        self.assertIn("私聊", help_text)
        self.assertIn("引继密码等同于账号凭据", help_text)
        self.assertIn("不会保存", help_text)
        self.assertIn("新 UDID", help_text)
        self.assertIn("旧的 short_udid/udid 三要素随即失效", help_text)
        self.assertIn("同一引继码重试", help_text)
        # 旧的三要素绑定说明保持原样。
        self.assertIn("【台绑定账号+short_udid+udid_viewer_id】加号为空格", help_text)
        self.assertIn("【台引继绑定账号+玩家ID+引继密码】", help_text)
        self.assertIn("默认", help_text)


class CommandSuccessTests(unittest.IsolatedAsyncioTestCase):
    async def test_private_command_calls_service_and_sends_existing_success_text(self):
        shell = load_shell()
        outcome = make_outcome(want_default=True)
        fake = bind_account_service(shell, FakeAccountService(outcome))
        session = make_session(
            f"台引继绑定账号 {VIEWER} {TRANSFER_PASSWORD}", user_id=200
        )

        await handler_for(shell, "台引继绑定账号").func(session)

        self.assertEqual(fake.init_calls, 1)
        self.assertEqual(
            fake.transition_calls, [(200, VIEWER, TRANSFER_PASSWORD, False)]
        )
        self.assertEqual(fake.tw_calls, [])
        text = session.send.await_args.args[0]
        self.assertEqual(
            text,
            shell.module.format_bind_success(outcome.account, outcome.default),
        )
        self.assertTrue(text.startswith("绑定成功："))
        self.assertIn("台服：台服玩家（游戏ID 2222333344）", text)
        self.assertIn("已设为默认账号", text)
        self.assertNotIn(TRANSFER_PASSWORD, text)
        self.assertEqual(shell.logger.errors, [])

    async def test_trailing_default_flag_is_passed_through(self):
        shell = load_shell()
        outcome = make_outcome(want_default=True)
        fake = bind_account_service(shell, FakeAccountService(outcome))
        session = make_session(
            f"台引继绑定账号 {VIEWER} {TRANSFER_PASSWORD} 默认"
        )

        await handler_for(shell, "台引继绑定账号").func(session)

        self.assertEqual(
            fake.transition_calls, [(100, VIEWER, TRANSFER_PASSWORD, True)]
        )
        text = session.send.await_args.args[0]
        self.assertIn("绑定成功", text)

    async def test_wrong_argument_count_sends_help_without_calling_service(self):
        shell = load_shell()
        fake = bind_account_service(shell, FakeAccountService())
        handler = handler_for(shell, "台引继绑定账号").func

        for text in [
            "台引继绑定账号",
            f"台引继绑定账号 {VIEWER}",
            f"台引继绑定账号 {VIEWER} {TRANSFER_PASSWORD} 多余",
        ]:
            with self.subTest(text=text):
                session = make_session(text)
                await handler(session)
                sent = session.send.await_args.args[0]
                self.assertIn("台引继绑定账号", sent)
                self.assertIn("私聊", sent)

        self.assertEqual(fake.transition_calls, [])
        self.assertEqual(fake.init_calls, 0)


class CommandFailureTests(unittest.IsolatedAsyncioTestCase):
    async def test_bind_error_text_is_shown_as_is_without_password_or_traceback(self):
        from pcr_account import BindError

        shell = load_shell()
        error = BindError(
            "台服引继绑定失败：引继可能已完成，请用同一引继码重试"
        )
        fake = bind_account_service(shell, FakeAccountService(error=error))
        session = make_session(f"台引继绑定账号 {VIEWER} {TRANSFER_PASSWORD}")

        await handler_for(shell, "台引继绑定账号").func(session)

        self.assertEqual(
            fake.transition_calls, [(100, VIEWER, TRANSFER_PASSWORD, False)]
        )
        text = session.send.await_args.args[0]
        self.assertEqual(text, str(error))
        self.assertIn("同一引继码重试", text)
        self.assertNotIn(TRANSFER_PASSWORD, text)
        # 账号层文案已脱敏，不再额外打 traceback。
        self.assertEqual(shell.logger.errors, [])

    async def test_unexpected_error_sends_bind_failed_and_logs(self):
        shell = load_shell()
        fake = bind_account_service(
            shell, FakeAccountService(error=RuntimeError("数据库炸了"))
        )
        session = make_session(f"台引继绑定账号 {VIEWER} {TRANSFER_PASSWORD}")

        await handler_for(shell, "台引继绑定账号").func(session)

        self.assertEqual(len(fake.transition_calls), 1)
        text = session.send.await_args.args[0]
        self.assertIn("绑定失败", text)
        self.assertIn("数据库炸了", text)
        self.assertTrue(
            any("RuntimeError" in message for message in shell.logger.errors),
            shell.logger.errors,
        )


class LegacyTwBindTests(unittest.IsolatedAsyncioTestCase):
    async def test_old_three_element_command_semantics_are_unchanged(self):
        shell = load_shell()
        fake = bind_account_service(shell, FakeAccountService())
        session = make_session(
            "台绑定账号 87654321 0123456789abcdef0123456789abcdef 2222333344 默认"
        )

        await handler_for(shell, "台绑定账号").func(session)

        self.assertEqual(
            fake.tw_calls,
            [
                (
                    100,
                    "87654321",
                    "0123456789abcdef0123456789abcdef",
                    2222333344,
                    True,
                )
            ],
        )
        self.assertEqual(fake.transition_calls, [])
        text = session.send.await_args.args[0]
        self.assertTrue(text.startswith("绑定成功："))


if __name__ == "__main__":
    unittest.main()
