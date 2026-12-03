"""账号表的 SQLite 存储层。

设计约束：

- **独立数据库**：默认 ``<data_dir>/pcr_account.db``，不与会战/竞技场业务表
  共用一个文件。两个插件共用一个 SQLite 文件，写锁和迁移都会互相牵连。
- **多账号**：同一 QQ、同一服务器都可以绑多条；``is_default`` 标记默认账号，
  没有标记的老数据自动退回最早的一条。
- **旧库迁移**：:meth:`AccountStore.import_legacy` 从 kanna 的 ``data.db`` 读
  ``account`` / ``refreshaccount`` 两张表，保留账号和多账号关系；重复执行不会
  产生重复记录。
"""

from __future__ import annotations

import sqlite3
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Dict, List, Optional

from sqlalchemy import asc, delete, text, update
from sqlalchemy.ext.asyncio import AsyncSession, create_async_engine
from sqlalchemy.future import select
from sqlalchemy.orm import sessionmaker

from .models import Account, PcrAccountBase, RefreshAccount
from .texts import pick_default_account

ACCOUNT_FIELDS = {
    "platform",
    "viewer_id",
    "allow_others",
    "is_default",
    "account",
    "password",
    "name",
    "refresh",
}


@dataclass(frozen=True)
class LegacyImportResult:
    """旧库导入的统计。"""

    accounts: int = 0
    refresh_accounts: int = 0
    skipped: int = 0

    @property
    def total(self) -> int:
        return self.accounts + self.refresh_accounts


class AccountStore:
    def __init__(self, db_path: str | Path):
        self.path = Path(db_path).expanduser()
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.url = f"sqlite+aiosqlite:///{self.path}"
        self.engine = create_async_engine(
            self.url,
            pool_recycle=1500,  # 连接回收时间
            pool_pre_ping=True,  # 使用前检查连接是否有效
            echo=False,  # 关闭 SQL 日志减少内存
        )
        self.async_session = sessionmaker(
            self.engine, expire_on_commit=False, class_=AsyncSession
        )

    async def close(self) -> None:
        await self.engine.dispose()

    async def create_all(self) -> None:
        async with self.engine.begin() as conn:
            await conn.run_sync(PcrAccountBase.metadata.create_all)
            await self._migrate_account_defaults(conn)

    async def _migrate_account_defaults(self, conn) -> None:
        """老库补上 is_default 列，并给每个 QQ 选一个默认账号。

        多账号功能上线前每个 (QQ, 服务器) 只有一条记录，这里把每组最早的账号
        标成默认，保证老用户升级后不用重新设置。
        """
        account_columns = {
            row[1]
            for row in (
                await conn.execute(text("PRAGMA table_info(account)"))
            ).fetchall()
        }
        if not account_columns:
            return
        if "is_default" not in account_columns:
            await conn.execute(
                text(
                    "ALTER TABLE account ADD COLUMN is_default "
                    "INTEGER NOT NULL DEFAULT 0"
                )
            )
        result = await conn.execute(text("SELECT DISTINCT user_id FROM account"))
        for (user_id,) in result.fetchall():
            has_default = await conn.execute(
                text(
                    "SELECT 1 FROM account "
                    "WHERE user_id = :user_id AND is_default = 1 LIMIT 1"
                ),
                {"user_id": user_id},
            )
            if has_default.first() is not None:
                continue
            await conn.execute(
                text(
                    "UPDATE account SET is_default = 1 WHERE id = ("
                    "SELECT MIN(id) FROM account WHERE user_id = :user_id)"
                ),
                {"user_id": user_id},
            )

    async def count_accounts(self) -> int:
        async with self.async_session() as session:
            result = await session.execute(select(Account.id))
            return len(result.scalars().all())

    # ------------------------------------------------------------------ 账号

    async def query_account(self, user_id: int) -> List[Account]:
        async with self.async_session() as session:
            async with session.begin():
                result = await session.execute(
                    select(Account)
                    .where(Account.user_id == user_id)
                    .order_by(asc(Account.platform), asc(Account.id))
                )
                return list(result.scalars().all())

    async def query_default_account(self, user_id: int) -> Optional[Account]:
        """取当前默认账号；老数据没有标记时退回最早的账号。"""
        return pick_default_account(await self.query_account(user_id))

    async def add_account(self, user_id: int, account: dict) -> Optional[Account]:
        """新增或更新账号，返回写入后的账号。

        同一个 QQ 可以绑多个账号（包括同一服务器）。匹配顺序是：显式 id、
        服务器 + 游戏ID、服务器 + 登录 uid。只有带 is_default=1 或该 QQ
        还没有默认账号时才会改默认账号，避免普通改绑把默认账号顶掉。
        """
        values = {
            key: value for key, value in account.items() if key in ACCOUNT_FIELDS
        }
        want_default = bool(values.pop("is_default", 0))
        async with self.async_session() as session:
            async with session.begin():
                target = await self._account_target(session, user_id, account, values)
                if target is None and values.get("platform") is None:
                    # 旧调用只传了要更新的字段（例如只改昵称），退化为更新该 QQ 全部账号
                    if values:
                        await session.execute(
                            update(Account)
                            .where(Account.user_id == user_id)
                            .values(**values)
                        )
                    return None
                if target is None:
                    target = Account(user_id=user_id, **values)
                    session.add(target)
                else:
                    for key, value in values.items():
                        setattr(target, key, value)
                await session.flush()
                user_accounts = (
                    await session.execute(
                        select(Account)
                        .where(Account.user_id == user_id)
                        .order_by(asc(Account.platform), asc(Account.id))
                    )
                ).scalars().all()
                if want_default or not any(item.is_default for item in user_accounts):
                    for item in user_accounts:
                        item.is_default = 1 if item.id == target.id else 0
                elif target.is_default is None:
                    target.is_default = 0
                await session.flush()
                return target

    async def _account_target(
        self, session, user_id: int, account: dict, values: dict
    ) -> Optional[Account]:
        raw_id = account.get("id")
        if raw_id is not None:
            candidate = await session.get(Account, raw_id)
            if candidate is not None and candidate.user_id == user_id:
                return candidate
        platform = values.get("platform")
        if platform is None:
            return None
        sql = select(Account).where(
            Account.user_id == user_id, Account.platform == platform
        )
        if values.get("viewer_id") is not None:
            sql = sql.where(Account.viewer_id == values["viewer_id"])
        elif values.get("account") is not None:
            sql = sql.where(Account.account == values["account"])
        else:
            sql = sql.where(Account.is_default == 1)
        result = await session.execute(sql.order_by(asc(Account.id)))
        return result.scalars().first()

    async def delete_account(
        self, user_id: int, account_id: int
    ) -> Optional[Account]:
        """按账号 id 删除，并在删掉默认账号时自动把下一个账号设为默认。"""
        async with self.async_session() as session:
            async with session.begin():
                target = await session.get(Account, account_id)
                if target is None or target.user_id != user_id:
                    return None
                refresh_account = target.refresh
                was_default = bool(target.is_default)
                await session.delete(target)
                await session.flush()
                remaining = (
                    await session.execute(
                        select(Account)
                        .where(Account.user_id == user_id)
                        .order_by(asc(Account.platform), asc(Account.id))
                    )
                ).scalars().all()
                if remaining and (
                    was_default or not any(item.is_default for item in remaining)
                ):
                    for index, item in enumerate(remaining):
                        item.is_default = 1 if index == 0 else 0
                if refresh_account:
                    still_used = await session.execute(
                        select(Account.id)
                        .where(Account.refresh == refresh_account)
                        .limit(1)
                    )
                    if still_used.first() is None:
                        await session.execute(
                            delete(RefreshAccount).where(
                                RefreshAccount.account == refresh_account
                            )
                        )
                await session.flush()
                return target

    async def set_default_account(
        self, user_id: int, account_id: int
    ) -> Optional[Account]:
        async with self.async_session() as session:
            async with session.begin():
                target = await session.get(Account, account_id)
                if target is None or target.user_id != user_id:
                    return None
                user_accounts = (
                    await session.execute(
                        select(Account).where(Account.user_id == user_id)
                    )
                ).scalars().all()
                for item in user_accounts:
                    item.is_default = 1 if item.id == target.id else 0
                await session.flush()
                return target

    async def change_access(
        self, user_id: int, level: int, platform: Optional[int] = None
    ) -> None:
        async with self.async_session() as session:
            async with session.begin():
                sql = update(Account).where(Account.user_id == user_id)
                if platform is not None:
                    sql = sql.where(Account.platform == platform)
                await session.execute(sql.values(allow_others=level))

    async def query_accounts_by_users(self, user_ids: List[int]) -> List[Account]:
        if not user_ids:
            return []
        async with self.async_session() as session:
            async with session.begin():
                result = await session.execute(
                    select(Account).where(Account.user_id.in_(user_ids))
                )
                return list(result.scalars().all())

    # ------------------------------------------------------------ 续期凭据

    async def query_refresh(self, account: str) -> Optional[RefreshAccount]:
        async with self.async_session() as session:
            async with session.begin():
                result = await session.execute(
                    select(RefreshAccount).where(
                        RefreshAccount.account == account
                    )
                )
                return result.scalar_one_or_none()

    async def add_refresh(self, account: RefreshAccount) -> None:
        async with self.async_session() as session:
            async with session.begin():
                await session.merge(account)

    # ------------------------------------------------------------ 旧库迁移

    async def import_legacy(self, legacy_db_path: str | Path) -> LegacyImportResult:
        """从 kanna 的 ``data.db`` 导入账号与续期凭据。

        只在启动时跑一次。只读源库，不修改它；目标库按
        ``(QQ, 服务器, 游戏ID/uid)`` 合并，重复导入不会翻倍。
        """
        source = Path(legacy_db_path).expanduser()
        if source.resolve() == self.path.resolve():
            raise ValueError("源数据库和目标数据库是同一个文件")
        if not source.exists():
            raise FileNotFoundError(source)

        connection = sqlite3.connect(
            f"{source.resolve().as_uri()}?mode=ro", uri=True
        )
        connection.row_factory = sqlite3.Row
        try:
            accounts = self._read_legacy_accounts(connection)
            refresh_accounts = self._read_legacy_refresh(connection)
        finally:
            connection.close()

        # 先写续期凭据，再写账号：账号的 refresh 字段会指向它们。
        for item in refresh_accounts:
            await self.add_refresh(item)

        imported = 0
        skipped = 0
        for user_id, values in accounts:
            if user_id is None or values.get("platform") is None:
                skipped += 1
                continue
            await self.add_account(user_id, values)
            imported += 1

        return LegacyImportResult(
            accounts=imported,
            refresh_accounts=len(refresh_accounts),
            skipped=skipped,
        )

    @staticmethod
    def _table_name(connection: sqlite3.Connection, name: str) -> Optional[str]:
        row = connection.execute(
            "SELECT name FROM sqlite_master "
            "WHERE type = 'table' AND lower(name) = lower(?)",
            (name,),
        ).fetchone()
        return row[0] if row else None

    @classmethod
    def _read_legacy_accounts(
        cls, connection: sqlite3.Connection
    ) -> List[tuple[int, Dict[str, Any]]]:
        table = cls._table_name(connection, "account")
        if table is None:
            return []
        rows = connection.execute(f'SELECT * FROM "{table}" ORDER BY id').fetchall()
        result: List[tuple[int, Dict[str, Any]]] = []
        for row in rows:
            values = {key: row[key] for key in row.keys() if key in ACCOUNT_FIELDS}
            if "is_default" not in values:
                values["is_default"] = 0
            result.append((row["user_id"], values))
        return result

    @classmethod
    def _read_legacy_refresh(
        cls, connection: sqlite3.Connection
    ) -> List[RefreshAccount]:
        table = cls._table_name(connection, "refreshaccount")
        if table is None:
            return []
        rows = connection.execute(f'SELECT * FROM "{table}"').fetchall()
        result = []
        for row in rows:
            account = row["account"]
            password = row["password"]
            if not account or password is None:
                continue
            result.append(
                RefreshAccount(account=str(account), password=str(password))
            )
        return result
