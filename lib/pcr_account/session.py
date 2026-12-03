"""登录会话：按账号创建客户端、缓存、access_key 过期后自动续期。

业务插件（kanna、jjckiller、support_query）只依赖这里的 ``query(account)``，
不需要知道 B 站帐密、过码或客户端类型。
"""

from __future__ import annotations

from typing import Dict, Optional, Tuple

from pcr_client import (
    AccessKeyExpiredError,
    BaseClient,
    CaptchaNotifier,
    NeedRefreshError,
    Platform,
    UnknowError,
    check_client,
    get_access_key,
    pcrclient,
    tw_pcrclient,
)
from .models import Account
from .store import AccountStore


def _dump(account: Account) -> dict:
    if hasattr(account, "model_dump"):
        return account.model_dump(exclude_none=True)
    return account.dict(exclude_none=True)  # pragma: no cover - pydantic v1


def rebind_hint(account: Account) -> str:
    """凭据失效且没有帐密可自动续期时的重新绑定提示。"""
    if account.platform == Platform.qu_id.value:
        return (
            "登录凭据已失效（token 过期或填写有误），"
            "请重新提取 login_id 和 token 后重新绑定"
        )
    return (
        "登录凭据已失效（access_key 过期或填写有误），"
        "请重新提取 uid 和 access_key 后重新绑定"
    )


class ClientSession:
    def __init__(
        self,
        store: AccountStore,
        notifier: Optional[CaptchaNotifier] = None,
    ):
        self.store = store
        self.notifier = notifier
        self.cache: Dict[Tuple[int, int], BaseClient] = {}

    async def query(self, account: Account, is_force: bool = False) -> BaseClient:
        """返回已登录的客户端，必要时自动续期。"""
        player = (account.viewer_id, account.platform)
        if player in self.cache and not is_force:
            client = self.cache[player]
            if await check_client(client):
                return client

        if account.platform != Platform.tw_id.value:
            client = pcrclient(account.account, account.password, account.platform)
        else:
            client = tw_pcrclient(
                account.account,
                account.password,
                account.viewer_id,
            )
        try:
            await client.login()
        except NeedRefreshError:
            client = await self._refresh(account)
            await client.login()

        if await check_client(client):
            # 新绑定时 viewer_id 还是 None，此时缓存没有意义；绑定完成后
            # _finish_bind 会调用 remember() 用真实 viewer_id 再登记一次。
            if account.viewer_id is not None:
                self.cache[player] = client
            return client
        raise UnknowError("登录失败，请重试，很可能是网络问题")

    async def _refresh(self, account: Account) -> BaseClient:
        bili_account = (
            await self.store.query_refresh(account.refresh)
            if account.refresh
            else None
        )
        if not bili_account:
            raise AccessKeyExpiredError(rebind_hint(account)) from None

        uid, access_key = await get_access_key(
            bili_account.account,
            bili_account.password,
            account.user_id,
            notifier=self.notifier,
        )
        account.account = str(uid)
        account.password = access_key
        await self.store.add_account(account.user_id, _dump(account))
        return pcrclient(account.account, account.password, account.platform)

    def forget(self, account: Account) -> None:
        """解绑后清掉登录缓存，避免后续指令继续复用旧凭据。"""
        self.cache.pop((account.viewer_id, account.platform), None)

    def remember(self, account: Account, client: BaseClient) -> None:
        """账号拿到 viewer_id 后，把客户端登记到正确的缓存键。"""
        if account.viewer_id is not None:
            self.cache[(account.viewer_id, account.platform)] = client

    def clear(self) -> None:
        self.cache.clear()
