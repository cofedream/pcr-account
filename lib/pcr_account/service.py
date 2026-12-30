"""账号核心服务：绑定、查看、默认账号、解绑、登录会话。

这一层不依赖 Hoshino / NoneBot，插件壳（仓库根目录的 ``service.py``）只负责
收指令、发消息。kanna、pcr-query、autopcr 适配层都可以直接复用这里的 API。

典型用法::

    settings = AccountSettings.load("/path/to/data")
    service = AccountService(settings)
    await service.init()

    outcome = await service.bind_by_password(qq, "bili_user", "bili_pass")
    account = await service.default_account(qq)
    client = await service.query(account)
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import List, Optional, Tuple

from loguru import logger

import pcr_client as _pcr_client
from pcr_client import (
    CaptchaNotifier,
    Platform,
    TWLoginCredentials,
    TWLoginResult,
    check_client,
    configure,
    get_access_key,
    login_tw_with_transition_code,
)
from .errors import BindError
from .models import Account, RefreshAccount
from .playerprefs import parse_playerprefs
from .session import ClientSession, _dump
from .settings import AccountSettings
from .shared_session import SharedSessionState, SharedSessions
from .store import AccountStore, LegacyImportResult
from .texts import (
    format_account_list,
    format_bind_success,
    format_default_done,
    format_not_bound,
    format_unbind_done,
    is_default_account,
    resolve_account_selector,
    resolve_monitor_account,
    resolve_unbind_target,
)

#: import 时拿到的协议层引继登录入口，用来识别调用方/测试是否替换了它。
_IMPORTED_TW_LOGIN = login_tw_with_transition_code

__all__ = [
    "AccountService",
    "BindOutcome",
    "PlayerPrefsOutcome",
]

#: 引继已提交、目标账号复核失败时给用户的固定提示。此时账号可能已经换绑到
#: 新 UDID，旧的三要素已失效；引继码本身仍然可用，不能让用户丢弃它。
TW_TRANSITION_RETRY_HINT = "引继可能已完成，请用同一引继码重试"

#: 与协议层一致的引继密码长度上限。
TW_TRANSITION_MAX_PASSWORD_LENGTH = 512

TW_TRANSITION_FAILED_PREFIX = "台服引继绑定失败："


def _normalize_tw_viewer_id(viewer_id: object) -> Tuple[str, int]:
    """校验玩家 ID，返回（传给协议层的字符串形式, 整数形式）。"""
    text = str(viewer_id).strip()
    if not text.isdigit() or not (6 <= len(text) <= 12):
        raise BindError(
            f"{TW_TRANSITION_FAILED_PREFIX}玩家 ID 应为 6-12 位数字，请核对后重试"
        )
    try:
        value = int(text)
    except ValueError:
        raise BindError(
            f"{TW_TRANSITION_FAILED_PREFIX}玩家 ID 应为 6-12 位数字，请核对后重试"
        ) from None
    if value <= 0:
        raise BindError(
            f"{TW_TRANSITION_FAILED_PREFIX}玩家 ID 应为 6-12 位数字，请核对后重试"
        )
    return text, value


def _validate_tw_transition_password(transfer_password: object) -> str:
    """校验引继密码；引继密码只用于本次请求，不落库、不进日志或异常。"""
    if not isinstance(transfer_password, str) or transfer_password == "":
        raise BindError(f"{TW_TRANSITION_FAILED_PREFIX}请输入引继密码")
    if len(transfer_password) > TW_TRANSITION_MAX_PASSWORD_LENGTH:
        raise BindError(
            f"{TW_TRANSITION_FAILED_PREFIX}引继密码长度超出限制，请核对后重试"
        )
    return transfer_password


def _redact_secret(text: str, secret: str) -> str:
    """兜底脱敏：协议层本不该带出密码，这里保证展示文案里一定没有它。"""
    if secret:
        text = text.replace(secret, "***")
    return text


def _tw_transition_failure_text(exc: BaseException, transfer_password: str) -> str:
    """把协议层异常转成可直接展示的失败文案，绝不带出引继密码。

    协议层在引继提交后的复核阶段失败时会附带 ``chain_submitted=True`` 和
    固定提示；若异常只带了标记没带提示，这里补上，避免用户以为账号没换绑。
    """
    message = _redact_secret(str(exc).strip(), transfer_password)
    if not message:
        message = "台服引继登录失败，请稍后重试"
    if not message.startswith(TW_TRANSITION_FAILED_PREFIX):
        message = f"{TW_TRANSITION_FAILED_PREFIX}{message}"
    if getattr(exc, "chain_submitted", False) and not (
        TW_TRANSITION_RETRY_HINT in message or "同一引继码" in message
    ):
        message = f"{message}；{TW_TRANSITION_RETRY_HINT}"
    return message


def _tw_result_credentials(result: "TWLoginResult") -> Optional["TWLoginCredentials"]:
    """取协议层返回的新三要素；字段缺失时不伪造成功。"""
    return getattr(result, "credentials", None)


def _tw_login_function():
    """取当前可用的协议层引继登录入口。

    正常运行时就是 ``from pcr_client import login_tw_with_transition_code``
    导入的函数；如果调用方/测试替换了本模块的同名属性，或替换了
    ``pcr_client`` 的导出，这里都能拿到替换后的入口。
    """
    if login_tw_with_transition_code is not _IMPORTED_TW_LOGIN:
        return login_tw_with_transition_code
    return getattr(_pcr_client, "login_tw_with_transition_code", None)


@dataclass
class BindOutcome:
    """一次绑定的结果。``default`` 是操作完成后的默认账号。"""

    account: Account
    default: Optional[Account] = None

    def text(self) -> str:
        return format_bind_success(self.account, self.default)


@dataclass
class PlayerPrefsOutcome:
    """上传文件绑定的结果。``saved`` 为 ``None`` 表示没有可用的账号。"""

    saved: Optional[Account]
    verified: bool = False
    error: Optional[BaseException] = None


class AccountService:
    def __init__(
        self,
        settings: Optional[AccountSettings] = None,
        *,
        store: Optional[AccountStore] = None,
        session: Optional[ClientSession] = None,
        notifier: Optional[CaptchaNotifier] = None,
    ):
        self.settings = settings or AccountSettings.load()
        self.notifier = notifier
        self.store = store or AccountStore(self.settings.db_path)
        #: 这个 ``AccountService`` 实例持有的共享登录会话；独立创建的实例互不共享。
        #: 由服务创建并注入给 ``ClientSession``，保证实现与文档/ADR 一致。
        self.shared_sessions = SharedSessions()
        if session is None:
            self.session = ClientSession(
                self.store,
                notifier=notifier,
                shared_sessions=self.shared_sessions,
            )
        else:
            self.session = session
            # 自定义会话对象也必须使用服务持有的这一份共享会话。
            self.session.shared_sessions = self.shared_sessions
        self._initialized = False

        options = {
            "data_dir": self.settings.data_dir,
            "captcha": self.settings.captcha,
        }
        if notifier is not None:
            options["notifier"] = notifier
        configure(**options)

    async def init(self) -> Optional[LegacyImportResult]:
        """建表，并按配置导入 kanna 旧库。

        幂等：重复调用只做一次。返回旧库导入统计；没有导入时返回 ``None``。
        """
        if self._initialized:
            return None
        await self.store.create_all()

        imported = None
        if (
            self.settings.auto_import_legacy
            and self.settings.legacy_db_path is not None
            and await self.store.count_accounts() == 0
        ):
            try:
                imported = await self.store.import_legacy(
                    self.settings.legacy_db_path
                )
            except Exception:
                # 旧库路径配错不该让整个插件起不来；账号还能重新绑定。
                logger.exception("pcr账号：旧库导入失败，已跳过")
        self._initialized = True
        return imported

    async def close(self) -> None:
        self.session.clear()
        self.shared_sessions.clear()
        await self.store.close()

    # ------------------------------------------------------------ 查询

    async def list_accounts(self, user_id: int) -> List[Account]:
        return await self.store.query_account(user_id)

    async def accounts_by_users(self, user_ids: List[int]) -> List[Account]:
        """批量取账号，供「公会 BOX」这类一次查多个人的场景使用。"""
        return await self.store.query_accounts_by_users(user_ids)

    async def change_access(
        self, user_id: int, level: int, platform: Optional[int] = None
    ) -> None:
        """修改触发权限；platform 为空时改该 QQ 的所有账号。"""
        await self.store.change_access(user_id, level, platform)

    async def default_account(self, user_id: int) -> Optional[Account]:
        return await self.store.query_default_account(user_id)

    async def list_text(self, user_id: int) -> str:
        return format_account_list(await self.list_accounts(user_id))

    async def select_account(
        self, user_id: int, selector: str = ""
    ) -> Tuple[Optional[Account], Optional[str]]:
        """给监控类指令选号：空字符串使用默认账号，支持序号/服务器名。"""
        accounts = await self.list_accounts(user_id)
        default = await self.default_account(user_id)
        return resolve_monitor_account(selector, accounts, default)

    async def query(self, account: Account, is_force: bool = False):
        """返回已登录的客户端；``is_force=True`` 表示显式**强制重登**。

        默认路径复用进程内缓存和共享登录会话（B服/渠道服）；共享会话有效时
        直接采用，不登录。会话被顶号时抛 ``SessionTakenOverError``，
        不会自动登录把正在游戏的玩家踢下线。
        """
        return await self.session.query(account, is_force)

    async def query_existing(self, account: Account):
        """只采用当前已有的登录会话，不登录；没有有效会话时返回 ``None``。

        供后台只读任务使用（例如 support_query 的定时 BOX 刷新），避免
        “检查会话有效”和“取客户端”之间跨过每日重置时触发登录。
        """
        return await self.session.query_existing(account)

    def shared_session(self, account: Account) -> Optional[SharedSessionState]:
        """只读读取账号的共享登录会话快照；不触发登录。

        台服、以及还没有共享会话时返回 ``None``。后台只读判断可以用它判断
        会话是否有效（``snapshot.is_valid()``）或是否已被顶号失效。
        """
        return self.session.shared_session(account)

    async def verify_account(self, account: Account) -> bool:
        """拉一次 index，成功则把游戏昵称写回账号。"""
        client = await self.session.query(account)
        index = await check_client(client)
        if not index:
            return False
        await self.store.add_account(
            account.user_id,
            {"id": account.id, "name": index.user_info.user_name},
        )
        account.name = index.user_info.user_name
        return True

    # ------------------------------------------------------------ 绑定

    async def bind_by_password(
        self,
        user_id: int,
        bili_account: str,
        bili_password: str,
        want_default: bool = False,
    ) -> BindOutcome:
        """B 站帐密绑定；凭据过期后可以用保存的帐密自动续期。"""
        uid, access_key = await get_access_key(
            bili_account, bili_password, user_id, notifier=self.notifier
        )
        account = Account(
            user_id=user_id,
            platform=Platform.b_id.value,
            account=str(uid),
            password=access_key,
            refresh=bili_account,
            is_default=1 if want_default else 0,
        )
        refresh = RefreshAccount(account=bili_account, password=bili_password)
        return await self._finish_bind(
            account,
            want_default=want_default,
            refresh=refresh,
            failure="绑定失败，请检查你的账号密码并重试",
        )

    async def bind_by_access_key(
        self,
        user_id: int,
        uid: str,
        access_key: str,
        want_default: bool = False,
    ) -> BindOutcome:
        """B 服 uid + access_key 绑定；不保存 B 站帐密。"""
        account = Account(
            user_id=user_id,
            platform=Platform.b_id.value,
            account=uid,
            password=access_key,
            is_default=1 if want_default else 0,
        )
        return await self._finish_bind(
            account,
            want_default=want_default,
            clear_refresh=True,
            failure="绑定失败，请检查你的 uid 和 access_key 是否完整并重试",
        )

    async def bind_by_channel(
        self,
        user_id: int,
        login_id: str,
        token: str,
        want_default: bool = False,
    ) -> BindOutcome:
        """渠道服 login_id + token 绑定。"""
        account = Account(
            user_id=user_id,
            platform=Platform.qu_id.value,
            account=login_id,
            password=token,
            is_default=1 if want_default else 0,
        )
        return await self._finish_bind(
            account,
            want_default=want_default,
            failure="绑定失败，请检查你的获取的数据是否完整并重试",
        )

    async def bind_by_tw(
        self,
        user_id: int,
        short_udid: str,
        udid: str,
        viewer_id: int,
        want_default: bool = False,
    ) -> BindOutcome:
        """台服 short_udid + udid + viewer_id 绑定。"""
        account = Account(
            user_id=user_id,
            platform=Platform.tw_id.value,
            viewer_id=viewer_id,
            account=short_udid,
            password=udid,
            is_default=1 if want_default else 0,
        )
        return await self._finish_bind(
            account,
            want_default=want_default,
            failure="绑定失败，请检查你的获取的数据是否完整并重试",
        )

    async def bind_by_tw_transition(
        self,
        user_id: int,
        viewer_id: object,
        transfer_password: str,
        want_default: bool = False,
    ) -> BindOutcome:
        """台服「玩家 ID + 引继密码」绑定：走协议层引继登录后保存新三要素。

        - 引继密码只用于本次请求，绝不写入 account / refreshaccount 表、日志或异常；
        - 成功后直接复用协议层最后一步已经登录并校验过的 client / index，调用
          ``session.remember``，不会再次 ``session.query(force=True)`` 或
          ``check_client``（每次引继都会换绑新 UDID，重复登录会再次换绑）；
        - 失败时不新增、不改写账号库；引继提交后的复核失败会提示「引继可能已完成，
          请用同一引继码重试」；
        - 同一 QQ 已有同 viewer_id 的台服记录时原地更新（store 按平台 + 游戏 ID 匹配）。
        """
        viewer_text, target_viewer = _normalize_tw_viewer_id(viewer_id)
        password = _validate_tw_transition_password(transfer_password)
        login = _tw_login_function()
        if login is None:  # pragma: no cover - 旧版依赖
            raise BindError(
                f"{TW_TRANSITION_FAILED_PREFIX}"
                "当前 pcr_client 版本不支持台服引继登录，请升级后重试"
            )

        try:
            result: TWLoginResult = await login(viewer_text, password)
        except Exception as exc:
            # 用户只需要可读文案；不链式保留原始 traceback，避免把协议细节
            # （以及万一混入的凭据）带到外层日志里。
            raise BindError(
                _tw_transition_failure_text(exc, password)
            ) from None

        credentials = _tw_result_credentials(result)
        client = getattr(result, "client", None)
        index = getattr(result, "index", None)
        if credentials is None or client is None or index is None:
            raise BindError(
                f"{TW_TRANSITION_FAILED_PREFIX}"
                "协议层返回的登录结果不完整，账号未修改，请重试"
            )

        try:
            result_viewer = int(getattr(credentials, "viewer_id", None))
        except (TypeError, ValueError):
            raise BindError(
                f"{TW_TRANSITION_FAILED_PREFIX}"
                "协议层返回的玩家 ID 无效，账号未修改，请重试"
            ) from None
        if result_viewer != target_viewer:
            raise BindError(
                f"{TW_TRANSITION_FAILED_PREFIX}"
                "引继结果与目标玩家 ID 不一致，账号未修改，请核对后重试"
            )

        udid = str(getattr(credentials, "udid", "") or "").strip()
        short_udid = str(getattr(credentials, "short_udid", "") or "").strip()
        if not udid or not short_udid:
            raise BindError(
                f"{TW_TRANSITION_FAILED_PREFIX}"
                "协议层返回的三要素不完整，账号未修改，请重试"
            )

        user_info = getattr(index, "user_info", None)
        index_viewer = getattr(user_info, "viewer_id", None)
        if index_viewer is not None:
            try:
                index_viewer_value = int(index_viewer)
            except (TypeError, ValueError):
                raise BindError(
                    f"{TW_TRANSITION_FAILED_PREFIX}"
                    "协议层返回的账号资料无效，账号未修改，请重试"
                ) from None
            if index_viewer_value != target_viewer:
                raise BindError(
                    f"{TW_TRANSITION_FAILED_PREFIX}"
                    "引继后账号校验不一致，账号未修改，请核对后重试"
                )
        name = str(getattr(user_info, "user_name", "") or "").strip() or "台服玩家"

        account = Account(
            user_id=user_id,
            platform=Platform.tw_id.value,
            viewer_id=target_viewer,
            account=short_udid,
            password=udid,
            name=name,
            is_default=1 if want_default else 0,
        )
        values = _dump(account)
        # 引继绑定没有任何续期帐密：清掉同 viewer 旧记录可能残留的 refresh，
        # 也绝不把引继密码写进去。allow_others 属于用户设置，原地更新时保留。
        values["refresh"] = None
        values["is_default"] = 1 if want_default else 0
        values.pop("allow_others", None)

        saved = await self.store.add_account(user_id, values)
        if saved is None:
            saved = account

        # 引继最后一步已经完成目标账号登录校验，直接复用该 client/index。
        self.session.remember(saved, client, index)
        logger.info(
            f"pcr账号：QQ {user_id} 已通过引继绑定台服账号"
        )
        return BindOutcome(
            account=saved,
            default=await self.store.query_default_account(user_id),
        )

    async def _finish_bind(
        self,
        account: Account,
        *,
        want_default: bool = False,
        refresh: Optional[RefreshAccount] = None,
        clear_refresh: bool = False,
        failure: str,
    ) -> BindOutcome:
        client = await self.session.query(account, True)
        index = await check_client(client)
        if not index:
            raise BindError(failure)

        account.viewer_id = index.user_info.viewer_id
        account.name = index.user_info.user_name
        self.session.remember(account, client, index)

        if refresh is not None:
            await self.store.add_refresh(refresh)

        values = _dump(account)
        if clear_refresh:
            # 非帐密绑定不保存 B 站帐密，清掉可能残留的 refresh，
            # 避免凭据失效后误用旧帐密续期。
            values["refresh"] = None
        values["is_default"] = 1 if want_default else 0

        saved = await self.store.add_account(account.user_id, values)
        if saved is None:
            saved = account
        return BindOutcome(
            account=saved,
            default=await self.store.query_default_account(account.user_id),
        )

    # ------------------------------------------------------------ 文件绑定

    async def save_playerprefs(
        self, user_id: int, filename: str, content: str
    ) -> PlayerPrefsOutcome:
        """解析并保存上传的 playerprefs / base.track 文件。

        文件里的凭据先落库再校验：即使游戏登录失败，用户也不用重新上传。
        """
        fields = parse_playerprefs(filename, content)
        saved = await self.store.add_account(user_id, fields)
        if saved is None:
            saved = await self.store.query_default_account(user_id)
        if saved is None:
            return PlayerPrefsOutcome(saved=None)

        try:
            verified = await self.verify_account(saved)
        except Exception as exc:  # 绑定已保存，校验失败只影响昵称
            return PlayerPrefsOutcome(saved=saved, verified=False, error=exc)
        return PlayerPrefsOutcome(saved=saved, verified=verified)

    # ------------------------------------------------------------ 默认/解绑

    async def switch_default_text(self, user_id: int, args: str) -> str:
        accounts = await self.list_accounts(user_id)
        if not accounts:
            return "你还没有绑定账号。发送【绑定账号帮助】查看绑定方式。"
        account, error = resolve_account_selector(args, accounts)
        if error:
            return error
        updated = await self.store.set_default_account(user_id, account.id)
        if updated is None:
            return "切换默认账号失败，请发送【查看绑定账号】确认后再试。"
        return format_default_done(account)

    async def unbind_text(self, user_id: int, args: str) -> str:
        tokens = args.split()
        accounts = await self.list_accounts(user_id)
        account, error = resolve_unbind_target(tokens, accounts)
        if error:
            return error
        was_default = is_default_account(account)
        deleted = await self.store.delete_account(user_id, account.id)
        if deleted is None:
            return format_not_bound(account.platform)
        self.session.forget(account)
        promoted = (
            await self.store.query_default_account(user_id) if was_default else None
        )
        return format_unbind_done(account, promoted)
