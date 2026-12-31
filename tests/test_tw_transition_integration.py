"""独立验收：台服「玩家 ID + 引继密码」绑定端到端集成。

与成员测试的区分：这里不 mock ``login_tw_with_transition_code`` 的返回值，
只把 httpx 的传输层换成按真实 AES-CBC + msgpack 协议应答的脚本服务器；
从 ``AccountService.bind_by_tw_transition`` 一路走到真实 SQLite 与
``ClientSession`` 缓存，再验证后续 TW 会话复用不再登录/换绑。

全部 UDID、玩家 ID、引继密码均为合成值；不访问网络，不使用真实凭据。
"""

import base64
import hashlib
import sqlite3
import ssl
import tempfile
import traceback
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

import httpx
import msgpack
from Crypto.Cipher import AES
from Crypto.Util.Padding import pad, unpad
from loguru import logger as loguru_logger

import pcr_client.apiclient as apiclient
from pcr_account import AccountService, AccountSettings, AccountStore, BindError
from pcr_account import service as service_module
from pcr_account import session as session_module
from pcr_client import (
    DEFAULT_TW_VERSION,
    TWClient,
    Platform,
    configure,
    get_config,
    login_tw_with_transition_code,
)

SALT = "r!I@nt8e5i="
USER = 100
TARGET_VIEWER = "1234567890"
TARGET_INT = int(TARGET_VIEWER)
OTHER_VIEWER = "1234567891"
OTHER_INT = int(OTHER_VIEWER)
VIEWER_B = "1987654321"
VIEWER_B_INT = int(VIEWER_B)
GUEST_VIEWER = 987654321
GUEST_SHORT = "556677889"
SHORT_SEED = "445566778"
PASSWORD = "Synthetic-Transition-Pass-7c1e"
PASSWORD_HASH = hashlib.md5((PASSWORD + SALT).encode("utf-8")).hexdigest()
UDID_SEED = "00112233445566778899aabbccddeeff"
UDID_A = "0123456789abcdef0123456789abcdef"
UDID_B = "11112222333344445555666677778888"
UDID_C = "aaaabbbbccccddddeeeeffff00001111"
UDID_D = "1234567890abcdef1234567890abcdef"
UDID_E = "fedcba9876543210fedcba9876543210"

STEP_PATHS = [
    "/tool/check_agreement",
    "/tool/signup",
    "/check/game_start",
    "/load/index",
    "/check/check_agreement",
    "/check/game_start",
    "/account/get_by_transition_code",
    "/account/chain_by_transition_code",
    "/check/check_agreement",
    "/check/game_start",
    "/load/index",
]


def hyphenate(udid: str) -> str:
    return (
        f"{udid[:8]}-{udid[8:12]}-{udid[12:16]}-{udid[16:20]}-{udid[20:]}"
    )


def md5_salt(text: str) -> str:
    """台服 SID/PARAM 里统一使用的 md5(text + SALT)。"""
    return hashlib.md5((text + SALT).encode("utf-8")).hexdigest()


def decrypt_viewer(encrypted, key: bytes, udid_compact: str) -> str:
    raw = base64.b64decode(encrypted)
    plain = unpad(
        AES.new(raw[-32:], AES.MODE_CBC, udid_compact[:16].encode("ascii")).decrypt(
            raw[:-32]
        ),
        16,
    )
    return plain.decode("utf-8")


def expected_param(hyphen_udid: str, path: str, raw: bytes, viewer_part: str) -> str:
    return hashlib.sha1(
        (
            hyphen_udid
            + path
            + base64.b64encode(raw).decode("ascii")
            + viewer_part
        ).encode("utf-8")
    ).hexdigest()


def assert_encoded_identifier(test: unittest.TestCase, encoded: str, value: str):
    """SHORT-UDID / UDID 头：长度前缀 + 每位 4 字符展开 + 32 位随机数字后缀。"""
    test.assertEqual(encoded[:4], f"{len(value):04x}")
    test.assertEqual(len(encoded), 4 + len(value) * 4 + 32)
    body = encoded[4 : 4 + len(value) * 4]
    for i in range(len(value) * 4):
        if i % 4 == 2:
            test.assertEqual(body[i], chr(ord(value[i // 4]) + 10))
        else:
            test.assertIn(body[i], "0123456789")
    test.assertTrue(encoded[-32:].isdigit())


def database_text(path) -> str:
    """把数据库里所有表的所有行拼成文本，用来断言密码没有落入任何表。"""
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


def success_responses(
    *,
    target_viewer: str = TARGET_VIEWER,
    guest_viewer: int = GUEST_VIEWER,
    guest_short: str = GUEST_SHORT,
    user_name: str = "Synthetic TW",
    agreement_ver: int = 1004,
    policy_ver: int = 2002,
    now_viewer=None,
    load_viewer=None,
):
    """11 步默认成功响应。"""
    target_int = int(target_viewer)
    guest_int = int(guest_viewer)
    short_int = int(guest_short)
    now = target_int if now_viewer is None else now_viewer
    viewer = target_int if load_viewer is None else load_viewer
    return [
        {
            "path": "/tool/check_agreement",
            "payload": {
                "data_headers": {"result_code": 1},
                "data": {"agreement_ver": agreement_ver, "policy_ver": policy_ver},
            },
        },
        {
            "path": "/tool/signup",
            "payload": {
                "data_headers": {
                    "result_code": 1,
                    "viewer_id": guest_int,
                    "short_udid": short_int,
                    "sid": "guest-signup-sid",
                    "required_res_ver": "00620027",
                },
                "data": {},
            },
        },
        {
            "path": "/check/game_start",
            "payload": {
                "data_headers": {"result_code": 1, "sid": "guest-game-sid"},
                "data": {},
            },
        },
        {
            "path": "/load/index",
            "payload": {
                "data_headers": {
                    "result_code": 1,
                    "viewer_id": guest_int,
                    "short_udid": short_int,
                    "sid": "",
                },
                "data": {
                    "user_info": {
                        "viewer_id": guest_int,
                        "user_name": "Guest",
                        "team_level": 1,
                    }
                },
            },
        },
        {
            "path": "/check/check_agreement",
            "payload": {"data_headers": {"result_code": 1, "sid": ""}, "data": {}},
        },
        {
            "path": "/check/game_start",
            "payload": {
                "data_headers": {"result_code": 1, "sid": ""},
                "data": {"now_viewer_id": guest_int},
            },
        },
        {
            "path": "/account/get_by_transition_code",
            "payload": {"data_headers": {"result_code": 1, "sid": ""}, "data": {}},
        },
        {
            "path": "/account/chain_by_transition_code",
            "payload": {
                "data_headers": {"result_code": 1, "sid": "chain-sid"},
                "data": {},
            },
        },
        {
            "path": "/check/check_agreement",
            "payload": {"data_headers": {"result_code": 1, "sid": ""}, "data": {}},
        },
        {
            "path": "/check/game_start",
            "payload": {
                "data_headers": {"result_code": 1, "sid": "target-game-sid"},
                "data": {"now_viewer_id": now},
            },
        },
        {
            "path": "/load/index",
            "payload": {
                "data_headers": {
                    "result_code": 1,
                    "viewer_id": viewer,
                    "short_udid": short_int,
                    "sid": "",
                    "required_res_ver": "00620027",
                },
                "data": {
                    "user_info": {
                        "viewer_id": target_int,
                        "user_name": user_name,
                        "team_level": 379,
                    }
                },
            },
        },
    ]


def make_round(udid: str, target_viewer: str = TARGET_VIEWER, **kwargs):
    return {
        "udid": udid,
        "responses": success_responses(target_viewer=target_viewer, **kwargs),
    }


def reuse_load_response():
    """绑定成功后的第 12 个请求：用缓存 client 直接再拉一次 load/index。"""
    return {
        "path": "/load/index",
        "payload": {
            "data_headers": {
                "result_code": 1,
                "viewer_id": TARGET_INT,
                "short_udid": int(GUEST_SHORT),
                "sid": "reuse-sid",
            },
            "data": {
                "user_info": {
                    "viewer_id": TARGET_INT,
                    "user_name": "Synthetic TW",
                    "team_level": 380,
                }
            },
        },
    }


class ScriptedTwServer:
    """按脚本回包并记录解密后的请求；响应使用该次请求的 key 加密。"""

    def __init__(self, rounds):
        self.rounds = list(rounds)
        self.calls = []
        self._factory_index = 0

    def next_udid(self) -> str:
        udid = self.rounds[self._factory_index]["udid"]
        self._factory_index += 1
        # 故意返回「大写 + 连字符」形式，验证 protocol 层会归一化成 32 位小写 hex。
        return hyphenate(udid).upper()

    def _locate(self, index):
        offset = 0
        for round_spec in self.rounds:
            responses = round_spec["responses"]
            if index < offset + len(responses):
                return round_spec, responses[index - offset]
            offset += len(responses)
        raise AssertionError(f"unexpected extra request #{index + 1}")

    def __call__(self, request: httpx.Request) -> httpx.Response:
        round_spec, spec = self._locate(len(self.calls))
        path = request.url.path
        if path != spec["path"]:
            raise AssertionError(
                f"request #{len(self.calls) + 1}: expected {spec['path']}, got {path}"
            )
        udid = round_spec["udid"]
        body = request.content
        key = body[-32:]
        plain = unpad(
            AES.new(key, AES.MODE_CBC, udid[:16].encode("ascii")).decrypt(body[:-32]),
            16,
        )
        payload = msgpack.unpackb(plain, raw=False, strict_map_key=False)
        self.calls.append(
            {
                "method": request.method,
                "url": str(request.url),
                "scheme": request.url.scheme,
                "host": request.url.host,
                "path": path,
                "headers": {k.lower(): v for k, v in request.headers.items()},
                "body": payload,
                "raw": plain,
                "key": key,
            }
        )
        result = spec["payload"]
        packed = msgpack.packb(result, use_bin_type=False)
        encrypted = AES.new(key, AES.MODE_CBC, udid[:16].encode("ascii")).encrypt(
            pad(packed, 16)
        ) + key
        return httpx.Response(
            spec.get("status", 200), content=base64.b64encode(encrypted)
        )


class TwTransitionBindIntegrationTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        config = get_config()
        self._saved_config = (config.data_dir, config.version, config.tw_version)
        self.addCleanup(self._restore_config)
        self.tmpdir = tempfile.TemporaryDirectory()
        self.settings = AccountSettings.load(self.tmpdir.name)
        # 台服 APP-VER 固定为默认值，避免其他测试改过全局配置影响断言。
        configure(data_dir=self.tmpdir.name, tw_version=DEFAULT_TW_VERSION)
        self.store = AccountStore(self.settings.db_path)
        await self.store.create_all()
        self.service = AccountService(self.settings, store=self.store)
        self.session = self.service.session
        self.logs = []
        handler_id = loguru_logger.add(
            lambda message: self.logs.append(str(message)),
            level="DEBUG",
            format="{message}",
        )
        self.addCleanup(loguru_logger.remove, handler_id)
        # 任何「真实网络 / 二次建客户端 / 二次登录 / 探活」都会立刻触发哨兵。
        self.guards = [
            patch.object(
                apiclient,
                "get_tw_http_client",
                side_effect=AssertionError("不应使用真实台服 HTTP 客户端"),
            ),
            patch.object(
                session_module,
                "tw_pcrclient",
                side_effect=AssertionError("不应重新创建台服客户端"),
            ),
            patch.object(
                session_module,
                "probe_client",
                AsyncMock(side_effect=AssertionError("不应探活")),
            ),
            patch.object(
                service_module,
                "check_client",
                AsyncMock(side_effect=AssertionError("不应再次 check_client")),
            ),
        ]
        for guard in self.guards:
            guard.start()
            self.addCleanup(guard.stop)
        self.logins = []
        self._http_clients = []

    async def asyncTearDown(self):
        await self.service.close()
        self.tmpdir.cleanup()

    def _restore_config(self):
        config = get_config()
        config.data_dir, config.version, config.tw_version = self._saved_config

    def logs_text(self) -> str:
        return "\n".join(self.logs)

    async def start_server(self, rounds):
        """把真实 protocol 层入口接到脚本服务器：只替换传输层，不 mock 返回值。"""
        server = ScriptedTwServer(rounds)
        http_client = httpx.AsyncClient(transport=httpx.MockTransport(server))
        self._http_clients.append(http_client)
        self.addAsyncCleanup(http_client.aclose)

        async def protocol_entry(viewer_id, transfer_password, **kwargs):
            self.logins.append((viewer_id, transfer_password))
            return await login_tw_with_transition_code(
                viewer_id,
                transfer_password,
                udid_factory=server.next_udid,
                http_client=http_client,
            )

        patcher = patch.object(
            service_module, "login_tw_with_transition_code", protocol_entry
        )
        patcher.start()
        self.addCleanup(patcher.stop)
        return server

    async def test_bind_saves_three_elements_and_reuses_tw_session(self):
        round_one = make_round(UDID_A)
        round_one["responses"].append(reuse_load_response())
        server = await self.start_server([round_one])

        outcome = await self.service.bind_by_tw_transition(
            USER, f"  {TARGET_VIEWER}  ", PASSWORD
        )

        # 仅一次协议登录、仅 11 个请求：不二次登录/不二次换绑。
        self.assertEqual(self.logins, [(TARGET_VIEWER, PASSWORD)])
        calls = server.calls
        self.assertEqual(len(calls), 11)
        self.assertEqual([call["path"] for call in calls], STEP_PATHS)
        for call in calls:
            self.assertEqual(call["method"], "POST")
            self.assertEqual(call["scheme"], "https")
            self.assertEqual(call["host"], "api-pc.so-net.tw")
            self.assertEqual(call["body"]["tw_server_id"], "1")
            self.assertEqual(call["headers"]["app-ver"], "6.0.1")
            self.assertEqual(call["headers"]["x-unity-version"], "6000.0.75f1")
            self.assertTrue(
                call["headers"]["user-agent"].startswith("UnityPlayer/6000.0.75f1 ")
            )

        # RES-VER：匿名注册 00620001 → signup 回包切到登录版本 → 新会话固定。
        self.assertEqual(
            [call["headers"]["res-ver"] for call in calls],
            ["00620001", "00620001"] + ["00620027"] * 9,
        )

        # SID 初值（按当前 viewer 重置）与响应非空 sid 的滚动。
        hyphen = hyphenate(UDID_A)
        initial_guest_sid = md5_salt(f"0{hyphen}")
        fresh_guest_sid = md5_salt(f"{GUEST_VIEWER}{hyphen}")
        fresh_target_sid = md5_salt(f"{TARGET_INT}{hyphen}")
        self.assertEqual(
            [call["headers"]["sid"] for call in calls],
            [
                initial_guest_sid,
                initial_guest_sid,
                md5_salt("guest-signup-sid"),
                md5_salt("guest-game-sid"),
                fresh_guest_sid,
                fresh_guest_sid,
                fresh_guest_sid,
                fresh_guest_sid,
                fresh_target_sid,
                fresh_target_sid,
                md5_salt("target-game-sid"),
            ],
        )

        # 匿名 /tool/* 的 PARAM 末尾 viewer 段为空串，其余为当前 viewer。
        viewer_parts = ["", ""] + [str(GUEST_VIEWER)] * 6 + [TARGET_VIEWER] * 3
        for call, viewer_part in zip(calls, viewer_parts):
            self.assertEqual(
                call["headers"]["param"],
                expected_param(hyphen, call["path"], call["raw"], viewer_part),
            )

        # UDID 头：仅匿名两步携带，输入是 36 位带连字符 UUID（长度前缀 0024）。
        self.assertEqual(calls[0]["headers"]["udid"][:4], "0024")
        self.assertEqual(calls[1]["headers"]["udid"][:4], "0024")
        for index in (0, 1):
            assert_encoded_identifier(self, calls[index]["headers"]["udid"], hyphen)
        for index in range(2, 11):
            self.assertNotIn("udid", calls[index]["headers"])

        # SHORT-UDID：匿名阶段是 "0"，signup 后换成游客短 UDID（含目标新会话）。
        for index, call in enumerate(calls):
            short_value = "0" if index < 2 else GUEST_SHORT
            assert_encoded_identifier(self, call["headers"]["short-udid"], short_value)

        # 请求体里的 viewer_id 是加密后的当前 viewer（匿名时是 "0"）。
        expected_body_viewers = (
            ["0", "0"] + [str(GUEST_VIEWER)] * 6 + [TARGET_VIEWER] * 3
        )
        for call, expected in zip(calls, expected_body_viewers):
            self.assertEqual(
                decrypt_viewer(call["body"]["viewer_id"], call["key"], UDID_A),
                expected,
            )

        # 11 步字段。
        self.assertEqual(set(calls[0]["body"]), {"viewer_id", "tw_server_id"})
        self.assertEqual(
            set(calls[1]["body"]),
            {"viewer_id", "tw_server_id", "carrier", "agreement_ver", "policy_ver"},
        )
        self.assertEqual(calls[1]["body"]["carrier"], "HUAWEI")
        self.assertEqual(calls[1]["body"]["agreement_ver"], 1004)
        self.assertEqual(calls[1]["body"]["policy_ver"], 2002)
        for index in (2, 4, 5, 8, 9):
            self.assertEqual(set(calls[index]["body"]), {"viewer_id", "tw_server_id"})
        for index in (3, 10):
            self.assertEqual(
                set(calls[index]["body"]), {"viewer_id", "tw_server_id", "carrier"}
            )
            self.assertEqual(calls[index]["body"]["carrier"], "Android")
        self.assertEqual(
            set(calls[6]["body"]),
            {"viewer_id", "tw_server_id", "input_viewer_id", "password"},
        )
        self.assertEqual(
            set(calls[7]["body"]),
            {
                "viewer_id",
                "tw_server_id",
                "input_viewer_id",
                "password",
                "connect_type",
            },
        )
        for index in (6, 7):
            self.assertEqual(calls[index]["body"]["input_viewer_id"], TARGET_INT)
            self.assertIsInstance(calls[index]["body"]["input_viewer_id"], int)
            self.assertEqual(calls[index]["body"]["password"], PASSWORD_HASH)
            self.assertNotIn(PASSWORD.encode("utf-8"), calls[index]["raw"])
        self.assertEqual(calls[7]["body"]["connect_type"], 4)
        self.assertIsInstance(calls[7]["body"]["connect_type"], int)

        # DEVICE-ID 跨所有阶段保持不变。
        expected_device_id = hashlib.md5(f"{UDID_A}:0:0".encode("utf-8")).hexdigest()
        self.assertEqual(
            {call["headers"]["device-id"] for call in calls}, {expected_device_id}
        )

        # 账号层：三要素与资料落库、首绑自动成为默认账号。
        account = outcome.account
        self.assertEqual(account.platform, Platform.tw_id.value)
        self.assertEqual(account.viewer_id, TARGET_INT)
        self.assertEqual(account.account, GUEST_SHORT)
        self.assertEqual(account.password, UDID_A)
        self.assertEqual(account.name, "Synthetic TW")
        self.assertEqual(account.is_default, 1)
        self.assertIsNone(account.refresh)
        self.assertIsNotNone(account.id)
        self.assertIsNotNone(outcome.default)
        self.assertEqual(outcome.default.id, account.id)

        stored = await self.service.list_accounts(USER)
        self.assertEqual(len(stored), 1)
        self.assertEqual(stored[0].id, account.id)
        self.assertEqual(stored[0].account, GUEST_SHORT)
        self.assertEqual(stored[0].password, UDID_A)
        self.assertIsNone(stored[0].refresh)

        # 缓存直接复用协议层返回的 client，不再登录/探活。
        cached = self.session.cache[(TARGET_INT, Platform.tw_id.value)]
        client = cached.client
        self.assertIsInstance(client, TWClient)
        self.assertEqual(client.udid, UDID_A)
        self.assertEqual(client.viewer_id, TARGET_INT)
        self.assertEqual(client.short_udid, GUEST_SHORT)
        self.assertEqual(client.headers["SID"], md5_salt("target-game-sid"))
        self.assertEqual(client.headers["RES-VER"], "00620027")
        self.assertFalse(client.session_invalid)
        self.assertIs(await self.service.query(account), client)
        self.assertEqual(len(server.calls), 11)
        self.assertEqual(len(self.logins), 1)

        # 之后的 TW 会话复用：同一 udid/viewer/SID 直接继续请求，无新登录。
        reused = await client.load_index()
        self.assertEqual(reused.user_info.viewer_id, TARGET_INT)
        self.assertEqual(len(server.calls), 12)
        reuse_call = server.calls[11]
        self.assertEqual(reuse_call["path"], "/load/index")
        self.assertEqual(reuse_call["headers"]["sid"], md5_salt("target-game-sid"))
        self.assertEqual(reuse_call["headers"]["app-ver"], "6.0.1")
        self.assertEqual(reuse_call["headers"]["res-ver"], "00620027")
        self.assertEqual(
            decrypt_viewer(reuse_call["body"]["viewer_id"], reuse_call["key"], UDID_A),
            TARGET_VIEWER,
        )
        self.assertEqual(len(self.logins), 1)

        # 引继密码 / 其 md5 不落库、不进日志、不进缓存对象。
        db_text = database_text(self.settings.db_path)
        logs = self.logs_text()
        for text in (db_text, logs, repr(account), repr(outcome)):
            self.assertNotIn(PASSWORD, text)
            self.assertNotIn(PASSWORD_HASH, text)
        self.assertIsNone(await self.store.query_refresh(PASSWORD))
        self.assertIsNone(await self.store.query_refresh(TARGET_VIEWER))
        self.assertIsNone(await self.store.query_refresh(UDID_A))

    async def test_wrong_transfer_code_keeps_existing_account_and_cache(self):
        round_one = make_round(UDID_A)
        round_one["responses"][6] = {
            "path": "/account/get_by_transition_code",
            "payload": {"data_headers": {"result_code": 205}, "data": {}},
        }
        server = await self.start_server([round_one])

        seed = await self.store.add_account(
            USER,
            {
                "platform": Platform.tw_id.value,
                "viewer_id": OTHER_INT,
                "account": SHORT_SEED,
                "password": UDID_SEED,
                "name": "旧台服账号",
                "is_default": 1,
            },
        )
        sentinel = SimpleNamespace(viewer_id=OTHER_INT, session_invalid=False)
        self.session.remember(seed, sentinel)

        with self.assertRaises(BindError) as ctx:
            await self.service.bind_by_tw_transition(USER, TARGET_VIEWER, PASSWORD)

        exc = ctx.exception
        message = str(exc)
        self.assertTrue(message.startswith("台服引继绑定失败："))
        self.assertIn("玩家 ID 或引继密码不正确", message)
        self.assertIn("result_code=205", message)
        self.assertNotIn("同一引继码", message)
        self.assertNotIn(PASSWORD, message)
        self.assertNotIn(PASSWORD_HASH, message)
        self.assertIsNone(exc.__cause__)
        self.assertTrue(exc.__suppress_context__)
        trace = "".join(traceback.format_exception(type(exc), exc, exc.__traceback__))
        self.assertNotIn(PASSWORD, trace)
        self.assertEqual(len(server.calls), 7)
        self.assertEqual(len(self.logins), 1)

        # 失败不写库、不改已有记录、不动默认账号与缓存。
        accounts = await self.service.list_accounts(USER)
        self.assertEqual([item.id for item in accounts], [seed.id])
        self.assertEqual(accounts[0].viewer_id, OTHER_INT)
        self.assertEqual(accounts[0].account, SHORT_SEED)
        self.assertEqual(accounts[0].password, UDID_SEED)
        self.assertEqual(accounts[0].name, "旧台服账号")
        self.assertEqual((await self.service.default_account(USER)).id, seed.id)
        self.assertEqual(
            list(self.session.cache.keys()), [(OTHER_INT, Platform.tw_id.value)]
        )
        self.assertIs(
            self.session.cache[(OTHER_INT, Platform.tw_id.value)].client, sentinel
        )

        db_text = database_text(self.settings.db_path)
        logs = self.logs_text()
        for text in (db_text, logs):
            self.assertNotIn(PASSWORD, text)
            self.assertNotIn(PASSWORD_HASH, text)

    async def test_post_chain_viewer_mismatch_writes_nothing_and_prompts_retry(self):
        round_one = make_round(UDID_A, now_viewer=OTHER_INT)
        server = await self.start_server([round_one])

        with self.assertRaises(BindError) as ctx:
            await self.service.bind_by_tw_transition(USER, TARGET_VIEWER, PASSWORD)

        message = str(ctx.exception)
        self.assertIn("引继后账号校验不一致", message)
        self.assertIn("同一引继码", message)
        self.assertEqual(message.count("同一引继码"), 1)
        self.assertNotIn(PASSWORD, message)
        self.assertNotIn(PASSWORD_HASH, message)
        self.assertIsNone(ctx.exception.__cause__)
        self.assertEqual(len(server.calls), 10)
        self.assertEqual(len(self.logins), 1)

        self.assertEqual(await self.service.list_accounts(USER), [])
        self.assertIsNone(await self.service.default_account(USER))
        self.assertEqual(self.session.cache, {})
        self.assertIsNone(await self.store.query_refresh(PASSWORD))

        db_text = database_text(self.settings.db_path)
        logs = self.logs_text()
        for text in (db_text, logs):
            self.assertNotIn(PASSWORD, text)
            self.assertNotIn(PASSWORD_HASH, text)

    async def test_post_chain_load_viewer_mismatch_writes_nothing_and_prompts_retry(self):
        # 第 11 步 /load/index 回包的 data_headers.viewer_id 与目标不一致。
        round_one = make_round(UDID_A, load_viewer=OTHER_INT)
        server = await self.start_server([round_one])

        with self.assertRaises(BindError) as ctx:
            await self.service.bind_by_tw_transition(USER, TARGET_VIEWER, PASSWORD)

        message = str(ctx.exception)
        self.assertIn("引继后账号校验不一致", message)
        self.assertIn("viewer_id 回包不一致", message)
        self.assertIn("同一引继码", message)
        self.assertEqual(message.count("同一引继码"), 1)
        self.assertNotIn(PASSWORD, message)
        self.assertEqual(len(server.calls), 11)
        self.assertEqual(len(self.logins), 1)

        self.assertEqual(await self.service.list_accounts(USER), [])
        self.assertIsNone(await self.service.default_account(USER))
        self.assertEqual(self.session.cache, {})
        self.assertIsNone(await self.store.query_refresh(PASSWORD))
        db_text = database_text(self.settings.db_path)
        logs = self.logs_text()
        for text in (db_text, logs):
            self.assertNotIn(PASSWORD, text)
            self.assertNotIn(PASSWORD_HASH, text)

    async def test_server_error_echoing_password_is_redacted(self):
        # 恶意/异常服务端把明文密码回显在 server_error 里，也不能带进异常与日志。
        round_one = make_round(UDID_A)
        round_one["responses"][6] = {
            "path": "/account/get_by_transition_code",
            "payload": {
                "data_headers": {"result_code": 205},
                "data": {
                    "server_error": {
                        "message": f"引继失败：{PASSWORD} 不正确",
                        "status": 0,
                        "title": "错误",
                    }
                },
            },
        }
        server = await self.start_server([round_one])

        with self.assertRaises(BindError) as ctx:
            await self.service.bind_by_tw_transition(USER, TARGET_VIEWER, PASSWORD)

        exc = ctx.exception
        message = str(exc)
        self.assertNotIn(PASSWORD, message)
        self.assertIn("result_code=205", message)
        trace = "".join(traceback.format_exception(type(exc), exc, exc.__traceback__))
        self.assertNotIn(PASSWORD, trace)
        self.assertEqual(len(server.calls), 7)

        logs = self.logs_text()
        self.assertNotIn(PASSWORD, logs)
        self.assertNotIn(PASSWORD_HASH, logs)
        self.assertEqual(await self.service.list_accounts(USER), [])
        self.assertIsNone(await self.store.query_refresh(PASSWORD))
        db_text = database_text(self.settings.db_path)
        self.assertNotIn(PASSWORD, db_text)
        self.assertNotIn(PASSWORD_HASH, db_text)

    async def test_rebind_updates_row_in_place_and_default_semantics(self):
        rounds = [
            make_round(UDID_A, guest_short="556677889", user_name="账号甲"),
            make_round(UDID_B, guest_short="667788990", user_name="账号甲改"),
            make_round(UDID_C, guest_short="778899001", user_name="账号甲再改"),
            make_round(
                UDID_D,
                target_viewer=VIEWER_B,
                guest_short="889900112",
                user_name="账号乙",
            ),
            make_round(UDID_E, guest_short="990011223", user_name="账号甲最终"),
        ]
        server = await self.start_server(rounds)

        other = await self.store.add_account(
            USER,
            {
                "platform": 1,
                "viewer_id": 555555555,
                "account": "bili-uid",
                "password": "bili-key",
                "name": "B服号",
                "is_default": 1,
            },
        )
        self.assertEqual((await self.service.default_account(USER)).id, other.id)

        # 第 1 次绑定：已有默认账号，所以新台服账号不抢默认。
        first = await self.service.bind_by_tw_transition(USER, TARGET_VIEWER, PASSWORD)
        tw_id = first.account.id
        self.assertEqual(first.account.platform, Platform.tw_id.value)
        self.assertEqual(first.account.viewer_id, TARGET_INT)
        self.assertEqual(first.account.is_default, 0)
        self.assertEqual(first.account.account, "556677889")
        self.assertEqual(first.account.password, UDID_A)
        self.assertEqual(first.account.name, "账号甲")
        self.assertEqual(first.default.id, other.id)
        self.assertEqual(
            {item.id for item in await self.service.list_accounts(USER)},
            {other.id, tw_id},
        )
        self.assertEqual(len(server.calls), 11)
        old_client = self.session.cache[(TARGET_INT, Platform.tw_id.value)].client
        self.assertEqual(old_client.udid, UDID_A)

        # 模拟旧三要素记录上残留的 B 站续期帐密与触发权限设置。
        await self.store.add_account(
            USER, {"id": tw_id, "refresh": "bili-old", "allow_others": 1}
        )
        mid = next(
            item
            for item in await self.service.list_accounts(USER)
            if item.id == tw_id
        )
        self.assertEqual(mid.refresh, "bili-old")
        self.assertEqual(mid.allow_others, 1)

        # 第 2 次绑定（同一 viewer，新三要素）：原地更新，旧三要素被替换，
        # refresh 被清空、allow_others 保留；缓存换成新 client。
        second = await self.service.bind_by_tw_transition(USER, TARGET_VIEWER, PASSWORD)
        self.assertEqual(second.account.id, tw_id)
        self.assertEqual(second.account.account, "667788990")
        self.assertEqual(second.account.password, UDID_B)
        self.assertEqual(second.account.name, "账号甲改")
        self.assertEqual(second.account.is_default, 0)
        self.assertIsNone(second.account.refresh)
        self.assertEqual(second.account.allow_others, 1)
        self.assertEqual(second.default.id, other.id)
        rows = await self.service.list_accounts(USER)
        self.assertEqual(len(rows), 2)
        row = next(item for item in rows if item.id == tw_id)
        self.assertEqual(row.account, "667788990")
        self.assertEqual(row.password, UDID_B)
        self.assertIsNone(row.refresh)
        self.assertEqual(row.allow_others, 1)
        self.assertEqual(len(server.calls), 22)
        new_client = self.session.cache[(TARGET_INT, Platform.tw_id.value)].client
        self.assertIsNot(new_client, old_client)
        self.assertEqual(new_client.udid, UDID_B)
        self.assertEqual(old_client.udid, UDID_A)
        self.assertIs(await self.service.query(row), new_client)
        self.assertEqual(len(server.calls), 22)
        self.assertEqual(len(self.logins), 2)

        # 第 3 次绑定带「默认」：原地更新并成为默认账号。
        third = await self.service.bind_by_tw_transition(
            USER, TARGET_VIEWER, PASSWORD, want_default=True
        )
        self.assertEqual(third.account.id, tw_id)
        self.assertEqual(third.account.is_default, 1)
        self.assertEqual(third.account.account, "778899001")
        self.assertEqual(third.account.password, UDID_C)
        self.assertEqual(third.account.name, "账号甲再改")
        self.assertEqual(third.default.id, tw_id)
        self.assertEqual((await self.service.default_account(USER)).id, tw_id)
        other_row = next(
            item
            for item in await self.service.list_accounts(USER)
            if item.id == other.id
        )
        self.assertEqual(other_row.is_default, 0)
        self.assertEqual(len(await self.service.list_accounts(USER)), 2)
        self.assertEqual(len(server.calls), 33)

        # 第 4 次绑定另一个台服 viewer（无默认标记）：不顶掉现有默认账号。
        fourth = await self.service.bind_by_tw_transition(USER, VIEWER_B, PASSWORD)
        self.assertEqual(fourth.account.is_default, 0)
        self.assertEqual(fourth.account.viewer_id, VIEWER_B_INT)
        self.assertEqual(fourth.account.account, "889900112")
        self.assertEqual(fourth.account.password, UDID_D)
        self.assertEqual(fourth.account.name, "账号乙")
        self.assertNotEqual(fourth.account.id, tw_id)
        self.assertEqual(fourth.default.id, tw_id)
        self.assertEqual((await self.service.default_account(USER)).id, tw_id)
        self.assertEqual(len(await self.service.list_accounts(USER)), 3)
        self.assertEqual(len(server.calls), 44)
        self.assertEqual(
            self.logins,
            [(TARGET_VIEWER, PASSWORD)] * 3 + [(VIEWER_B, PASSWORD)],
        )
        self.assertEqual(
            self.session.cache[(VIEWER_B_INT, Platform.tw_id.value)].client.udid,
            UDID_D,
        )

        # 第 5 次绑定：重绑当前默认的台服账号但不带「默认」——仍保持默认。
        fifth = await self.service.bind_by_tw_transition(USER, TARGET_VIEWER, PASSWORD)
        self.assertEqual(fifth.account.id, tw_id)
        self.assertEqual(fifth.account.is_default, 1)
        self.assertEqual(fifth.account.account, "990011223")
        self.assertEqual(fifth.account.password, UDID_E)
        self.assertEqual(fifth.account.name, "账号甲最终")
        self.assertEqual(fifth.default.id, tw_id)
        self.assertEqual((await self.service.default_account(USER)).id, tw_id)
        self.assertEqual(len(await self.service.list_accounts(USER)), 3)
        self.assertEqual(len(server.calls), 55)
        self.assertEqual(
            self.logins,
            [(TARGET_VIEWER, PASSWORD)] * 3
            + [(VIEWER_B, PASSWORD)]
            + [(TARGET_VIEWER, PASSWORD)],
        )
        self.assertEqual(
            self.session.cache[(TARGET_INT, Platform.tw_id.value)].client.udid,
            UDID_E,
        )

        db_text = database_text(self.settings.db_path)
        logs = self.logs_text()
        for text in (db_text, logs):
            self.assertNotIn(PASSWORD, text)
            self.assertNotIn(PASSWORD_HASH, text)
        self.assertIsNone(await self.store.query_refresh(PASSWORD))


class TwClientIsolationTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        config = get_config()
        self._saved_config = (config.data_dir, config.version, config.tw_version)
        configure(tw_version=DEFAULT_TW_VERSION)

    def tearDown(self):
        config = get_config()
        config.data_dir, config.version, config.tw_version = self._saved_config

    def test_tw_versions_are_isolated_from_cn_version_and_version_file(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            version_file = Path(tmpdir, "version.txt")
            version_file.write_text("77.7.7", encoding="utf-8")
            configure(data_dir=tmpdir, tw_version=DEFAULT_TW_VERSION)
            self.assertEqual(get_config().version, "77.7.7")
            self.assertEqual(get_config().tw_version, "6.0.1")

            client = TWClient(GUEST_SHORT, UDID_A, TARGET_INT)
            self.assertEqual(client.headers["APP-VER"], "6.0.1")
            self.assertEqual(client.headers["X-Unity-Version"], "6000.0.75f1")
            self.assertTrue(
                client.headers["User-Agent"].startswith("UnityPlayer/6000.0.75f1 ")
            )
            self.assertEqual(client.headers["RES-VER"], "00620027")

            # 国服 version 变化不影响台服 APP-VER。
            configure(version="88.8.8")
            self.assertEqual(get_config().version, "88.8.8")
            self.assertEqual(
                TWClient(GUEST_SHORT, UDID_A, TARGET_INT).headers["APP-VER"],
                "6.0.1",
            )

            # 台服 tw_version 独立生效，也不反向影响国服 version。
            configure(tw_version="7.7.7")
            self.assertEqual(
                TWClient(GUEST_SHORT, UDID_A, TARGET_INT).headers["APP-VER"],
                "7.7.7",
            )
            self.assertEqual(get_config().version, "88.8.8")
            configure(version="99.9.9")
            self.assertEqual(
                TWClient(GUEST_SHORT, UDID_A, TARGET_INT).headers["APP-VER"],
                "7.7.7",
            )
            self.assertEqual(get_config().tw_version, "7.7.7")
            # 台服不读写国服 version.txt。
            self.assertEqual(version_file.read_text(encoding="utf-8"), "77.7.7")

    async def test_shared_tw_http_client_uses_tls_verification(self):
        original = apiclient._tw_http_client
        apiclient._tw_http_client = None
        try:
            client = apiclient.get_tw_http_client()
            context = client._transport._pool._ssl_context
            self.assertEqual(context.verify_mode, ssl.CERT_REQUIRED)
            self.assertTrue(context.check_hostname)
        finally:
            created = apiclient._tw_http_client
            if created is not None and created is not original:
                await created.aclose()
            apiclient._tw_http_client = original

    async def test_old_three_element_direct_login_still_works(self):
        server = ScriptedTwServer(
            [
                {
                    "udid": UDID_SEED,
                    "responses": [
                        {
                            "path": "/check/check_agreement",
                            "payload": {
                                "data_headers": {
                                    "result_code": 1,
                                    "sid": "direct-sid-1",
                                },
                                "data": {},
                            },
                        },
                        {
                            "path": "/check/game_start",
                            "payload": {
                                "data_headers": {
                                    "result_code": 1,
                                    "sid": "direct-sid-2",
                                },
                                "data": {"now_tutorial": 1},
                            },
                        },
                    ],
                }
            ]
        )
        async with httpx.AsyncClient(
            transport=httpx.MockTransport(server)
        ) as http_client:
            client = TWClient(
                SHORT_SEED, UDID_SEED, TARGET_INT, http_client=http_client
            )
            self.assertEqual(client.headers["APP-VER"], "6.0.1")
            await client.login()

        self.assertEqual(
            [call["path"] for call in server.calls],
            ["/check/check_agreement", "/check/game_start"],
        )
        first, second = server.calls
        hyphen = hyphenate(UDID_SEED)
        self.assertEqual(first["headers"]["sid"], md5_salt(f"{TARGET_INT}{hyphen}"))
        self.assertEqual(second["headers"]["sid"], md5_salt("direct-sid-1"))
        for call in (first, second):
            # 三要素直登不带匿名 UDID 头，PARAM 末尾是当前 viewer。
            self.assertNotIn("udid", call["headers"])
            self.assertEqual(
                decrypt_viewer(call["body"]["viewer_id"], call["key"], UDID_SEED),
                TARGET_VIEWER,
            )
            self.assertEqual(call["body"]["tw_server_id"], "1")
            self.assertEqual(call["headers"]["app-ver"], "6.0.1")
            self.assertEqual(
                call["headers"]["param"],
                expected_param(hyphen, call["path"], call["raw"], TARGET_VIEWER),
            )
        assert_encoded_identifier(self, first["headers"]["short-udid"], SHORT_SEED)
        self.assertEqual(client.headers["SID"], md5_salt("direct-sid-2"))
        self.assertEqual(client.short_udid, SHORT_SEED)
        self.assertEqual(client.viewer_id, TARGET_INT)


if __name__ == "__main__":
    unittest.main()
