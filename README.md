# pcr-account

公主连结账号与登录核心。从 [kanna_connection_redive_2](https://github.com/SonderXiaoming/kanna_connection_redive_2) 的 `login.py` + `client/` + 账号 DAL 抽取而来，目标是让 **kanna / pcr-query / autopcr 适配层** 共用同一套账号与登录能力。

仓库里有两个可独立使用的顶层包，外面套一个很薄的 Hoshino 插件壳：

```text
pcr-account/
├── __init__.py          # Hoshino 插件入口：把 lib/ 加进 sys.path，再 import .service
├── service.py           # Service("pcr账号") + 绑定/查看/切换默认/解绑/上传文件指令
├── lib/
│   ├── pcr_client/      # 纯协议层：B站 SDK 登录 + 游戏客户端（不 import bot 框架）
│   └── pcr_account/     # 账号层：多账号、默认账号、续期、登录会话（不 import bot 框架）
├── tests/               # pytest / unittest
├── pyproject.toml       # 安装 pcr_client + pcr_account 两个包
└── requirements.txt
```

> 为什么库放在 `lib/`：Hoshino 的插件加载器会把插件目录下每个带 `__init__.py` 的子包当成子插件导入。放在没有 `__init__.py` 的 `lib/` 里，既能 `import pcr_client`，又不会被重复导入成 `hoshino.modules.pcr_account.pcr_client`。

## 安装

### 作为 Hoshino 插件

```bash
cd HoshinoBot/hoshino/modules
git clone <repo-url> pcr_account
```

然后在 Hoshino 的 `config.py` 里把 `pcr_account` 加进 `MODULES_ON`：

```python
MODULES_ON = {
    # ...
    "pcr_account",
}
```

插件入口会自动把 `lib/` 加到 `sys.path`，**不需要**先 `pip install` 就能加载。运行时依赖见 `requirements.txt`（httpx / msgpack / pycryptodome / loguru / SQLAlchemy / sqlmodel / aiosqlite）。

### 作为库（pcr-query、独立脚本）

```bash
pip install -e /path/to/pcr-account
# 或者只装运行时依赖：
pip install -r /path/to/pcr-account/requirements.txt
```

安装后可以直接：

```python
from pcr_client import BCRClient, Platform, check_client, configure
from pcr_account import AccountService, AccountSettings
```

## 数据目录

账号库、游戏版本缓存、过码 token 都不写在包目录里。默认：

```text
pcr_account/data/
├── pcr_account.db       # 账号库（account + refreshaccount 两张表）
├── token.json           # 可选：路路 / 怡宝过码 token
└── version.txt          # 游戏版本号缓存，登录时自动更新
```

可以用环境变量覆盖：

| 变量 | 作用 |
| --- | --- |
| `PCR_ACCOUNT_DATA_DIR` | 账号插件的数据目录 |
| `PCR_ACCOUNT_DB` | 账号库文件路径 |
| `PCR_ACCOUNT_LEGACY_DB` | kanna 旧 `data.db` 路径，首次启动且新库为空时导入 |

`token.json` 沿用 kanna 的字段名：

```json
{
  "lulu_token": "",
  "ellye_token": "",
  "lulu_public": true,
  "captcha_wait": 90,
  "legacy_db": "/path/to/kanna/resource/data/data.db"
}
```

- `lulu_token`：路路自动过码；
- `ellye_token`：怡宝自动过码；
- `lulu_public`：都失败时是否尝试路路公用过码；
- `captcha_wait`：手动过码等待秒数；
- `legacy_db`：可选，等价于 `PCR_ACCOUNT_LEGACY_DB`。

过码链接通过 `multicq_send.private_send` 私聊发给用户；没有 `multicq_send` 时降级为日志（手动过码会失败，但不会卡住）。

## 从 kanna 迁移账号

新库是**独立 SQLite 文件**，不会和 kanna 的 `data.db` 抢写锁。首次启动时，如果新库为空且配置了旧库路径，会自动把 `account` / `refreshaccount` 两张表导进来：

```bash
PCR_ACCOUNT_LEGACY_DB=/path/to/kanna/resource/data/data.db
```

导入是幂等的，重复启动不会产生重复账号；旧库只读，不会修改。也可以手动执行：

```python
from pcr_account import AccountStore

store = AccountStore("pcr_account/data/pcr_account.db")
await store.create_all()
result = await store.import_legacy("/path/to/kanna/resource/data/data.db")
print(result.accounts, result.refresh_accounts)
await store.close()
```

`run_group`、`缓存运行群`、`提醒掉线` 这些是**监控运行状态**，不属于账号层，留在 kanna。

## 指令

```text
【绑定账号 账号 密码】B站帐密方式，access_key 过期可自动续期
【B绑定账号 uid access_key】B服非帐密方式
【渠绑定账号 login_id token】渠道服
【台绑定账号 short_udid udid viewer_id】台服
【查看绑定账号】
【切换默认账号 序号】
【解绑账号 服务器或序号】
```

- 同一个 QQ 可以绑多个账号，同一服务器也可以绑多个；
- 绑定指令末尾加「默认」可把它设为默认账号；第一个绑定的账号自动成为默认；
- 也支持上传 `v2.playerprefs` / `base.track` 文件绑定；
- 私聊和群里都可以用，账号信息建议私聊查看。

服务器名认：`B服 / 官服 / B站 / 渠道服 / 渠道 / 台服 / 台 / qu / tw`，也认序号。

## 库 API

### pcr_client：协议与登录

```python
from pcr_client import (
    BCRClient,
    TWClient,
    Platform,
    check_client,
    configure,
    get_access_key,
)

configure(
    data_dir="/var/lib/pcr-account",
    # 可选：过码 token 与通知回调
    # captcha=CaptchaConfig(lulu_token="...", ellye_token="..."),
    # notifier=my_async_private_send,
)

client = BCRClient(uid, access_key, Platform.b_id.value)
await client.login()
index = await check_client(client)
print(index.user_info.viewer_id, index.user_info.user_name)
```

- `BCRClient`：B服 / 渠道服，构造参数 `(uid, access_key, platform)`；
- `TWClient`：台服，构造参数 `(short_udid, udid, viewer_id)`；
- `get_access_key(bili_account, bili_password, qq_id, notifier=...)`：B站帐密换 `(uid, access_key)`，需要时自动过码；
- `check_client(client)`：拉一次 `load_index`，网络错误重试 3 次；
- `configure(...)`：数据目录、版本号、过码配置、通知回调；不调用也能用默认值（`~/.pcr_client`）。

`pcr_client` **不 import hoshino / nonebot**，协议与 bot 解耦。`httpx.AsyncClient` 用惰性创建，避免 import 阶段被代理环境变量（如 `socks://`）打断。

### pcr_account：多账号与会话

```python
from pcr_account import AccountService, AccountSettings

settings = AccountSettings.load("/var/lib/pcr-account")
service = AccountService(settings)
await service.init()

qq = 123456789
account = await service.default_account(qq)
client = await service.query(account)

# 绑定
outcome = await service.bind_by_password(qq, "bili_user", "bili_pass")
print(outcome.text())

# 监控类指令选号：空字符串 = 默认账号
account, error = await service.select_account(qq, "2")
```

低层 API 也可以单独用：

```python
from pcr_account import AccountStore, ClientSession

store = AccountStore("data/pcr_account.db")
await store.create_all()
session = ClientSession(store)
try:
    client = await session.query(account)
finally:
    await store.close()
```

`AccountStore` 负责：

- 多账号 upsert：按显式 id、`(服务器, 游戏ID)`、`(服务器, uid)` 匹配；
- 默认账号：`is_default`，删掉默认账号时自动提升下一个；
- 续期凭据：`RefreshAccount`，解绑最后一个引用它的账号时自动清理；
- 旧库导入：`import_legacy(path)`。

## 设计说明

- **存储平台 vs 登录平台**：`Platform`（B服 0 / 渠道服 1 / 台服 2）只用于账号库；游戏请求头里的 `GamePlatform` 是 `"2"` / `"4"`。两者不要混用。
- **独立数据库**：pcr-account 用 `pcr_account.db`，kanna / autopcr 各自保留业务库，避免多个插件对同一个 SQLite 文件抢写锁。
- **per-QQ 账号 vs 单账号配置**：pcr-query / pcrjjc2 是单账号 `config.json`，只需要 `pcr_client`；`pcr_account` 的 per-QQ 模型是给 bot 用的。
- **过码通知注入**：库不直接发 QQ 消息；插件把 `private_send` 作为 `notifier` 注入。

## 测试

```bash
pytest -q
```

测试覆盖：

- 账号文本、选号、解绑目标解析；
- 多账号 / 默认账号 / 续期凭据 / 旧库导入；
- 绑定编排、解绑、切换默认、上传文件；
- 登录缓存与 access_key 过期续期；
- `pcr_client` 的纯逻辑（版本缓存、过码配置、服务器选择、`check_client` 重试）；
- 库不 import hoshino / nonebot 的隔离测试。

## 后续

这个仓库先完成 `pcr_client` + `pcr_account` 的抽取和 Hoshino 插件壳。尚未做的：

1. kanna 改成 `from pcr_account import ...`，删掉自己的 `login.py` 和账号表；
2. pcr-query 改用 `pcr_client`；
3. autopcr 适配层：只从 `pcr_account` 取凭据，保留 autopcr 自己的 `pcrclient` / `datamgr`；
4. 等 API 稳定后再考虑把 `pcr_client` 拆成独立仓库/独立发行版。

## License

本项目以 **GNU Affero General Public License v3.0（AGPL-3.0-only）** 发布，全文见 [LICENSE](LICENSE)，上游来源与许可证说明见 [NOTICE](NOTICE)。

为什么不使用 MIT：

- `kanna_connection_redive`（第一版）使用 GPL-3.0；
- `kanna_connection_redive_2` 本身没有 LICENSE 文件，但它是第一版的衍生项目，按 GPL-3.0 的 copyleft 义务处理；
- 协议/登录栈与 `pcrjjc2`（AGPL-3.0）同源；
- `autopcr` 使用 CC BY-NC-SA 4.0，其 NonCommercial 条款与 AGPL 不兼容，因此本项目只把 autopcr 当参考，不直接并入其 `core/sdk` 代码。

MIT 与上述 GPL/AGPL 代码不兼容，也不能覆盖 kanna_connection_redive_2 中其他贡献者的代码。AGPLv3 可以与 GPLv3 组合，并且与本项目“网络服务 + bot”的使用场景、以及 pcr-query 的许可证保持一致。

以上为项目内的许可证说明，不构成法律意见；再分发前请自行确认上游贡献者的授权。

