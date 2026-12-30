"""台服「玩家 ID + 引继密码」协议登录（11 步）。

流程依据 ``tw-account-login-memo`` 第 2~3 节：
新 udid 匿名注册游客 → 游客正式会话 → 引继目标账号 → 目标新会话复核。

安全约定：引继密码只作为本次请求的局部变量，发送给服务端的是
``md5(明文 + SALT)``；密码不写入日志、不进入任何异常文案，也不出现在
返回的 :class:`TWLoginResult` 里。
"""

from __future__ import annotations

import re
import uuid
from dataclasses import dataclass
from hashlib import md5
from typing import Callable, Optional, Tuple, Union

import httpx

from .apiclient import (
    TWClient,
    TW_GUEST_RES_VER,
    TW_LOGIN_RES_VER,
)
from .errors import (
    ApiException,
    MaintenanceError,
    SessionExpiredError,
    is_maintenance,
)
from .request import (
    AccountChainByTransitionCodeRequest,
    AccountGetByTransitionCodeRequest,
    CheckAgreementRequest,
    LoadIndexRequest,
    ToolCheckAgreementRequest,
    ToolSignupRequest,
    TWCheckGameStartRequest,
)
from .response import LoadIndexResponse

SALT = "r!I@nt8e5i="
#: 玩家 ID：6-12 位 ASCII 数字（第一位同时用于推断默认服务器）。
VIEWER_ID_PATTERN = re.compile(r"[0-9]{6,12}")
DEFAULT_AGREEMENT_VER = 1004
DEFAULT_POLICY_VER = 2002
MAX_PASSWORD_LENGTH = 512
#: 引继提交之后任何复核失败都会带上这句提示（绝不伪造成功）。
CHAIN_SUBMITTED_HINT = "引继可能已完成，请用同一引继码重试"


@dataclass(frozen=True)
class TWLoginCredentials:
    """台服三要素；``udid`` 为 32 位小写 hex（不带连字符）。"""

    udid: str
    short_udid: str
    viewer_id: int


@dataclass(frozen=True)
class TWLoginResult:
    """引继登录成功的结果：新三要素、已完成目标 load_index 的可用会话、索引。"""

    credentials: TWLoginCredentials
    client: TWClient
    index: LoadIndexResponse


def _normalize_viewer_id(viewer_id: Union[str, int]) -> str:
    if isinstance(viewer_id, bool):
        raise ValueError("玩家 ID 应为 6-12 位数字")
    if isinstance(viewer_id, int):
        text = str(viewer_id)
    elif isinstance(viewer_id, str):
        text = viewer_id.strip()
    else:
        raise ValueError("玩家 ID 应为 6-12 位数字")
    if not VIEWER_ID_PATTERN.fullmatch(text) or int(text) <= 0:
        raise ValueError("玩家 ID 应为 6-12 位数字")
    return text


def _validate_password(transfer_password: object) -> str:
    # 注意：所有文案都不回显密码本身。
    if not isinstance(transfer_password, str):
        raise ValueError("引继密码格式不正确")
    if transfer_password == "":
        raise ValueError("请输入引继密码")
    if len(transfer_password) > MAX_PASSWORD_LENGTH:
        raise ValueError("引继密码长度超出限制")
    return transfer_password


def _resolve_server_id(server_id: Optional[int], viewer_text: str) -> int:
    if server_id is None:
        server_id = int(viewer_text[0])
    if (
        isinstance(server_id, bool)
        or not isinstance(server_id, int)
        or not 1 <= server_id <= 4
    ):
        raise ValueError("台服服务器编号应为 1-4")
    return server_id


def _generate_udid(udid_factory: Optional[Callable[[], str]]) -> str:
    factory = udid_factory or (lambda: str(uuid.uuid4()))
    raw = factory()
    if not isinstance(raw, str):
        raise ValueError("台服 udid 生成失败")
    compact = raw.strip().lower().replace("-", "")
    if not re.fullmatch(r"[0-9a-f]{32}", compact):
        raise ValueError("台服 udid 格式不正确")
    return compact


def _code_value(value: object) -> Optional[int]:
    value = getattr(value, "value", value)
    try:
        return int(value)  # type: ignore[arg-type]
    except (TypeError, ValueError):
        return None


def _as_int(value: object, default: int) -> int:
    if value is None or value == "":
        return default
    try:
        return int(value)  # type: ignore[arg-type]
    except (TypeError, ValueError):
        return default


def _failure_message(code: Optional[int], path: str, stage: str) -> str:
    code_text = "缺失" if code is None else str(code)
    if code == 208:
        # 连续快速引继会偶发 208，重试即可，不是协议/签名问题。
        return (
            "台服引继请求过于频繁（result_code=208），"
            "请稍后使用同一引继码重试"
        )
    if stage in ("tool_check_agreement", "tool_signup"):
        return f"台服游客账号注册失败（{path} result_code={code_text}）"
    if stage in ("account_get_transition", "account_chain_transition"):
        return (
            "玩家 ID 或引继密码不正确，或账号状态异常"
            f"（result_code={code_text}）"
        )
    if stage == "load_index" and code == 501:
        return "viewer_id 与 udid 不匹配（result_code=501）"
    if stage == "load_index" and code == 209:
        return "台服会话无效（result_code=209）"
    return f"{path} result_code={code_text}（凭证组合或账号状态异常）"


async def _call_step(
    client: TWClient,
    request: object,
    *,
    path: str,
    stage: str,
    anonymous: bool = False,
) -> Tuple[dict, dict]:
    """执行一步并校验 ``result_code == 1``；失败映射为可读异常。"""
    try:
        data, headers = await client._call_api(
            request,
            anonymous=anonymous,
            log_error_data=False,
        )
    except MaintenanceError:
        # 维护响应沿用 MaintenanceError，不当作会话失效/业务失败。
        raise
    except SessionExpiredError as exc:
        code = _code_value(getattr(exc, "result_code", None))
        raise SessionExpiredError(
            _failure_message(code, path, stage),
            getattr(exc, "header", None)
            if isinstance(getattr(exc, "header", None), dict)
            else {},
            code if code is not None else 0,
            status=getattr(exc, "status", None),
        ) from None
    except ApiException as exc:
        code = _code_value(getattr(exc, "result_code", None))
        raise ApiException(
            _failure_message(code, path, stage),
            getattr(exc, "header", None)
            if isinstance(getattr(exc, "header", None), dict)
            else {},
            code if code is not None else 0,
            status=getattr(exc, "status", None),
        ) from None

    code = (
        _code_value(headers.get("result_code"))
        if isinstance(headers, dict)
        else None
    )
    if code != 1:
        if is_maintenance(code):
            detail = ""
            if isinstance(data, dict):
                detail = str(data.get("message") or data.get("title") or "")
            raise MaintenanceError(detail=detail)
        raise ApiException(
            _failure_message(code, path, stage),
            headers if isinstance(headers, dict) else {},
            code if code is not None else 0,
        )
    return data, headers


def _redact_secret(exc: BaseException, secret: str) -> None:
    """兜底：即使上游（例如服务端回显）带出密码，也把它从异常文案里抹掉。"""
    if not secret:
        return
    try:
        text = str(exc)
        if secret in text:
            exc.args = (text.replace(secret, "***"),)
    except Exception:
        pass
    detail = getattr(exc, "detail", None)
    if isinstance(detail, str) and secret in detail:
        try:
            setattr(exc, "detail", detail.replace(secret, "***"))
        except Exception:
            pass


def _finalize_error(
    exc: BaseException, *, chain_submitted: bool, secret: str
) -> None:
    """给失败异常补上 ``chain_submitted`` 标记与复核失败提示。"""
    try:
        setattr(exc, "chain_submitted", bool(chain_submitted))
    except Exception:
        pass
    if chain_submitted:
        try:
            text = str(exc)
            if CHAIN_SUBMITTED_HINT not in text:
                exc.args = (f"{text}（{CHAIN_SUBMITTED_HINT}）",)
        except Exception:
            pass
    _redact_secret(exc, secret)


async def login_tw_with_transition_code(
    viewer_id: Union[str, int],
    transfer_password: str,
    *,
    server_id: Optional[int] = None,
    udid_factory: Optional[Callable[[], str]] = None,
    http_client: Optional[httpx.AsyncClient] = None,
) -> TWLoginResult:
    """用「玩家 ID + 引继密码」走 11 步协议登录台服。

    - 每次调用生成一个新 udid：游客注册在这个 udid 上，目标账号随即被引继过来。
    - 失败一律抛异常：参数错误 ``ValueError``、维护 ``MaintenanceError``、
      业务失败 ``ApiException``（208 为可读的重试提示）、网络失败沿用
      ``DetailHttpError``。
    - 引继提交之后的任何失败都会带上「引继可能已完成，请用同一引继码重试」，
      异常上另有 ``chain_submitted=True`` 标记；成功时返回
      :class:`TWLoginResult`，其中 ``client`` 已完成目标 ``/load/index``。
    """
    chain_submitted = False
    secret = transfer_password if isinstance(transfer_password, str) else ""
    try:
        target_text = _normalize_viewer_id(viewer_id)
        _validate_password(transfer_password)
        resolved_server_id = _resolve_server_id(server_id, target_text)
        new_udid = _generate_udid(udid_factory)
        target_int = int(target_text)
        # 密码只以 md5(明文 + SALT) 形式进入请求体，绝不记录到别处。
        password_hash = md5((secret + SALT).encode("utf8")).hexdigest()

        client = TWClient(
            "0",
            new_udid,
            0,
            server_id=resolved_server_id,
            http_client=http_client,
        )
        # 1) 匿名游客注册阶段：RES-VER 00620001，viewer/short 都是 0。
        client._reset_session(0, "0", res_ver=TW_GUEST_RES_VER)

        # 1) /tool/check_agreement（匿名）
        agreement, _ = await _call_step(
            client,
            ToolCheckAgreementRequest(),
            path="/tool/check_agreement",
            stage="tool_check_agreement",
            anonymous=True,
        )
        agreement_data = agreement if isinstance(agreement, dict) else {}
        agreement_ver = _as_int(
            agreement_data.get("agreement_ver"), DEFAULT_AGREEMENT_VER
        )
        policy_ver = _as_int(
            agreement_data.get("policy_ver"), DEFAULT_POLICY_VER
        )

        # 2) /tool/signup（匿名）：响应头更新游客 viewer/short/SID/RES-VER。
        await _call_step(
            client,
            ToolSignupRequest(
                carrier="HUAWEI",
                agreement_ver=agreement_ver,
                policy_ver=policy_ver,
            ),
            path="/tool/signup",
            stage="tool_signup",
            anonymous=True,
        )
        if str(client.viewer_id).strip() in ("", "0") or str(
            client.short_udid
        ).strip() in ("", "0"):
            raise ApiException(
                "台服游客注册未返回有效凭据（/tool/signup）", {}, 0
            )
        guest_viewer_id = client.viewer_id
        guest_short_udid = str(client.short_udid)

        # 3) /check/game_start（guest，沿用 signup 后的 state）
        await _call_step(
            client,
            TWCheckGameStartRequest(),
            path="/check/game_start",
            stage="game_start",
        )
        # 4) /load/index（guest）
        await _call_step(
            client,
            LoadIndexRequest(carrier="Android"),
            path="/load/index",
            stage="load_index",
        )

        # 5) 游客新会话：SID 按游客 viewer 重置，RES-VER 用登录阶段版本。
        client._reset_session(
            guest_viewer_id, guest_short_udid, res_ver=TW_LOGIN_RES_VER
        )
        await _call_step(
            client,
            CheckAgreementRequest(),
            path="/check/check_agreement",
            stage="check_agreement",
        )
        # 6) /check/game_start（guest 新会话）
        await _call_step(
            client,
            TWCheckGameStartRequest(),
            path="/check/game_start",
            stage="game_start",
        )

        # 7) 查询引继账号：密码字段是 md5(明文密码 + SALT)。
        await _call_step(
            client,
            AccountGetByTransitionCodeRequest(
                input_viewer_id=target_int,
                password=password_hash,
            ),
            path="/account/get_by_transition_code",
            stage="account_get_transition",
        )
        # 8) 提交引继。从这里开始账号可能已经被引继，后面的失败都要提示重试。
        chain_submitted = True
        await _call_step(
            client,
            AccountChainByTransitionCodeRequest(
                input_viewer_id=target_int,
                password=password_hash,
                connect_type=4,
            ),
            path="/account/chain_by_transition_code",
            stage="account_chain_transition",
        )

        # 9) 目标新会话：同 udid / short_udid / DEVICE-ID，SID 按目标 viewer 重置。
        client._reset_session(
            target_int, guest_short_udid, res_ver=TW_LOGIN_RES_VER
        )
        await _call_step(
            client,
            CheckAgreementRequest(),
            path="/check/check_agreement",
            stage="check_agreement",
        )
        # 10) 目标 /check/game_start：now_viewer_id 存在时必须等于目标。
        game_start, game_start_headers = await _call_step(
            client,
            TWCheckGameStartRequest(),
            path="/check/game_start",
            stage="game_start",
        )
        now_viewer = ""
        if isinstance(game_start, dict) and game_start.get("now_viewer_id") is not None:
            now_viewer = str(game_start.get("now_viewer_id")).strip()
        if now_viewer and now_viewer != target_text:
            raise ApiException(
                "引继后账号校验不一致（now_viewer_id 与目标玩家 ID 不一致）",
                game_start_headers
                if isinstance(game_start_headers, dict)
                else {},
                _code_value(
                    game_start_headers.get("result_code")
                    if isinstance(game_start_headers, dict)
                    else None
                )
                or 0,
            )

        # 11) 目标 /load/index：viewer_id 回包必须与目标一致，并解析出登录资料。
        load_data, load_headers = await _call_step(
            client,
            LoadIndexRequest(carrier="Android"),
            path="/load/index",
            stage="load_index",
        )
        response_viewer = ""
        if isinstance(load_headers, dict) and load_headers.get("viewer_id") is not None:
            response_viewer = str(load_headers.get("viewer_id")).strip()
        if response_viewer and response_viewer != target_text:
            raise ApiException(
                "引继后账号校验不一致（viewer_id 回包不一致）",
                load_headers if isinstance(load_headers, dict) else {},
                _code_value(
                    load_headers.get("result_code")
                    if isinstance(load_headers, dict)
                    else None
                )
                or 0,
            )
        try:
            index = LoadIndexResponse.parse_obj(
                load_data if isinstance(load_data, dict) else {}
            )
        except Exception:
            raise ApiException(
                "台服目标账号资料解析失败（/load/index 响应无法解析）",
                load_headers if isinstance(load_headers, dict) else {},
                _code_value(
                    load_headers.get("result_code")
                    if isinstance(load_headers, dict)
                    else None
                )
                or 0,
            ) from None
        profile_viewer = getattr(
            getattr(index, "user_info", None), "viewer_id", None
        )
        if (
            profile_viewer is not None
            and _as_int(profile_viewer, -1) != target_int
        ):
            raise ApiException(
                "引继后账号校验不一致（user_info.viewer_id 与目标玩家 ID 不一致）",
                load_headers if isinstance(load_headers, dict) else {},
                _code_value(
                    load_headers.get("result_code")
                    if isinstance(load_headers, dict)
                    else None
                )
                or 0,
            )

        credentials = TWLoginCredentials(
            udid=new_udid,
            short_udid=str(client.short_udid),
            viewer_id=target_int,
        )
        return TWLoginResult(
            credentials=credentials,
            client=client,
            index=index,
        )
    except Exception as exc:
        _finalize_error(
            exc, chain_submitted=chain_submitted, secret=secret
        )
        raise
