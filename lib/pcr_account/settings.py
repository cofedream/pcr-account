"""pcr-account 的部署配置。

运行时文件都在 ``data_dir`` 下，不再写回包目录：

- ``pcr_account.db``：账号库；
- ``token.json``：路路 / 怡宝过码 token（沿用 kanna 的字段名）；
- ``version.txt``：游戏版本号缓存（由 pcr_client 写）。

路径覆盖方式（环境变量优先）：

- ``PCR_ACCOUNT_DATA_DIR``：数据目录；
- ``PCR_ACCOUNT_DB``：账号库路径；
- ``PCR_ACCOUNT_LEGACY_DB``：kanna 旧 ``data.db`` 路径，首次启动且新库为空时导入。
"""

from __future__ import annotations

import json
import os
from dataclasses import dataclass, field
from pathlib import Path
from typing import Optional

from pcr_client import CaptchaConfig


def default_data_dir() -> Path:
    override = os.environ.get("PCR_ACCOUNT_DATA_DIR")
    if override:
        return Path(override).expanduser()
    return Path.home() / ".pcr_account"


@dataclass
class AccountSettings:
    data_dir: Path = field(default_factory=default_data_dir)
    db_path: Optional[Path] = None
    legacy_db_path: Optional[Path] = None
    captcha: CaptchaConfig = field(default_factory=CaptchaConfig)
    auto_import_legacy: bool = True

    def __post_init__(self) -> None:
        self.data_dir = Path(self.data_dir).expanduser()
        self.data_dir.mkdir(parents=True, exist_ok=True)
        if self.db_path is None:
            self.db_path = Path(
                os.environ.get("PCR_ACCOUNT_DB") or self.data_dir / "pcr_account.db"
            ).expanduser()
        else:
            self.db_path = Path(self.db_path).expanduser()
        if self.legacy_db_path is not None:
            self.legacy_db_path = Path(self.legacy_db_path).expanduser()

    @classmethod
    def load(
        cls,
        data_dir: str | os.PathLike[str] | None = None,
        *,
        legacy_db_path: str | os.PathLike[str] | None = None,
    ) -> "AccountSettings":
        """从目录 + 环境变量组装配置；不存在的 token.json 会被忽略。"""
        directory = Path(data_dir).expanduser() if data_dir else default_data_dir()
        token_path = directory / "token.json"

        try:
            token_data = json.loads(token_path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            token_data = {}
        if not isinstance(token_data, dict):
            token_data = {}
        captcha = CaptchaConfig.from_dict(token_data)

        source = legacy_db_path
        if source is None:
            source = os.environ.get("PCR_ACCOUNT_LEGACY_DB")
        if source is None:
            source = token_data.get("legacy_db")

        return cls(
            data_dir=directory,
            legacy_db_path=source,
            captcha=captcha,
        )
