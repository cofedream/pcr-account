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

from pcr_client import (
    CaptchaNotifier,
    Platform,
    check_client,
    configure,
    get_access_key,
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

__all__ = [
    "AccountService",
    "BindOutcome",
    "PlayerPrefsOutcome",
]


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
