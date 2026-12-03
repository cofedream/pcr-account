"""账号与续期凭据的数据模型。

只包含两张表：

- ``account``：一个 QQ 可以有多条，同一个服务器也可以有多条；
- ``refreshaccount``：B 站帐密，用于 access_key 过期后自动续期。

业务表（会战、竞技场、BOX 缓存等）不在这里。pcr-account 的数据库和 kanna 的
``data.db`` 是分开的，避免两个插件对同一个 SQLite 文件抢写锁。
"""

from typing import Optional

from sqlalchemy.orm import registry
from sqlmodel import Field, SQLModel


class PcrAccountBase(SQLModel, registry=registry()):
    """独立的 SQLModel registry，避免和宿主项目的表冲突。"""


class Account(PcrAccountBase, table=True):
    __table_args__ = {"keep_existing": True}
    id: Optional[int] = Field(default=None, primary_key=True, title="序号")
    user_id: int = Field(title="玩家QQ")
    platform: int = Field(title="服务器编号")
    viewer_id: Optional[int] = Field(default=None, title="游戏ID")
    allow_others: Optional[int] = Field(default=0, title="允许他人触发")
    is_default: Optional[int] = Field(default=0, title="是否默认账号")
    account: Optional[str] = Field(default=None, title="uid")
    password: Optional[str] = Field(default=None, title="access_key")
    name: Optional[str] = Field(default=None, title="游戏昵称")
    refresh: Optional[str] = Field(default=None, title="b站账号")


class RefreshAccount(PcrAccountBase, table=True):
    __table_args__ = {"keep_existing": True}
    account: str = Field(primary_key=True, title="b站账号")
    password: str = Field(title="b站密码")
