"""台服「玩家 ID + 引继密码」11 步引继登录的离线测试。

全部使用合成数据与 ``httpx.MockTransport`` 替身，不访问网络、不使用真实凭据。
服务端替身会按真实协议解密请求（AES-CBC + msgpack），因此测试直接校验
PARAM / SID / SHORT-UDID / UDID / RES-VER / 请求体字段，而不是只数调用次数。
"""

import base64
import dataclasses
import hashlib
import inspect
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import httpx
import msgpack
from Crypto.Cipher import AES
from Crypto.Util.Padding import pad, unpad

from pcr_client import (
    ApiException,
    DetailHttpError,
    MaintenanceError,
    TWClient,
    TWLoginCredentials,
    TWLoginResult,
    configure,
    get_config,
    login_tw_with_transition_code,
)
from pcr_client.errors import SessionExpiredError

SALT = "r!I@nt8e5i="
NEW_UDID_HYPHEN = "aaaaaaaa-bbbb-4ccc-8ddd-eeeeeeeeeeee"
NEW_UDID_COMPACT = NEW_UDID_HYPHEN.replace("-", "")
DIRECT_UDID_COMPACT = "00112233445566778899aabbccddeeff"
DIRECT_UDID_HYPHEN = "00112233-4455-6677-8899-aabbccddeeff"
TARGET_VIEWER = "1122334455"
TARGET_INT = 1122334455
GUEST_VIEWER = 123456789
GUEST_SHORT = "987654321"
TRANSFER_PASSWORD = "Synthetic-Transfer-Pass-9f3a"
CHAIN_HINT = "引继可能已完成，请用同一引继码重试"


def md5_salt(text: str) -> str:
    return hashlib.md5((text + SALT).encode("utf-8")).hexdigest()


def iv_for(udid_compact: str) -> bytes:
    return udid_compact.replace("-", "")[:16].encode("ascii")


def expected_param(
    udid_hyphen: str, path: str, raw: bytes, viewer_part: str
) -> str:
    return hashlib.sha1(
        (
            udid_hyphen
            + path
            + base64.b64encode(raw).decode("ascii")
            + viewer_part
        ).encode("utf-8")
    ).hexdigest()


def decrypt_viewer_id(encrypted: str, key: bytes, udid_compact: str) -> str:
    raw = base64.b64decode(encrypted)
    plain = unpad(
        AES.new(raw[-32:], AES.MODE_CBC, iv_for(udid_compact)).decrypt(raw[:-32]),
        16,
    )
    return plain.decode("utf-8")


def assert_encoded_identifier(
    test: unittest.TestCase, encoded: str, value: str
) -> None:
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


def build_responses(
    *,
    target_viewer: str = TARGET_VIEWER,
    guest_viewer: int = GUEST_VIEWER,
    guest_short: str = GUEST_SHORT,
    signup_required_res_ver: str | None = "00620027",
    now_viewer=None,
    load_viewer=None,
):
    """11 步默认成功响应（第 1 步的协议版本值故意非默认，便于校验透传）。"""
    target_int = int(target_viewer)
    guest_int = int(guest_viewer)
    short_int = int(guest_short)
    signup_headers = {
        "result_code": 1,
        "viewer_id": guest_int,
        "short_udid": short_int,
        "sid": "guest-signup-sid",
    }
    if signup_required_res_ver is not None:
        signup_headers["required_res_ver"] = signup_required_res_ver
    return [
        {
            "path": "/tool/check_agreement",
            "payload": {
                "data_headers": {"result_code": 1},
                "data": {"agreement_ver": 1111, "policy_ver": 2222},
            },
        },
        {
            "path": "/tool/signup",
            "payload": {"data_headers": signup_headers, "data": {}},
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
            "payload": {
                "data_headers": {"result_code": 1, "sid": ""},
                "data": {},
            },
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
            "payload": {
                "data_headers": {"result_code": 1, "sid": ""},
                "data": {},
            },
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
            "payload": {
                "data_headers": {"result_code": 1, "sid": ""},
                "data": {},
            },
        },
        {
            "path": "/check/game_start",
            "payload": {
                "data_headers": {"result_code": 1, "sid": "target-game-sid"},
                "data": {
                    "now_viewer_id": target_int if now_viewer is None else now_viewer
                },
            },
        },
        {
            "path": "/load/index",
            "payload": {
                "data_headers": {
                    "result_code": 1,
                    "viewer_id": target_int if load_viewer is None else load_viewer,
                    "short_udid": short_int,
                    "sid": "",
                    "required_res_ver": "00620027",
                },
                "data": {
                    "user_info": {
                        "viewer_id": target_int,
                        "user_name": "Synthetic Player",
                        "team_level": 379,
                    }
                },
            },
        },
    ]


class ScriptedTwServer:
    """按脚本回包并记录解密后的请求；响应使用该次请求的 key 加密。"""

    def __init__(self, responses, *, udid_compact: str = NEW_UDID_COMPACT):
        self.responses = list(responses)
        self.udid = udid_compact
        self.calls = []

    def __call__(self, request: httpx.Request) -> httpx.Response:
        index = len(self.calls)
        if index >= len(self.responses):
            raise AssertionError(
                f"unexpected extra request {index + 1}: {request.url}"
            )
        spec = self.responses[index]
        path = request.url.path
        if path != spec["path"]:
            raise AssertionError(
                f"step {index + 1}: expected {spec['path']}, got {path}"
            )
        body = request.content
        key = body[-32:]
        iv = iv_for(self.udid)
        plain = unpad(
            AES.new(key, AES.MODE_CBC, iv).decrypt(body[:-32]),
            16,
        )
        payload = msgpack.unpackb(plain, raw=False, strict_map_key=False)
        record = {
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
        self.calls.append(record)
        result = spec["payload"]
        packed = msgpack.packb(result, use_bin_type=False)
        encrypted = AES.new(key, AES.MODE_CBC, iv).encrypt(pad(packed, 16)) + key
        return httpx.Response(
            spec.get("status", 200),
            content=base64.b64encode(encrypted),
        )


async def run_login(
    responses,
    *,
    viewer_id=TARGET_VIEWER,
    password=TRANSFER_PASSWORD,
    udid_factory=lambda: NEW_UDID_HYPHEN,
    server_id=None,
    udid_compact: str = NEW_UDID_COMPACT,
):
    server = ScriptedTwServer(responses, udid_compact=udid_compact)
    async with httpx.AsyncClient(
        transport=httpx.MockTransport(server)
    ) as http_client:
        result = await login_tw_with_transition_code(
            viewer_id,
            password,
            server_id=server_id,
            udid_factory=udid_factory,
            http_client=http_client,
        )
    return server, result


class TransitionLoginSuccessTests(unittest.IsolatedAsyncioTestCase):
    async def test_eleven_step_sequence_fields_sid_and_session_updates(self):
        server, result = await run_login(
            build_responses(),
            # 大写 + 连字符的 udid 也要归一化成 32 位小写 hex
            udid_factory=lambda: NEW_UDID_HYPHEN.upper(),
        )
        self.assertIsInstance(result, TWLoginResult)
        calls = server.calls
        self.assertEqual(
            [call["path"] for call in calls],
            [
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
            ],
        )
        self.assertEqual(len(calls), 11)
        for call in calls:
            self.assertEqual(call["method"], "POST")
            self.assertEqual(call["scheme"], "https")
            self.assertEqual(call["host"], "api-pc.so-net.tw")
            self.assertEqual(call["body"]["tw_server_id"], "1")
            self.assertEqual(call["headers"]["app-ver"], "6.0.1")
            self.assertEqual(call["headers"]["x-unity-version"], "6000.0.75f1")
            self.assertTrue(
                call["headers"]["user-agent"].startswith(
                    "UnityPlayer/6000.0.75f1 "
                )
            )

        # RES-VER：游客注册 00620001 → signup 回包切到 00620027 → 新会话固定 00620027
        self.assertEqual(
            [call["headers"]["res-ver"] for call in calls],
            [
                "00620001",
                "00620001",
                "00620027",
                "00620027",
                "00620027",
                "00620027",
                "00620027",
                "00620027",
                "00620027",
                "00620027",
                "00620027",
            ],
        )

        initial_guest_sid = md5_salt("0" + NEW_UDID_HYPHEN)
        fresh_guest_sid = md5_salt(str(GUEST_VIEWER) + NEW_UDID_HYPHEN)
        fresh_target_sid = md5_salt(str(TARGET_INT) + NEW_UDID_HYPHEN)
        target_rolled_sid = md5_salt("target-game-sid")
        self.assertEqual(
            [call["headers"]["sid"] for call in calls],
            [
                initial_guest_sid,  # 1 匿名初始 SID：viewer=0
                initial_guest_sid,  # 2 signup 前仍是初始 SID
                md5_salt("guest-signup-sid"),  # 3 signup 回包滚 SID
                md5_salt("guest-game-sid"),  # 4 game_start 回包继续滚
                fresh_guest_sid,  # 5 游客新会话：SID 重置
                fresh_guest_sid,  # 6
                fresh_guest_sid,  # 7
                fresh_guest_sid,  # 8
                fresh_target_sid,  # 9 目标新会话：SID 重置（丢弃 chain-sid 滚动）
                fresh_target_sid,  # 10 目标 game_start 请求仍用初始 SID
                target_rolled_sid,  # 11 收到 game_start 回包 sid 后滚动
            ],
        )

        # 匿名 /tool/*：PARAM 末尾 viewer 段为空串，并带 UDID 头；其余步骤不带。
        expected_viewer_parts = (
            ["", ""]
            + [str(GUEST_VIEWER)] * 6
            + [str(TARGET_INT)] * 3
        )
        self.assertEqual(len(expected_viewer_parts), 11)
        for index, call in enumerate(calls):
            viewer_part = expected_viewer_parts[index]
            self.assertEqual(
                call["headers"]["param"],
                expected_param(
                    NEW_UDID_HYPHEN,
                    call["path"],
                    call["raw"],
                    viewer_part,
                ),
            )
        for i in (0, 1):
            self.assertIn("udid", calls[i]["headers"])
            assert_encoded_identifier(
                self, calls[i]["headers"]["udid"], NEW_UDID_HYPHEN
            )
        for i in range(2, 11):
            self.assertNotIn("udid", calls[i]["headers"])

        # SHORT-UDID：匿名阶段是 0；signup 后换成游客短 UDID（含目标新会话）。
        for i, call in enumerate(calls):
            short_value = "0" if i < 2 else GUEST_SHORT
            assert_encoded_identifier(
                self, call["headers"]["short-udid"], short_value
            )

        # 请求体：viewer_id 是加密后的当前 viewer（匿名时是 "0"）。
        expected_body_viewers = (
            ["0", "0"]
            + [str(GUEST_VIEWER)] * 6
            + [str(TARGET_INT)] * 3
        )
        for i, call in enumerate(calls):
            self.assertEqual(
                decrypt_viewer_id(
                    call["body"]["viewer_id"], call["key"], NEW_UDID_COMPACT
                ),
                expected_body_viewers[i],
            )

        # 字段与取值
        self.assertEqual(
            set(calls[0]["body"]), {"viewer_id", "tw_server_id"}
        )
        self.assertEqual(
            set(calls[1]["body"]),
            {"viewer_id", "tw_server_id", "carrier", "agreement_ver", "policy_ver"},
        )
        self.assertEqual(calls[1]["body"]["carrier"], "HUAWEI")
        self.assertEqual(calls[1]["body"]["agreement_ver"], 1111)
        self.assertEqual(calls[1]["body"]["policy_ver"], 2222)
        for index in (2, 4, 5, 8, 9):
            self.assertEqual(
                set(calls[index]["body"]), {"viewer_id", "tw_server_id"}
            )
        for index in (3, 10):
            self.assertEqual(
                set(calls[index]["body"]),
                {"viewer_id", "tw_server_id", "carrier"},
            )
            self.assertEqual(calls[index]["body"]["carrier"], "Android")
        expected_password_hash = hashlib.md5(
            (TRANSFER_PASSWORD + SALT).encode("utf-8")
        ).hexdigest()
        for index in (6, 7):
            self.assertEqual(
                calls[index]["body"]["input_viewer_id"], TARGET_INT
            )
            self.assertIsInstance(
                calls[index]["body"]["input_viewer_id"], int
            )
            self.assertEqual(
                calls[index]["body"]["password"], expected_password_hash
            )
            self.assertNotIn(
                TRANSFER_PASSWORD.encode("utf-8"), calls[index]["raw"]
            )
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
        self.assertEqual(calls[7]["body"]["connect_type"], 4)
        self.assertIsInstance(calls[7]["body"]["connect_type"], int)

        # 游客注册匿名阶段 viewer/short=0；signup 后回包更新 viewer/short。
        self.assertEqual(calls[1]["headers"]["short-udid"][:4], "0001")
        self.assertEqual(calls[2]["headers"]["short-udid"][:4], "0009")

        # 整个流程（含目标新会话）DEVICE-ID 保持不变，最终 client 也携带它。
        device_ids = {call["headers"]["device-id"] for call in calls}
        self.assertEqual(len(device_ids), 1)
        expected_device_id = hashlib.md5(
            f"{NEW_UDID_COMPACT}:0:0".encode("utf-8")
        ).hexdigest()
        self.assertEqual(device_ids, {expected_device_id})
        self.assertEqual(result.client.headers["DEVICE-ID"], expected_device_id)

        # 返回结果：新三要素、目标资料、已完成目标 load_index 的可用会话。
        self.assertEqual(
            result.credentials,
            TWLoginCredentials(
                udid=NEW_UDID_COMPACT,
                short_udid=GUEST_SHORT,
                viewer_id=TARGET_INT,
            ),
        )
        self.assertEqual(result.index.user_info.viewer_id, TARGET_INT)
        self.assertEqual(result.index.user_info.user_name, "Synthetic Player")
        self.assertEqual(result.index.user_info.team_level, 379)
        self.assertEqual(result.client.udid, NEW_UDID_COMPACT)
        self.assertEqual(result.client.viewer_id, TARGET_INT)
        self.assertEqual(result.client.short_udid, GUEST_SHORT)
        self.assertEqual(
            result.client.headers["SID"], md5_salt("target-game-sid")
        )
        self.assertEqual(result.client.headers["RES-VER"], "00620027")
        self.assertEqual(result.client.platform, "1")
        self.assertFalse(result.client.session_invalid)
        # 密码不在返回对象里
        self.assertNotIn(TRANSFER_PASSWORD, repr(result))
        self.assertNotIn(TRANSFER_PASSWORD, repr(vars(result.client)))
        self.assertNotIn(TRANSFER_PASSWORD, repr(result.credentials))

    async def test_signup_required_res_ver_updates_guest_res_ver(self):
        # signup 回包不带 required_res_ver 时，guest 的 3/4 步沿用 00620001；
        # 第 5 步新会话固定重置为 00620027。
        server, result = await run_login(
            build_responses(signup_required_res_ver=None)
        )
        self.assertEqual(
            [call["headers"]["res-ver"] for call in server.calls],
            [
                "00620001",
                "00620001",
                "00620001",
                "00620001",
                "00620027",
                "00620027",
                "00620027",
                "00620027",
                "00620027",
                "00620027",
                "00620027",
            ],
        )
        self.assertEqual(result.client.headers["RES-VER"], "00620027")

    async def test_agreement_ver_and_policy_ver_default_to_1004_2002(self):
        responses = build_responses()
        responses[0]["payload"]["data"] = {}
        server, _ = await run_login(responses)
        self.assertEqual(server.calls[1]["body"]["agreement_ver"], 1004)
        self.assertEqual(server.calls[1]["body"]["policy_ver"], 2002)

    async def test_returned_client_can_call_load_index_on_target_session(self):
        responses = build_responses()
        responses.append(
            {
                "path": "/load/index",
                "payload": {
                    "data_headers": {
                        "result_code": 1,
                        "viewer_id": TARGET_INT,
                        "short_udid": int(GUEST_SHORT),
                        "sid": "",
                    },
                    "data": {
                        "user_info": {
                            "viewer_id": TARGET_INT,
                            "user_name": "Synthetic Player",
                            "team_level": 379,
                        }
                    },
                },
            }
        )
        server = ScriptedTwServer(responses)
        async with httpx.AsyncClient(
            transport=httpx.MockTransport(server)
        ) as http_client:
            result = await login_tw_with_transition_code(
                TARGET_VIEWER,
                TRANSFER_PASSWORD,
                udid_factory=lambda: NEW_UDID_HYPHEN,
                http_client=http_client,
            )
            index = await result.client.load_index()
        self.assertEqual(len(server.calls), 12)
        call = server.calls[11]
        self.assertEqual(call["path"], "/load/index")
        self.assertEqual(
            decrypt_viewer_id(
                call["body"]["viewer_id"], call["key"], NEW_UDID_COMPACT
            ),
            str(TARGET_INT),
        )
        self.assertEqual(call["body"]["tw_server_id"], "1")
        self.assertEqual(
            call["headers"]["sid"], md5_salt("target-game-sid")
        )
        self.assertEqual(call["headers"]["res-ver"], "00620027")
        self.assertEqual(
            call["headers"]["param"],
            expected_param(
                NEW_UDID_HYPHEN, "/load/index", call["raw"], str(TARGET_INT)
            ),
        )
        self.assertNotIn("udid", call["headers"])
        self.assertEqual(index.user_info.viewer_id, TARGET_INT)

    async def test_compact_udid_factory_and_int_viewer_id_are_accepted(self):
        server, result = await run_login(
            build_responses(),
            viewer_id=TARGET_INT,
            udid_factory=lambda: NEW_UDID_COMPACT,
        )
        self.assertEqual(len(server.calls), 11)
        self.assertEqual(result.credentials.udid, NEW_UDID_COMPACT)
        self.assertEqual(result.credentials.viewer_id, TARGET_INT)
        self.assertEqual(result.credentials.short_udid, GUEST_SHORT)
        self.assertEqual(
            server.calls[0]["headers"]["sid"],
            md5_salt("0" + NEW_UDID_HYPHEN),
        )


class TransitionLoginServerTests(unittest.IsolatedAsyncioTestCase):
    async def test_default_server_id_comes_from_viewer_first_digit(self):
        target = "2233445566"
        server, result = await run_login(
            build_responses(target_viewer=target),
            viewer_id=target,
        )
        self.assertEqual(len(server.calls), 11)
        self.assertTrue(
            all(call["host"] == "api5-pc.so-net.tw" for call in server.calls)
        )
        self.assertTrue(
            all(call["body"]["tw_server_id"] == "2" for call in server.calls)
        )
        self.assertEqual(result.credentials.viewer_id, int(target))
        self.assertEqual(result.client.platform, "2")

    async def test_explicit_server_id_overrides_viewer_first_digit(self):
        target = "1122334455"
        server, result = await run_login(
            build_responses(target_viewer=target),
            viewer_id=target,
            server_id=2,
        )
        self.assertEqual(len(server.calls), 11)
        self.assertTrue(
            all(call["host"] == "api5-pc.so-net.tw" for call in server.calls)
        )
        self.assertTrue(
            all(call["body"]["tw_server_id"] == "2" for call in server.calls)
        )
        self.assertEqual(result.client.platform, "2")

    async def test_explicit_server_id_allows_other_viewer_prefix(self):
        # 首位 5 不会推断成合法服务器，但显式给出 server_id=1 时应正常登录。
        target = "5123456789"
        server, result = await run_login(
            build_responses(target_viewer=target),
            viewer_id=target,
            server_id=1,
        )
        self.assertEqual(len(server.calls), 11)
        self.assertTrue(
            all(call["host"] == "api-pc.so-net.tw" for call in server.calls)
        )
        self.assertTrue(
            all(call["body"]["tw_server_id"] == "1" for call in server.calls)
        )
        self.assertEqual(result.credentials.viewer_id, int(target))


class TransitionLoginValidationTests(unittest.IsolatedAsyncioTestCase):
    async def test_invalid_arguments_fail_before_any_request(self):
        requests = []

        async def handler(request):
            requests.append(request)
            raise AssertionError("校验失败时不应发起任何请求")

        cases = [
            ("12345", TRANSFER_PASSWORD, None),
            ("1234567890123", TRANSFER_PASSWORD, None),
            ("abcdef", TRANSFER_PASSWORD, None),
            ("-123456", TRANSFER_PASSWORD, None),
            ("", TRANSFER_PASSWORD, None),
            (0, TRANSFER_PASSWORD, None),
            (-123456, TRANSFER_PASSWORD, None),
            (True, TRANSFER_PASSWORD, None),
            (12345.0, TRANSFER_PASSWORD, None),
            (TARGET_VIEWER, "", None),
            (TARGET_VIEWER, "x" * 513, None),
            (TARGET_VIEWER, None, None),
            (TARGET_VIEWER, 123456, None),
            (TARGET_VIEWER, TRANSFER_PASSWORD, 0),
            (TARGET_VIEWER, TRANSFER_PASSWORD, 5),
            (TARGET_VIEWER, TRANSFER_PASSWORD, True),
            ("5123456789", TRANSFER_PASSWORD, None),  # 默认推断出 server_id=5
        ]
        async with httpx.AsyncClient(
            transport=httpx.MockTransport(handler)
        ) as http_client:
            for viewer, password, server_id in cases:
                with self.subTest(viewer=viewer, server_id=server_id):
                    with self.assertRaises(ValueError):
                        await login_tw_with_transition_code(
                            viewer,
                            password,
                            server_id=server_id,
                            udid_factory=lambda: NEW_UDID_HYPHEN,
                            http_client=http_client,
                        )
        self.assertEqual(requests, [])

    async def test_invalid_udid_factory_fails_before_any_request(self):
        requests = []

        async def handler(request):
            requests.append(request)
            raise AssertionError("udid 非法时不应发起任何请求")

        async with httpx.AsyncClient(
            transport=httpx.MockTransport(handler)
        ) as http_client:
            for factory in (
                lambda: "not-a-uuid",
                lambda: "",
                lambda: None,
                lambda: "a" * 31,
            ):
                with self.subTest(factory=factory):
                    with self.assertRaises(ValueError):
                        await login_tw_with_transition_code(
                            TARGET_VIEWER,
                            TRANSFER_PASSWORD,
                            udid_factory=factory,
                            http_client=http_client,
                        )
        self.assertEqual(requests, [])

    async def test_validation_error_does_not_echo_password(self):
        too_long = "Synthetic-Secret-" + "x" * 513
        with self.assertRaises(ValueError) as ctx:
            await login_tw_with_transition_code(
                TARGET_VIEWER, too_long
            )
        self.assertNotIn(too_long, str(ctx.exception))
        self.assertNotIn("Synthetic-Secret-", str(ctx.exception))
        self.assertFalse(ctx.exception.chain_submitted)


class TransitionLoginFailureTests(unittest.IsolatedAsyncioTestCase):
    async def test_wrong_transition_code_reports_readable_error_without_leaking_password(
        self,
    ):
        responses = build_responses()
        responses[6] = {
            "path": "/account/get_by_transition_code",
            "payload": {
                "data_headers": {"result_code": 205},
                "data": {
                    "server_error": {
                        "status": 205,
                        "message": (
                            "transition code rejected, password="
                            + TRANSFER_PASSWORD
                        ),
                    }
                },
            },
        }
        server = ScriptedTwServer(responses)
        with patch("pcr_client.apiclient.logger") as log:
            async with httpx.AsyncClient(
                transport=httpx.MockTransport(server)
            ) as http_client:
                with self.assertRaises(ApiException) as ctx:
                    await login_tw_with_transition_code(
                        TARGET_VIEWER,
                        TRANSFER_PASSWORD,
                        udid_factory=lambda: NEW_UDID_HYPHEN,
                        http_client=http_client,
                    )
        exc = ctx.exception
        self.assertNotIsInstance(exc, SessionExpiredError)
        self.assertNotIsInstance(exc, MaintenanceError)
        self.assertIsInstance(exc, ApiException)
        self.assertEqual(exc.result_code, 205)
        self.assertIn("玩家 ID 或引继密码不正确，或账号状态异常", str(exc))
        self.assertIn("result_code=205", str(exc))
        self.assertNotIn(TRANSFER_PASSWORD, str(exc))
        self.assertNotIn(TRANSFER_PASSWORD, repr(exc))
        self.assertFalse(exc.chain_submitted)
        self.assertEqual(len(server.calls), 7)
        self.assertEqual(
            server.calls[6]["body"]["password"],
            hashlib.md5(
                (TRANSFER_PASSWORD + SALT).encode("utf-8")
            ).hexdigest(),
        )
        self.assertNotIn(
            TRANSFER_PASSWORD.encode("utf-8"), server.calls[6]["raw"]
        )
        for log_call in log.mock_calls:
            self.assertNotIn(TRANSFER_PASSWORD, repr(log_call))

    async def test_208_maps_to_readable_retry_hint(self):
        responses = build_responses()
        responses[6] = {
            "path": "/account/get_by_transition_code",
            "payload": {
                "data_headers": {"result_code": 208},
                "data": {
                    "server_error": {
                        "status": 208,
                        "message": "transition too fast",
                    }
                },
            },
        }
        server = ScriptedTwServer(responses)
        with self.assertRaises(ApiException) as ctx:
            async with httpx.AsyncClient(
                transport=httpx.MockTransport(server)
            ) as http_client:
                await login_tw_with_transition_code(
                    TARGET_VIEWER,
                    TRANSFER_PASSWORD,
                    udid_factory=lambda: NEW_UDID_HYPHEN,
                    http_client=http_client,
                )
        message = str(ctx.exception)
        self.assertIn("result_code=208", message)
        self.assertIn("重试", message)
        self.assertIn("同一引继码", message)
        self.assertFalse(ctx.exception.chain_submitted)
        self.assertNotIn(CHAIN_HINT, message)
        self.assertEqual(len(server.calls), 7)

    async def test_208_on_chain_is_marked_as_submitted_with_retry_hint(self):
        responses = build_responses()
        responses[7] = {
            "path": "/account/chain_by_transition_code",
            "payload": {
                "data_headers": {"result_code": 208},
                "data": {
                    "server_error": {
                        "status": 208,
                        "message": "transition too fast",
                    }
                },
            },
        }
        server = ScriptedTwServer(responses)
        with self.assertRaises(ApiException) as ctx:
            async with httpx.AsyncClient(
                transport=httpx.MockTransport(server)
            ) as http_client:
                await login_tw_with_transition_code(
                    TARGET_VIEWER,
                    TRANSFER_PASSWORD,
                    udid_factory=lambda: NEW_UDID_HYPHEN,
                    http_client=http_client,
                )
        message = str(ctx.exception)
        self.assertIn("result_code=208", message)
        self.assertIn("重试", message)
        self.assertIn(CHAIN_HINT, message)
        self.assertTrue(ctx.exception.chain_submitted)
        self.assertEqual(len(server.calls), 8)

    async def test_target_game_start_mismatch_fails_with_chain_hint(self):
        responses = build_responses(now_viewer="999999999")
        server = ScriptedTwServer(responses)
        with self.assertRaises(ApiException) as ctx:
            async with httpx.AsyncClient(
                transport=httpx.MockTransport(server)
            ) as http_client:
                await login_tw_with_transition_code(
                    TARGET_VIEWER,
                    TRANSFER_PASSWORD,
                    udid_factory=lambda: NEW_UDID_HYPHEN,
                    http_client=http_client,
                )
        message = str(ctx.exception)
        self.assertIn("引继后账号校验不一致", message)
        self.assertIn(CHAIN_HINT, message)
        self.assertTrue(ctx.exception.chain_submitted)
        self.assertEqual(len(server.calls), 10)

    async def test_target_load_index_viewer_mismatch_fails_with_chain_hint(self):
        responses = build_responses(load_viewer="999999999")
        server = ScriptedTwServer(responses)
        with self.assertRaises(ApiException) as ctx:
            async with httpx.AsyncClient(
                transport=httpx.MockTransport(server)
            ) as http_client:
                await login_tw_with_transition_code(
                    TARGET_VIEWER,
                    TRANSFER_PASSWORD,
                    udid_factory=lambda: NEW_UDID_HYPHEN,
                    http_client=http_client,
                )
        message = str(ctx.exception)
        self.assertIn("引继后账号校验不一致", message)
        self.assertIn(CHAIN_HINT, message)
        self.assertTrue(ctx.exception.chain_submitted)
        self.assertEqual(len(server.calls), 11)

    async def test_target_profile_viewer_mismatch_fails_with_chain_hint(self):
        responses = build_responses()
        responses[10]["payload"]["data"]["user_info"]["viewer_id"] = 999999999
        server = ScriptedTwServer(responses)
        with self.assertRaises(ApiException) as ctx:
            async with httpx.AsyncClient(
                transport=httpx.MockTransport(server)
            ) as http_client:
                await login_tw_with_transition_code(
                    TARGET_VIEWER,
                    TRANSFER_PASSWORD,
                    udid_factory=lambda: NEW_UDID_HYPHEN,
                    http_client=http_client,
                )
        message = str(ctx.exception)
        self.assertIn("user_info.viewer_id 与目标玩家 ID 不一致", message)
        self.assertIn(CHAIN_HINT, message)
        self.assertTrue(ctx.exception.chain_submitted)
        self.assertEqual(len(server.calls), 11)

    async def test_target_load_index_business_failure_has_chain_hint(self):
        responses = build_responses()
        responses[10] = {
            "path": "/load/index",
            "payload": {
                "data_headers": {"result_code": 501},
                "data": {
                    "server_error": {"status": 501, "message": "udid mismatch"}
                },
            },
        }
        server = ScriptedTwServer(responses)
        with self.assertRaises(ApiException) as ctx:
            async with httpx.AsyncClient(
                transport=httpx.MockTransport(server)
            ) as http_client:
                await login_tw_with_transition_code(
                    TARGET_VIEWER,
                    TRANSFER_PASSWORD,
                    udid_factory=lambda: NEW_UDID_HYPHEN,
                    http_client=http_client,
                )
        message = str(ctx.exception)
        self.assertIn("viewer_id 与 udid 不匹配", message)
        self.assertIn("result_code=501", message)
        self.assertIn(CHAIN_HINT, message)
        self.assertTrue(ctx.exception.chain_submitted)
        self.assertNotIsInstance(ctx.exception, SessionExpiredError)
        self.assertEqual(len(server.calls), 11)

    async def test_target_load_index_maintenance_keeps_maintenance_error_and_hint(
        self,
    ):
        responses = build_responses()
        responses[10] = {
            "path": "/load/index",
            "payload": {
                "data_headers": {"result_code": 101},
                "data": {
                    "server_error": {
                        "status": 3,
                        "title": "维护",
                        "message": "现在正在维护。",
                    }
                },
            },
        }
        server = ScriptedTwServer(responses)
        with self.assertRaises(MaintenanceError) as ctx:
            async with httpx.AsyncClient(
                transport=httpx.MockTransport(server)
            ) as http_client:
                await login_tw_with_transition_code(
                    TARGET_VIEWER,
                    TRANSFER_PASSWORD,
                    udid_factory=lambda: NEW_UDID_HYPHEN,
                    http_client=http_client,
                )
        exc = ctx.exception
        self.assertNotIsInstance(exc, SessionExpiredError)
        self.assertNotIsInstance(exc, ApiException)
        self.assertIn(CHAIN_HINT, str(exc))
        self.assertTrue(exc.chain_submitted)
        self.assertEqual(len(server.calls), 11)

    async def test_maintenance_response_keeps_maintenance_error_without_hint(self):
        responses = build_responses()
        responses[1] = {
            "path": "/tool/signup",
            "payload": {
                "data_headers": {"result_code": 101},
                "data": {
                    "server_error": {
                        "status": 3,
                        "title": "维护",
                        "message": "现在正在维护。\n请耐心等待维护完成。",
                    }
                },
            },
        }
        server = ScriptedTwServer(responses)
        with self.assertRaises(MaintenanceError) as ctx:
            async with httpx.AsyncClient(
                transport=httpx.MockTransport(server)
            ) as http_client:
                await login_tw_with_transition_code(
                    TARGET_VIEWER,
                    TRANSFER_PASSWORD,
                    udid_factory=lambda: NEW_UDID_HYPHEN,
                    http_client=http_client,
                )
        exc = ctx.exception
        self.assertNotIsInstance(exc, SessionExpiredError)
        self.assertNotIsInstance(exc, ApiException)
        self.assertNotIn(CHAIN_HINT, str(exc))
        self.assertFalse(exc.chain_submitted)
        self.assertEqual(len(server.calls), 2)

    async def test_maintenance_detail_echoing_password_is_redacted(self):
        secret = "Synthetic-Pass-z9z9z9"
        responses = build_responses()
        responses[1] = {
            "path": "/tool/signup",
            "payload": {
                "data_headers": {"result_code": 101},
                "data": {
                    "server_error": {
                        "status": 3,
                        "title": "维护",
                        "message": f"现在维护中，输入={secret}",
                    }
                },
            },
        }
        server = ScriptedTwServer(responses)
        with patch("pcr_client.apiclient.logger") as log:
            async with httpx.AsyncClient(
                transport=httpx.MockTransport(server)
            ) as http_client:
                with self.assertRaises(MaintenanceError) as ctx:
                    await login_tw_with_transition_code(
                        TARGET_VIEWER,
                        secret,
                        udid_factory=lambda: NEW_UDID_HYPHEN,
                        http_client=http_client,
                    )
        exc = ctx.exception
        self.assertNotIn(secret, str(exc))
        self.assertNotIn(secret, repr(exc))
        self.assertNotIn(secret, getattr(exc, "detail", ""))
        self.assertIn("***", getattr(exc, "detail", ""))
        for log_call in log.mock_calls:
            self.assertNotIn(secret, repr(log_call))
        self.assertEqual(len(server.calls), 2)

    async def test_signup_without_credentials_is_rejected(self):
        responses = build_responses()
        responses[1]["payload"]["data_headers"] = {"result_code": 1}
        server = ScriptedTwServer(responses)
        with self.assertRaises(ApiException) as ctx:
            async with httpx.AsyncClient(
                transport=httpx.MockTransport(server)
            ) as http_client:
                await login_tw_with_transition_code(
                    TARGET_VIEWER,
                    TRANSFER_PASSWORD,
                    udid_factory=lambda: NEW_UDID_HYPHEN,
                    http_client=http_client,
                )
        self.assertIn("游客注册未返回有效凭据", str(ctx.exception))
        self.assertFalse(ctx.exception.chain_submitted)
        self.assertNotIn(CHAIN_HINT, str(ctx.exception))
        self.assertEqual(len(server.calls), 2)

    async def test_network_error_during_target_verification_has_chain_hint(self):
        responses = build_responses()
        server = ScriptedTwServer(responses)

        def handler(request: httpx.Request) -> httpx.Response:
            if request.url.path == "/load/index" and len(server.calls) == 10:
                server.calls.append({"path": request.url.path})
                raise httpx.ConnectError("synthetic network failure")
            return server(request)

        with self.assertRaises(DetailHttpError) as ctx:
            async with httpx.AsyncClient(
                transport=httpx.MockTransport(handler)
            ) as http_client:
                await login_tw_with_transition_code(
                    TARGET_VIEWER,
                    TRANSFER_PASSWORD,
                    udid_factory=lambda: NEW_UDID_HYPHEN,
                    http_client=http_client,
                )
        exc = ctx.exception
        self.assertTrue(exc.chain_submitted)
        self.assertIn(CHAIN_HINT, str(exc))


class TWClientDirectLoginTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        config = get_config()
        self._saved = (config.data_dir, config.version, config.tw_version)

    def tearDown(self):
        config = get_config()
        config.data_dir, config.version, config.tw_version = self._saved

    async def test_direct_three_element_login_uses_tw_profile_and_rolls_sid(self):
        responses = [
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
                    "data_headers": {"result_code": 1, "sid": ""},
                    "data": {"now_tutorial": 1},
                },
            },
        ]
        server = ScriptedTwServer(responses, udid_compact=DIRECT_UDID_COMPACT)
        with tempfile.TemporaryDirectory() as tmpdir:
            Path(tmpdir, "version.txt").write_text("88.8.8", encoding="utf-8")
            configure(data_dir=tmpdir)
            self.assertEqual(get_config().version, "88.8.8")
            self.assertEqual(get_config().tw_version, "6.0.1")
            async with httpx.AsyncClient(
                transport=httpx.MockTransport(server)
            ) as http_client:
                client = TWClient(
                    "1234567890",
                    DIRECT_UDID_COMPACT,
                    TARGET_INT,
                    http_client=http_client,
                )
                self.assertEqual(client.headers["APP-VER"], "6.0.1")
                self.assertEqual(
                    client.headers["X-Unity-Version"], "6000.0.75f1"
                )
                self.assertEqual(client.headers["RES-VER"], "00620027")
                self.assertTrue(
                    client.headers["User-Agent"].startswith(
                        "UnityPlayer/6000.0.75f1 "
                    )
                )
                self.assertEqual(
                    client.headers["SID"],
                    md5_salt(str(TARGET_INT) + DIRECT_UDID_HYPHEN),
                )
                self.assertEqual(client.udid, DIRECT_UDID_COMPACT)
                self.assertEqual(client.short_udid, "1234567890")
                self.assertEqual(client.viewer_id, TARGET_INT)
                self.assertEqual(client.platform, "1")
                self.assertEqual(
                    client.apiroot, "https://api-pc.so-net.tw/"
                )
                await client.login()
        self.assertEqual(
            [call["path"] for call in server.calls],
            ["/check/check_agreement", "/check/game_start"],
        )
        first, second = server.calls
        self.assertEqual(
            first["headers"]["sid"],
            md5_salt(str(TARGET_INT) + DIRECT_UDID_HYPHEN),
        )
        self.assertEqual(
            second["headers"]["sid"], md5_salt("direct-sid-1")
        )
        # 老的三要素直登不带匿名 UDID 头，PARAM 末尾是当前 viewer。
        self.assertNotIn("udid", first["headers"])
        self.assertNotIn("udid", second["headers"])
        self.assertEqual(
            decrypt_viewer_id(
                first["body"]["viewer_id"],
                first["key"],
                DIRECT_UDID_COMPACT,
            ),
            str(TARGET_INT),
        )
        self.assertEqual(first["body"]["tw_server_id"], "1")
        self.assertEqual(
            first["headers"]["param"],
            expected_param(
                DIRECT_UDID_HYPHEN,
                "/check/check_agreement",
                first["raw"],
                str(TARGET_INT),
            ),
        )
        assert_encoded_identifier(
            self, first["headers"]["short-udid"], "1234567890"
        )
        self.assertEqual(client.headers["SID"], md5_salt("direct-sid-1"))

    async def test_configure_tw_version_is_independent_from_cn_version(self):
        configure(version="1.2.3", tw_version="7.7.7")
        client = TWClient("1234567890", DIRECT_UDID_COMPACT, TARGET_INT)
        self.assertEqual(client.headers["APP-VER"], "7.7.7")
        configure(version="9.9.9")
        self.assertEqual(get_config().tw_version, "7.7.7")
        another = TWClient("1234567890", DIRECT_UDID_COMPACT, TARGET_INT)
        self.assertEqual(another.headers["APP-VER"], "7.7.7")
        self.assertEqual(get_config().version, "9.9.9")

    async def test_direct_login_does_not_read_cn_version_file(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            Path(tmpdir, "version.txt").write_text("77.7.7", encoding="utf-8")
            configure(data_dir=tmpdir)
            client = TWClient("1234567890", DIRECT_UDID_COMPACT, TARGET_INT)
            self.assertEqual(client.headers["APP-VER"], "6.0.1")
            self.assertEqual(get_config().version, "77.7.7")


class TwHttpClientTests(unittest.IsolatedAsyncioTestCase):
    async def test_shared_tw_http_client_keeps_tls_verification_enabled(self):
        import pcr_client.apiclient as apiclient

        fake_client = type(
            "FakeAsyncClient", (), {"is_closed": False}
        )()
        with patch.object(
            apiclient, "_tw_http_client", None
        ), patch.object(
            apiclient.httpx, "AsyncClient", return_value=fake_client
        ) as ctor:
            result = apiclient.get_tw_http_client()
        self.assertIs(result, fake_client)
        _args, kwargs = ctor.call_args
        self.assertIsNot(kwargs.get("verify"), False)
        self.assertNotIn("verify", kwargs)


class PublicInterfaceTests(unittest.TestCase):
    def test_dataclass_fields_and_order(self):
        self.assertEqual(
            [
                field.name
                for field in dataclasses.fields(TWLoginCredentials)
            ],
            ["udid", "short_udid", "viewer_id"],
        )
        self.assertEqual(
            [field.name for field in dataclasses.fields(TWLoginResult)],
            ["credentials", "client", "index"],
        )
        credentials = TWLoginCredentials(
            udid=NEW_UDID_COMPACT,
            short_udid=GUEST_SHORT,
            viewer_id=TARGET_INT,
        )
        self.assertEqual(credentials.udid, NEW_UDID_COMPACT)
        self.assertEqual(credentials.short_udid, GUEST_SHORT)
        self.assertEqual(credentials.viewer_id, TARGET_INT)

    def test_login_signature(self):
        signature = inspect.signature(login_tw_with_transition_code)
        self.assertEqual(
            list(signature.parameters),
            [
                "viewer_id",
                "transfer_password",
                "server_id",
                "udid_factory",
                "http_client",
            ],
        )
        for name in ("server_id", "udid_factory", "http_client"):
            self.assertEqual(
                signature.parameters[name].kind,
                inspect.Parameter.KEYWORD_ONLY,
            )
            self.assertIsNone(signature.parameters[name].default)


if __name__ == "__main__":
    unittest.main()
