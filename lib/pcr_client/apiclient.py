import asyncio
import binascii
import random
import re
import time
import traceback
from base64 import b64encode
from collections import deque
from contextlib import nullcontext
from hashlib import md5, sha1
from json import loads
from typing import List, Optional, Tuple, Union

import httpx
from Crypto.Cipher import AES
from Crypto.Util.Padding import pad
from loguru import logger
from msgpack import packb, unpackb

from .base import BaseClient
from .config import (
    DEFAULT_TW_VERSION,
    configure,
    get_config,
    write_version,
)
from .errors import (
    ApiException,
    CuteResultCode,
    DetailHttpError,
    MaintenanceError,
    NeedRefreshError,
    NoneResponseError,
    RiskControlError,
    SessionExpiredError,
    TutorialError,
    _result_code_int,
    is_maintenance,
    is_session_expired,
)
from .platforms import GamePlatform, Platform
from .request import (
    CheckAgreementRequest,
    CheckGameStartRequest,
    RequestBase,
    SourceIniGetMaintenanceStatusRequest,
    ToolSdkLoginRequest,
)
from .response import SourceIniGetMaintenanceStatusResponse, ToolSdkLoginResponse

bcr_headers = {
    "Accept-Encoding": "gzip",
    "User-Agent": "Dalvik/2.1.0 (Linux, U, Android 5.1.1, PCRT00 Build/LMY48Z)",
    "X-Unity-Version": "2018.4.30f1",
    "APP-VER": get_config().version,
    "BATTLE-LOGIC-VERSION": "4",
    "BUNDLE-VER": "",
    "DEVICE": "2",
    "DEVICE-ID": "7b1703a5d9b394e24051d7a5d4818f17",
    "DEVICE-NAME": "OPPO PCRT00",
    "EXCEL-VER": "1.0.0",
    "GRAPHICS-DEVICE-NAME": "Adreno (TM) 640",
    "IP-ADDRESS": "10.0.2.15",
    "KEYCHAIN": "",
    "LOCALE": "CN",
    "PLATFORM-OS-VERSION": "Android OS 5.1.1 / API-22 (LMY48Z/rel.se.infra.20200612.100533)",
    "REGION-CODE": "",
    "RES-KEY": "ab00a0a6dd915a052a2ef7fd649083e5",
    "RES-VER": "10002200",
    "SHORT-UDID": "0",
    "CHANNEL-ID": "1",
    "PLATFORM": "2",
    "Connection": "Keep-Alive",
}

#: 台服客户端指纹，与国服共用字段名但取值独立（见 tw-account-login-memo）。
TW_APP_VERSION = DEFAULT_TW_VERSION
TW_UNITY_VERSION = "6000.0.75f1"
#: 游客注册（匿名 /tool/*）阶段的 RES-VER。
TW_GUEST_RES_VER = "00620001"
#: 正式登录/引继阶段的 RES-VER。
TW_LOGIN_RES_VER = "00620027"

tw_headers = {
    "Accept-Encoding": "deflate, gzip",
    "User-Agent": (
        f"UnityPlayer/{TW_UNITY_VERSION} "
        "(UnityWebRequest/1.0, libcurl/8.10.1-DEV)"
    ),
    "Content-Type": "application/octet-stream",
    "X-Unity-Version": TW_UNITY_VERSION,
    "APP-VER": TW_APP_VERSION,
    "BATTLE-LOGIC-VERSION": "4",
    "DEVICE": "2",
    "DEVICE-ID": "7b1703a5d9b394e24051d7a5d4818f17",
    "DEVICE-NAME": "HUAWEI BRA-AL00",
    "GRAPHICS-DEVICE-NAME": "Adreno (TM) 640",
    "IP-ADDRESS": "10.0.2.15",
    "LOCALE": "Jpn",
    "PLATFORM-OS-VERSION": "Android OS 15 / API-35 (V417IR/1500)",
    "RES-VER": TW_LOGIN_RES_VER,
    "platform": "2",
}


class ServerManager:
    """在多个游戏服入口里挑响应最快的那个。

    原来的实现靠 ``@on_startup`` 起一个后台协程定时清空统计；库不应该偷偷
    创建后台任务，所以改成按时间戳惰性清理：读取统计时超过 interval 就清空。
    """

    def __init__(self, urls: List[str], reset_interval: float = 1800):
        self.urls = urls
        self.reset_interval = reset_interval  # 重置统计数据的时间间隔（秒）
        self.response_times = {
            url: deque(maxlen=5) for url in urls
        }  # 存储最近几次的响应时间
        self._last_reset = time.monotonic()

    def _maybe_reset(self) -> None:
        now = time.monotonic()
        if now - self._last_reset < self.reset_interval:
            return
        for times in self.response_times.values():
            times.clear()
        self._last_reset = now

    def record_response_time(self, url: str, response_time: float):
        self._maybe_reset()
        self.response_times[url].append(response_time)

    def select_best_server(self):
        self._maybe_reset()
        return (
            min(avg_response_times, key=avg_response_times.get)
            if (
                avg_response_times := {
                    url: sum(times) / len(times)
                    for url, times in self.response_times.items()
                    if times and float("inf") not in times
                }
            )
            else random.choice(list(self.urls))
        )

    def reset_statistics(self) -> None:
        for times in self.response_times.values():
            times.clear()
        self._last_reset = time.monotonic()


b_apiroot = ServerManager(
    [
        "https://le1-prod-all-gs-gzlj.bilibiligame.net/",
        "https://l2-prod-all-gs-gzlj.bilibiligame.net/",
        "https://l3-prod-all-gs-gzlj.bilibiligame.net/",
    ]
)

qu_apiroot = ServerManager(
    [
        "https://l1-prod-uo-gs-gzlj.bilibiligame.net/",
        "https://l2-prod-uo-gs-gzlj.bilibiligame.net/",
        "https://l3-prod-uo-gs-gzlj.bilibiligame.net/",
    ]
)

_http_client: Optional[httpx.AsyncClient] = None
_tw_http_client: Optional[httpx.AsyncClient] = None


def get_http_client() -> httpx.AsyncClient:
    """共享的 httpx 客户端，第一次用到时才创建。

    旧实现 import 时就建 ``httpx.AsyncClient``，只要环境里有 httpx 不认的
    代理变量（例如 ``socks://``）整个插件都起不来。惰性创建把这类问题推迟到
    真正登录时，且测试可以完全不碰网络。
    """
    global _http_client
    if _http_client is None or _http_client.is_closed:
        _http_client = httpx.AsyncClient(timeout=get_config().timeout)
    return _http_client


def get_tw_http_client() -> httpx.AsyncClient:
    global _tw_http_client
    if _tw_http_client is None or _tw_http_client.is_closed:
        # 正常校验 TLS 证书；台服接口是标准 HTTPS，不再关闭证书验证。
        _tw_http_client = httpx.AsyncClient(timeout=get_config().timeout)
    return _tw_http_client


async def close_http_clients() -> None:
    """关闭共享客户端；测试和进程退出时调用。"""
    global _http_client, _tw_http_client
    if _http_client is not None and not _http_client.is_closed:
        await _http_client.aclose()
    if _tw_http_client is not None and not _tw_http_client.is_closed:
        await _tw_http_client.aclose()
    _http_client = None
    _tw_http_client = None


class BCRClient(BaseClient):
    def __init__(
        self,
        uid: str,
        access_key: str,
        platform: int,
        channel: int = 1,
        version: Optional[str] = None,
    ):
        super().__init__()
        self.headers = bcr_headers.copy()
        self.headers["APP-VER"] = version or get_config().version
        self.qudao = (
            GamePlatform.b_id.value
            if platform == Platform.b_id.value
            else GamePlatform.qu_id.value
        )
        self.apiroot_manager = (
            b_apiroot if self.qudao == GamePlatform.b_id.value else qu_apiroot
        )
        self.set_platform(self.qudao)
        self.client = get_http_client()
        self.uid = uid
        self.access_key = access_key
        self.platfrom = platform
        self.channel = channel
        if self.qudao == GamePlatform.qu_id.value:
            self.headers["RES-KEY"] = "d145b29050641dac2f8b19df0afe0e59"
        self.device_index = 0
        self.headers["DEVICE-ID"] = self.generate_device_id(
            self.uid, self.access_key, self.device_index
        )

    def _getiv(self) -> bytes:
        return b"7Fk9Lm3Np8Qr4Sv2"

    @staticmethod
    def pack(data: object, key: bytes) -> bytes:
        aes = AES.new(key, AES.MODE_CBC, b"7Fk9Lm3Np8Qr4Sv2")
        return aes.encrypt(pad(packb(data, use_bin_type=False), 16)) + key

    async def callapi(self, request: RequestBase) -> Union[dict, Tuple[dict, dict]]:
        link = self._shared_session
        scope = link.request() if link is not None else nullcontext()
        try:
            api_root = self.apiroot_manager.select_best_server()
            async with self.call_lock:
                async with scope as lease:
                    if lease is not None:
                        # 采用共享登录会话当前的会话头与 viewer_id
                        lease.adopt(self.headers)
                        if lease.viewer_id is not None:
                            self.viewer_id = lease.viewer_id
                    key = BCRClient.createkey()
                    if self.viewer_id is not None:
                        request.viewer_id = (
                            b64encode(self.encrypt(str(self.viewer_id), key))
                            if request.crypted
                            else str(self.viewer_id)
                        )
                    resp = await self.client.post(
                        api_root + request.url,
                        data=(
                            self.pack(request.dict(by_alias=True), key)
                            if request.crypted
                            else request.json(by_alias=True).encode("utf8")
                        ),
                        headers=self.headers,
                    )
                    resp.raise_for_status()
                    response_time = resp.elapsed.total_seconds()
                    self.apiroot_manager.record_response_time(api_root, response_time)
                    orginal_response = resp.content
                    format_response = BCRClient.no_null_key(
                        self.unpack(orginal_response)[0]
                        if request.crypted
                        else loads(orginal_response)
                    )

                    data_headers = format_response["data_headers"]

                    if "sid" in data_headers and data_headers["sid"] != "":
                        t = md5()
                        t.update((data_headers["sid"] + "c!SID!n").encode("utf8"))
                        self.headers["SID"] = t.hexdigest()

                    if "request_id" in data_headers:
                        self.headers["REQUEST-ID"] = data_headers["request_id"]

                    if lease is not None:
                        # 响应里的新会话头立即回写；业务错误只要带了新头也要
                        # 回写，会话失效稍后再标记 invalidated。
                        lease.publish(self.headers, replace=True)

                    data = format_response["data"]

                    if not data:
                        # friend/accept、friend/reject、friend/cancel、
                        # friend/remove 等端点成功时 data 为空（[] 或 {}）；
                        # result_code=1 时这是正常空响应，交给 parse_obj
                        # 处理空模型，不能误报成网络异常。
                        if (
                            _result_code_int(data_headers.get("result_code"))
                            == CuteResultCode.API_RESULT_SUCCESS_CODE.value
                        ):
                            return (
                                ({}, data_headers) if request.header else {}
                            )
                        raise NoneResponseError(format_response)

                    if "server_error" in data:
                        data = data["server_error"]
                        result_code = data_headers["result_code"]
                        status = data.get("status")
                        message = data.get("message", "")
                        # 维护响应可能同时带 status == 3，先判维护：维护不是
                        # 会话失效，不能置 session_invalid 或让共享会话失效，
                        # 也不能交给调用方按续期/过码处理。
                        if is_maintenance(
                            result_code, data.get("title", ""), message
                        ):
                            logger.warning(
                                f"pcrclient: {request.url} api maintenance {data}"
                            )
                            raise MaintenanceError(detail=str(message or data))
                        session_expired = is_session_expired(
                            result_code, status, message
                        )
                        # 有些 API 会用「会话失效」的响应表达业务错误（如
                        # clan_battle/top 行会币数过旧）。这类预期业务错误由调用方
                        # 刷新数据后重试，只记 WARNING；真实会话失效仍记 ERROR。
                        expected_business_error = session_expired and bool(
                            getattr(
                                request, "session_error_may_be_business", False
                            )
                        )
                        if expected_business_error:
                            logger.warning(
                                f"pcrclient: {request.url} api business error {data}"
                            )
                        else:
                            logger.error(
                                f"pcrclient: {request.url} api failed {data}"
                            )
                        if session_expired:
                            # 不能把这类业务错误当成顶号让共享会话失效；交给调用方
                            # 刷新数据后重试，若确实被顶号，后续请求会再次判定。
                            if expected_business_error:
                                raise ApiException(
                                    data["message"],
                                    data_headers,
                                    result_code,
                                    status=status,
                                )
                            # 会话失效（被顶号/超时）。标记在客户端上，会话层据此
                            # 拒绝自动重登，把「是否顶号」的决定权交给调用方；
                            # 同时也把共享登录会话标成失效，其他插件快速失败。
                            self.session_invalid = True
                            if lease is not None:
                                lease.invalidate()
                            raise SessionExpiredError(
                                data["message"], data_headers, result_code, status=status
                            )
                        raise ApiException(
                            data["message"], data_headers, result_code, status=status
                        )

                    return (data, data_headers) if request.header else data
        except (ApiException, MaintenanceError):
            raise
        except binascii.Error:
            await asyncio.sleep(1)
            return await self.callapi(request)
        except (NoneResponseError, httpx.HTTPStatusError, httpx.HTTPError) as e:
            self.apiroot_manager.record_response_time(api_root, float("inf"))
            raise DetailHttpError(e.__repr__()) from e
        except Exception:
            logger.error(traceback.format_exc())
            raise

    async def check_gamestart(self):
        try:
            gamestart, data_headers = await self.callapi(CheckGameStartRequest())
        except ApiException as e:
            data_headers = e.header
        if "store_url" in data_headers:
            if match := re.compile(r"\d\d\.\d\.\d").findall(data_headers["store_url"]):
                game_version = match[0]
                logger.info(f"检测到新版本{game_version}, 已更新客户端版本号")
                # 写回数据目录；只读部署下 write_version 会静默失败，
                # 内存里的版本号仍然生效。
                write_version(game_version)
            else:
                game_version = "9.9.9"
                configure(version=game_version)
            bcr_headers["APP-VER"] = game_version
            self.headers["APP-VER"] = game_version
            gamestart, data_headers = await self.callapi(CheckGameStartRequest())

        if not gamestart.get("now_tutorial", True):
            raise TutorialError

    async def check_dangerous(self):
        try:
            lres, data_headers = await self.callapi(
                ToolSdkLoginRequest(
                    uid=self.uid,
                    access_key=self.access_key,
                    platform=self.qudao,
                    channel_id=str(self.channel),
                )
            )
            response = ToolSdkLoginResponse(**lres)
        except ApiException as e:
            if is_maintenance(e.result_code, message=str(e)):
                raise MaintenanceError(detail=str(e)) from e
            if e.result_code == CuteResultCode.RESULT_CODE_ACCOUNT_BLOCK_ERROR:
                self.device_index += 1
                self.headers["DEVICE-ID"] = self.generate_device_id(
                    self.uid, self.access_key, self.device_index
                )
                return await self.check_dangerous()
            raise NeedRefreshError from e

        if response.is_risk:
            raise RiskControlError

        self.viewer_id = str(data_headers["viewer_id"])

    async def check_maintenance(self):
        manifest = await self.callapi(SourceIniGetMaintenanceStatusRequest())
        response = SourceIniGetMaintenanceStatusResponse(**manifest)
        if response.maintenance_message:
            match = re.search(
                r"\d\d\d\d-\d\d-\d\d \d\d:\d\d:\d\d",
                manifest["maintenance_message"],
            )
            open_time = match.group() if match else None
            raise MaintenanceError(
                open_time, detail=str(response.maintenance_message)
            )
        self.headers["MANIFEST-VER"] = response.manifest_ver
        self.headers["RES-KEY"] = response.res_key

    async def login(self):
        self.session_invalid = False
        if "REQUEST-ID" in self.headers:
            self.headers.pop("REQUEST-ID")

        await self.check_maintenance()
        await self.check_dangerous()
        await self.check_gamestart()

        # await self.callapi(CheckAgreementRequest())
        logger.info(f"{self.viewer_id}登录成功")


alphabet = "0123456789"


class TWClient(BaseClient):
    def __init__(
        self,
        short_udid: str,
        udid: str,
        viewer_id: int,
        *,
        server_id: Optional[int] = None,
        http_client: Optional[httpx.AsyncClient] = None,
    ):
        super().__init__()
        self.udid = udid
        self.short_udid = short_udid
        self.viewer_id = viewer_id
        self.headers = tw_headers.copy()
        # 台服 APP-VER 只读独立配置，不再跟随国服 version.txt。
        self.headers["APP-VER"] = get_config().tw_version or TW_APP_VERSION
        self.headers["RES-VER"] = TW_LOGIN_RES_VER
        self.headers["SID"] = TWClient._makemd5(
            str(self.viewer_id) + TWClient.format_uuid(udid)
        )
        self.token = TWClient.createkey()
        self.platform = (
            str(server_id) if server_id is not None else str(self.viewer_id)[0]
        )
        self.apiroot = self.api_root = (
            f'https://api{"" if self.platform == "1" else "5"}-pc.so-net.tw/'
        )
        self.device_index = 0
        self.headers["DEVICE-ID"] = self.generate_device_id(
            self.udid, self.short_udid, self.device_index
        )
        # 可选的外部 httpx 客户端（测试替身/共享连接池）；为空时沿用全局台服客户端。
        self._http_client = http_client

    def _getiv(self) -> bytes:
        return self.udid[:16].encode("utf8")

    def pack(self, data: object, key: bytes) -> Tuple[bytes, bytes]:
        aes = AES.new(key, AES.MODE_CBC, self._getiv())
        packed = packb(data, use_bin_type=False)
        return packed, aes.encrypt(pad(packed, 16)) + key

    @staticmethod
    def _makemd5(str: str) -> str:
        return md5(f"{str}r!I@nt8e5i=".encode("utf8")).hexdigest()

    @staticmethod
    def _encode(dat: str) -> str:
        return (
            f"{len(dat):0>4x}"
            + "".join(
                [
                    (
                        chr(ord(dat[int(i / 4)]) + 10)
                        if i % 4 == 2
                        else random.choice(alphabet)
                    )
                    for i in range(len(dat) * 4)
                ]
            )
            + TWClient._ivstring()
        )

    @staticmethod
    def _ivstring() -> str:
        return "".join([random.choice(alphabet) for _ in range(32)])

    @staticmethod
    def format_uuid(uuid_str: str) -> str:
        """把不带 - 的 UUID 转换为标准 UUID 格式"""
        uuid_str = uuid_str.strip().lower()
        if len(uuid_str) != 32:
            raise ValueError("输入必须是32位的十六进制字符串")
        return f"{uuid_str[:8]}-{uuid_str[8:12]}-{uuid_str[12:16]}-{uuid_str[16:20]}-{uuid_str[20:32]}"

    def _apply_response_state(self, data_headers: dict) -> None:
        """按响应头更新会话状态：SID 滚动、viewer/短 UDID、RES-VER。"""
        if not isinstance(data_headers, dict):
            return
        sid = data_headers.get("sid")
        if sid is not None and str(sid).strip():
            self.headers["SID"] = TWClient._makemd5(str(sid))
        viewer = data_headers.get("viewer_id")
        if viewer is not None and str(viewer).strip() not in ("", "0"):
            text = str(viewer).strip()
            try:
                self.viewer_id = int(text)
            except ValueError:
                self.viewer_id = text
        short_udid = data_headers.get("short_udid")
        if short_udid is not None:
            text = str(short_udid).strip()
            if text and text != "0":
                self.short_udid = text
        required_res_ver = data_headers.get("required_res_ver")
        if required_res_ver is not None and str(required_res_ver).strip():
            self.headers["RES-VER"] = str(required_res_ver)

    def _reset_session(
        self,
        viewer_id: Union[int, str],
        short_udid: str,
        *,
        res_ver: str = TW_LOGIN_RES_VER,
    ) -> None:
        """重建一次全新登录会话：SID 回到初始值，RES-VER 用登录阶段版本。

        DEVICE-ID 保持不变（同一台设备/同一 udid），只切换 viewer/short 与 SID。
        """
        self.viewer_id = viewer_id
        self.short_udid = short_udid
        self.headers["RES-VER"] = res_ver
        self.headers["SID"] = TWClient._makemd5(
            str(viewer_id) + TWClient.format_uuid(self.udid)
        )
        self.session_invalid = False

    async def _call_api(
        self,
        request: RequestBase,
        *,
        anonymous: bool = False,
        log_error_data: bool = True,
    ) -> Tuple[dict, dict]:
        """发起一次台服请求，返回 ``(data, data_headers)``。

        ``anonymous`` 用于游客注册的匿名 ``/tool/*`` 接口：请求体里的
        ``viewer_id`` 加密的是当前 viewer（此时为 0），但 ``PARAM`` 末尾的
        viewer 段为空串，并额外携带 ``UDID`` 请求头。
        """
        key = TWClient.createkey()

        try:
            request.viewer_id = b64encode(self.encrypt(str(self.viewer_id), key))
            request.tw_server_id = self.platform
            packed, crypted = self.pack(request.dict(by_alias=True), key)

            self.headers["PARAM"] = sha1(
                (
                    TWClient.format_uuid(self.udid)
                    + f"/{request.url}"
                    + b64encode(packed).decode("utf8")
                    + ("" if anonymous else str(self.viewer_id))
                ).encode("utf8")
            ).hexdigest()
            self.headers["SHORT-UDID"] = TWClient._encode(self.short_udid)
            headers = self.headers
            if anonymous:
                # UDID 头与 SHORT-UDID 共用同一套 4 倍展开编码，输入是 36 位 UUID。
                headers = dict(self.headers)
                headers["UDID"] = TWClient._encode(
                    TWClient.format_uuid(self.udid)
                )

            http_client = self._http_client or get_tw_http_client()
            resp = await http_client.post(
                self.apiroot + request.url, data=crypted, headers=headers
            )
            raise_for_status = getattr(resp, "raise_for_status", None)
            if callable(raise_for_status):
                raise_for_status()
            response = self.unpack(resp.content)[0]

            data_headers = response["data_headers"]
            self._apply_response_state(data_headers)
            data = response["data"]

            if "server_error" in data:
                data = data["server_error"]
                code = data_headers["result_code"]
                status = data.get("status")
                message = data.get("message", "")
                if is_maintenance(code, data.get("title", ""), message):
                    if log_error_data:
                        logger.warning(
                            f"pcrclient: {request.url} api maintenance {data}"
                        )
                    else:
                        logger.warning(
                            f"pcrclient: {request.url} api maintenance code = {code}"
                        )
                    raise MaintenanceError(detail=str(message or data))
                if log_error_data:
                    logger.info(
                        f"pcrclient: {request.url} api failed code = {code}, {data}"
                    )
                else:
                    logger.info(
                        f"pcrclient: {request.url} api failed code = {code}"
                    )
                if is_session_expired(code, status, message):
                    self.session_invalid = True
                    raise SessionExpiredError(
                        message, data_headers, code, status=status
                    )
                raise ApiException(message, data_headers, code, status=status)

            return data, data_headers
        except (ApiException, MaintenanceError):
            raise
        except binascii.Error:
            await asyncio.sleep(1)
            return await self._call_api(
                request,
                anonymous=anonymous,
                log_error_data=log_error_data,
            )
        except (NoneResponseError, httpx.HTTPStatusError, httpx.HTTPError) as e:
            raise DetailHttpError(e.__repr__()) from e
        except Exception:
            logger.error(traceback.format_exc())
            raise

    async def callapi(self, request: RequestBase) -> dict:
        data, _ = await self._call_api(request)
        return data

    async def login(self):
        self.session_invalid = False
        self.headers["APP-VER"] = (
            get_config().tw_version or TW_APP_VERSION
        )
        await self.callapi(CheckAgreementRequest())
        await self.callapi(CheckGameStartRequest())
