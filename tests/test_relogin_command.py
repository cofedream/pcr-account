"""账号管理插件壳：重登pcr 指令的离线测试。

在测试进程里注入最小的 hoshino / nonebot 桩，直接把仓库根目录的
``service.py`` 当模块加载；账号服务用假对象替换，不连数据库、游戏服或
真实凭据。
"""

import importlib.util
import sys
import types
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock

ROOT = Path(__file__).resolve().parents[1]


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
            "pcr_account_shell_under_test", ROOT / "service.py"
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


class ReloginRegistrationTests(unittest.TestCase):
    def test_help_and_trigger_are_registered_without_aliases(self):
        shell = load_shell()

        self.assertIn("重登pcr", shell.module.sv_help)
        self.assertIn("会顶掉正在游戏的你", shell.module.sv_help)
        self.assertIn("重登pcr", shell.sv.fullmatches)

        relogin_commands = [c for c in shell.commands if c.name == "重登pcr"]
        self.assertEqual(len(relogin_commands), 1)
        self.assertEqual(relogin_commands[0].aliases, ())

        registered_names = set(shell.sv.fullmatches)
        for command in shell.commands:
            registered_names.add(command.name)
            registered_names.update(command.aliases)
        relogin_related = {
            name
            for name in registered_names
            if "重登" in name or name in ("登录", "重新登录")
        }
        self.assertEqual(relogin_related, {"重登pcr"})


class FakeAccountService:
    def __init__(self, account=None, query_error=None):
        self.account = account
        self.query_error = query_error
        self.init_calls = 0
        self.default_calls = []
        self.queries = []

    async def init(self):
        self.init_calls += 1

    async def default_account(self, user_id):
        self.default_calls.append(user_id)
        return self.account

    async def query(self, account, is_force=False):
        self.queries.append((account, is_force))
        if self.query_error is not None:
            raise self.query_error
        return object()


def bind_account_service(shell, service):
    shell.module.configure_service = lambda **kwargs: service
    return service


def account(name="栞栞", viewer_id=111, platform=0):
    return SimpleNamespace(name=name, viewer_id=viewer_id, platform=platform)


class ReloginGroupTests(unittest.IsolatedAsyncioTestCase):
    async def test_group_relogin_force_queries_default_account(self):
        shell = load_shell()
        default = account()
        fake = bind_account_service(shell, FakeAccountService(default))
        bot = SimpleNamespace(send=AsyncMock())
        ev = SimpleNamespace(user_id=100)

        await shell.sv.fullmatches["重登pcr"](bot, ev)

        self.assertEqual(fake.default_calls, [100])
        self.assertEqual(fake.queries, [(default, True)])
        text = bot.send.await_args.args[1]
        self.assertIn("重登成功", text)
        self.assertIn("栞栞", text)
        self.assertIn("111", text)


class ReloginNoAccountTests(unittest.IsolatedAsyncioTestCase):
    async def test_without_bound_account_prompts_and_skips_login(self):
        shell = load_shell()
        fake = bind_account_service(shell, FakeAccountService(None))
        bot = SimpleNamespace(send=AsyncMock())

        await shell.sv.fullmatches["重登pcr"](bot, SimpleNamespace(user_id=100))

        self.assertEqual(fake.queries, [])
        text = bot.send.await_args.args[1]
        self.assertIn("还没有绑定账号", text)
        self.assertIn("绑定账号帮助", text)


class ReloginFailureTests(unittest.IsolatedAsyncioTestCase):
    async def test_query_failure_reports_error_and_logs_details(self):
        shell = load_shell()
        default = account()
        fake = bind_account_service(
            shell, FakeAccountService(default, query_error=RuntimeError("服务端炸了"))
        )
        bot = SimpleNamespace(send=AsyncMock())

        await shell.sv.fullmatches["重登pcr"](bot, SimpleNamespace(user_id=100))

        self.assertEqual(fake.queries, [(default, True)])
        text = bot.send.await_args.args[1]
        self.assertIn("重登失败", text)
        self.assertIn("服务端炸了", text)
        self.assertTrue(
            any(
                "RuntimeError" in message and "服务端炸了" in message
                for message in shell.logger.errors
            ),
            shell.logger.errors,
        )


class ReloginPrivateTests(unittest.IsolatedAsyncioTestCase):
    def private_handler(self, shell):
        return next(c.func for c in shell.commands if c.name == "重登pcr")

    async def test_private_relogin_uses_sender_default_account(self):
        shell = load_shell()
        default = account(name="私聊号", viewer_id=222)
        fake = bind_account_service(shell, FakeAccountService(default))
        session = SimpleNamespace(
            ctx=SimpleNamespace(detail_type="private", user_id=200),
            send=AsyncMock(),
        )

        await self.private_handler(shell)(session)

        self.assertEqual(fake.default_calls, [200])
        self.assertEqual(fake.queries, [(default, True)])
        text = session.send.await_args.args[0]
        self.assertIn("重登成功", text)
        self.assertIn("私聊号", text)

    async def test_group_message_is_left_to_service_trigger(self):
        shell = load_shell()
        fake = bind_account_service(shell, FakeAccountService(account()))
        session = SimpleNamespace(
            ctx=SimpleNamespace(detail_type="group", user_id=200),
            send=AsyncMock(),
        )

        await self.private_handler(shell)(session)

        self.assertEqual(fake.default_calls, [])
        self.assertEqual(fake.queries, [])
        session.send.assert_not_awaited()


if __name__ == "__main__":
    unittest.main()
