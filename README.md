# pcr-account

公主连结账号与登录核心。从 [kanna_connection_redive_2](https://github.com/SonderXiaoming/kanna_connection_redive_2) 的 `login.py` + `client/` + 账号 DAL 抽取而来，目标是让 **kanna / pcr-query / autopcr 适配层** 共用同一套账号与登录能力。

仓库里有两个可独立发布、独立安装的顶层包，外面套一个很薄的 Hoshino 插件壳：

```text
pcr-account/
├── __init__.py          # Hoshino 插件入口（壳）：只 import 已安装的 pcr_account
├── service.py           # Service("账号管理") + 绑定/查看/切换默认/解绑/上传文件/台服引继绑定/重登pcr 指令
├── lib/
│   ├── pcr_client/      # 纯协议层：B站 SDK 登录 + 游戏客户端（不 import bot 框架）
│   └── pcr_account/     # 账号层：多账号、默认账号、续期、登录会话（不 import bot 框架）
├── tests/               # pytest / unittest（含功能测试）
├── pyproject.toml       # 打包 pcr-account 发行版（版本号唯一来源）
└── requirements.txt
```

> 为什么库放在 `lib/`：Hoshino 的插件加载器会把插件目录下每个带 `__init__.py` 的子包当成子插件导入。放在没有 `__init__.py` 的 `lib/` 里，既能 `import pcr_client`，又不会被重复导入成 `hoshino.modules.pcr_account.pcr_client`。
>
> 插件壳不再把 `lib/` 注入 `sys.path`，也不在 import 阶段改写 `PCR_ACCOUNT_DATA_DIR`；它和 kanna / pcr-query 一样，只 import **按版本安装好的** `pcr-account` 包。这样不会出现「venv 里装了一个版本、仓库目录里又跑另一份」的双来源问题。

## 安装

### 按版本安装（推荐）

发版以 Git tag 为准（版本号见 `pyproject.toml`，当前为 `0.3.4`）：

```bash
# 在 HoshinoBot（或任何消费方）的 venv 里：
pip install "pcr-account @ git+https://github.com/cofedream/pcr-account.git@v0.3.4"
```

- **始终 pin 到 tag，不要写 `@main`**：tag 不可变，`pip freeze` 可复现；`@main` 还会遇到「版本号没变，pip 认为已满足不去拉新提交」的问题。
- 需要 `pcr_client` 的插件（如 pcr-query）和需要 `pcr_account` 的插件（如 kanna）安装的是同一个 `pcr-account` 发行版，进程里只装一份。
- 未安装时，其他插件 `from pcr_account import ...` 会直接 `ModuleNotFoundError`，而不是悄悄落到某个仓库副本上。
- 后续如果发布到 PyPI，可以改用 `pcr-account==0.3.4`，语义相同。

### 本地开发 / 作为 Hoshino 插件部署

```bash
# 在仓库根目录，本地开发用 editable：
pip install -e ".[dev]"

# 部署插件壳（Hoshino 侧）：
cd HoshinoBot/hoshino/modules
git clone <repo-url> pcr-account    # 或 symlink 到已有 checkout
```

然后在 Hoshino 的 `config.py` 里把插件目录名加进 `MODULES_ON`（与目录名一致，例如 `"pcr-account"`）。壳本身不携带依赖解析逻辑，**部署前必须先在 bot 的 venv 里按上面的方式装好某个版本的 `pcr-account`**；运行时依赖（httpx / msgpack / pycryptodome / loguru / SQLAlchemy / sqlmodel / aiosqlite）会随发行版一起安装。

### 作为库（pcr-query、独立脚本）

安装后可以直接：

```python
from pcr_client import BCRClient, Platform, check_client, configure
from pcr_account import AccountService, AccountSettings
```

## 数据目录

账号库、游戏版本缓存、过码 token 都不写在包目录里。默认放在 `~/.pcr_account`：

```text
pcr_account/
├── pcr_account.db       # 账号库（account + refreshaccount 两张表）
├── token.json           # 可选：路路 / 怡宝过码 token
└── version.txt          # 国服（B服 / 渠道服）游戏版本号缓存，登录时自动更新；台服不读写
```

`version.txt` 只缓存 B服 / 渠道服的 APP-VER。台服的 APP-VER 由 `configure(tw_version=...)` 单独设置（默认 `DEFAULT_TW_VERSION`），既不读取也不写入 `version.txt`，因此国服版本更新不会连带改坏台服请求头。

可以用环境变量覆盖：

| 变量 | 作用 |
| --- | --- |
| `PCR_ACCOUNT_DATA_DIR` | 账号插件的统一数据目录 |
| `PCR_ACCOUNT_DB` | 账号库文件路径 |
| `PCR_ACCOUNT_LEGACY_DB` | kanna 旧 `data.db` 路径，首次启动且新库为空时导入 |

插件壳不再在 import 时改写 `PCR_ACCOUNT_DATA_DIR`；**多个插件要共享账号库时，必须在部署环境里显式设置 `PCR_ACCOUNT_DATA_DIR`**（例如写在 HoshinoBot 的环境里），否则会各自落到 `~/.pcr_account`。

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
【台引继绑定账号 玩家ID 引继密码】台服（玩家 ID + 引继密码，建议私聊使用）
【查看绑定账号】
【切换默认账号 序号】
【重登pcr】强制重登默认账号（会顶掉正在游戏的你）
【解绑账号 服务器或序号】
```

- 同一个 QQ 可以绑多个账号，同一服务器也可以绑多个；
- 绑定指令末尾加「默认」可把它设为默认账号；第一个绑定的账号自动成为默认；
- 台服支持两种绑定：旧的 `台绑定账号 short_udid udid viewer_id` 三要素绑定继续可用，直登不会换绑 UDID；`台引继绑定账号 玩家ID 引继密码 [默认]` 用「玩家 ID + 引继密码」走引继登录，成功后保存本次引继得到的新三要素；
- `台引继绑定账号` 只注册这一个名字，没有别名；参数个数不对时返回帮助文本。引继密码等同于账号凭据，**只用于本次引继登录，不写入账号库、日志或异常文案**；绑定成功后账号库里保存的是新三要素，不包含引继密码。指令文本会经过聊天平台，**建议私聊使用**，避免引继密码留在群聊记录里；
- **每次成功引继都会创建新的 UDID 并把目标账号引继过去，旧的 `short_udid` / `udid` 三要素随即失效**；同一游戏角色在其他 QQ 或插件里保存的旧三要素也会失效，需要重新绑定。失败时若提示「引继可能已完成，请用同一引继码重试」，说明引继可能已经换绑，请用**同一引继码（引继密码）**重试，不要以为绑定没有发生；
- 也支持上传 `v2.playerprefs` / `base.track` 文件绑定；台服 PlayerPrefs 的当前格式（`VIEWER_ID_lowBits` / `_highBits`、`SHORT_UDID_lowBits` / `_highBits`、`UDID`、`TW_SERVER_ID`）会被正确还原为三要素，旧的直接 `VIEWER_ID` / `SHORT_UDID` 格式也兼容；
- 私聊和群里都可以用，账号信息建议私聊查看。
- `【重登pcr】` 只操作发送者的**默认账号**，群聊和私聊都能用；它是顶号后的人工恢复入口，会**强制重登**并可能顶掉正在游戏的你，不做二次确认。只注册 `重登pcr` 这一个名字，没有 `登录` / `重登` / `重新登录` 别名；帮助文本在账号管理里，不单独提供帮助指令。

服务器名认：`B服 / 官服 / B站 / 渠道服 / 渠道 / 台服 / 台 / qu / tw`，也认序号。

## 库 API

### pcr_client：协议与登录

```python
from pcr_client import (
    BCRClient,
    TWClient,
    TWLoginCredentials,
    TWLoginResult,
    Platform,
    check_client,
    configure,
    get_access_key,
    login_tw_with_transition_code,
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

- `BCRClient`：B服 / 渠道服，构造参数 `(uid, access_key, platform, channel=1, version=None)`；`platform` 是账号库的服务器编号（B服 0 / 渠道服 1），`channel` 会透传给游戏 `sdk_login`，`version` 可覆盖这个客户端的 `APP-VER`；
- `TWClient`：台服三要素直登，构造参数 `(short_udid, udid, viewer_id, *, server_id=None, http_client=None)`；`server_id` 不传时按 `viewer_id` 首位推断，`http_client` 可注入测试替身 / 共享连接池。`APP-VER` 读台服独立配置 `tw_version`（默认 `DEFAULT_TW_VERSION`），不跟随国服版本；HTTPS 正常校验 TLS 证书；
- `get_access_key(bili_account, bili_password, qq_id, notifier=..., device=...)`：B站帐密换 `(uid, access_key)`，需要时自动过码；`device` 可选，用来覆盖 SDK 登录请求体里的设备指纹（imei / udid / android_id / mac / buvid / model / dp 等）；
- `check_client(client)`：拉一次 `load_index`，网络错误重试 3 次；
- 游戏维护：`callapi` 在 `server_error` 分支**先判维护**（`result_code` 101 或 2700–2999，或 `server_error.title`/`message` 含「维护」），命中时抛 `MaintenanceError`（`open_time` 有值时文案为 `游戏维护中，预计 {open_time} 开服`，否则 `游戏正在维护中，请耐心等待维护完成。`），不标记会话失效、不把共享登录会话标 `invalidated`，只记 WARNING；`is_maintenance(result_code, title="", message="")` 是同一套判定的公开函数，`check_dangerous` 兜底也先判维护，不会转成 `NeedRefreshError`；
- `configure(...)`：数据目录、版本号（`version` 只影响国服，`tw_version` 只影响台服）、过码配置、通知回调；不调用也能用默认值（`~/.pcr_client`）。

`pcr_client` **不 import hoshino / nonebot**，协议与 bot 解耦。`httpx.AsyncClient` 用惰性创建，避免 import 阶段被代理环境变量（如 `socks://`）打断。

#### 台服：三要素直登与引继登录

台服支持两种登录方式：

- **三要素直登**：已有 `short_udid` / `udid` / `viewer_id` 时继续用 `TWClient(short_udid, udid, viewer_id)` + `await client.login()`，接口与用法保持兼容，不会换绑 UDID；台服请求头、SID 滚动与 TLS 校验按当前协议修正。
- **玩家 ID + 引继密码**：没有可用三要素时用 `login_tw_with_transition_code`。协议层用新生成的 UDID 完成游客注册，再把目标账号引继到这个 UDID，最后以目标账号拉一次 `load_index` 复核。

```python
from pcr_client import login_tw_with_transition_code

result = await login_tw_with_transition_code(viewer_id, transfer_password)
result.credentials   # TWLoginCredentials：本次引继后的新三要素
result.client        # 已完成目标 /load/index 的 TWClient
result.index         # 目标账号的 LoadIndexResponse
```

- 签名：`login_tw_with_transition_code(viewer_id, transfer_password, *, server_id=None, udid_factory=None, http_client=None)`；`viewer_id` 接受 6-12 位数字的 `str` 或 `int`；`server_id` 不传时按玩家 ID 首位推断（1-4），`udid_factory` / `http_client` 主要供测试注入；
- 每次成功调用都会创建**新的 UDID** 并把目标账号引继过去，旧三要素随即失效。返回的 `TWLoginCredentials` 就是新三要素（`udid` 为 32 位小写 hex、`short_udid`、整数 `viewer_id`）；
- 返回的 `TWLoginResult` **可以直接喂给账号层**：`credentials` 就是账号库要存的三要素，`client` 已经用目标账号会话完成 `load_index`，`index` 已解析为 `LoadIndexResponse`；账号层只需登记这份会话，**不要再次登录或 `check_client`**，否则会再引继一次、再次换绑 UDID。`AccountService.bind_by_tw_transition` 就是这样复用的；
- 引继密码只用于本次请求：只以协议要求的摘要形式进入请求体，不写入日志、异常文案或返回值，也不落库；
- 失败语义：参数或 UDID 校验失败抛 `ValueError`，维护抛 `MaintenanceError`，业务失败抛 `ApiException`，网络 / HTTP 失败沿用 `DetailHttpError`。引继码错误或账号状态异常会得到可读文案；`result_code=208`（连续快速引继）提示稍后使用同一引继码重试。引继提交之后的任何失败，包括复核时 `now_viewer_id` / `viewer_id` 与目标不一致、维护、网络错误，都会带上「引继可能已完成，请用同一引继码重试」，异常上另有 `chain_submitted=True`；
- 版本与 TLS：台服 APP-VER 由 `configure(tw_version="...")` 独立覆盖，默认 `DEFAULT_TW_VERSION`，不读 `version.txt`；游客阶段与登录阶段的 RES-VER、Unity 版本由台服常量维护；台服请求走标准 HTTPS 并校验 TLS 证书。
- 台服没有类似 B 服 `access_key` 的独立可复用令牌：可复用的登录凭据就是 `udid` / `viewer_id` / `short_udid` 三要素。`SID` 是每个会话按 `viewer_id`、`udid` 和盐值派生的会话头（并随响应 `sid` 滚动），不作为持久令牌保存。
- 从 Android PlayerPrefs 提取时，可用 `decode_tw_playerprefs(content)`（`pcr_client` 顶层导出）得到 `udid`（32 位小写 hex）、`short_udid`、`viewer_id` 和 `server_id`；它同时兼容当前 `*_lowBits/_highBits` 格式和旧的直接字段格式，并供 `parse_playerprefs()` / 上传文件绑定直接使用。返回内容等同登录凭据，不要写入日志或提交到仓库。

#### 好友协议（B服 / 渠道服）

`BaseClient`（`BCRClient` 的基类）提供好友协议便捷方法，按现有的 `callapi` + `parse_obj` 模式转发并返回对应响应模型：

| 方法 | 端点 | 请求参数 |
| --- | --- | --- |
| `friend_list()` | `friend/friend_list` | — |
| `friend_pending_list()` | `friend/pending_list` | — |
| `friend_request_list()` | `friend/request_list` | — |
| `friend_request(target_viewer_id)` | `friend/request` | `target_viewer_id` |
| `friend_accept(target_viewer_id)` | `friend/accept` | `target_viewer_id` |
| `friend_reject(target_viewer_id)` | `friend/reject` | `target_viewer_id` |
| `friend_cancel(target_viewer_id)` | `friend/cancel` | `target_viewer_id` |
| `friend_remove(target_viewer_id)` | `friend/remove` | `target_viewer_id` |

- 响应模型复用已有的 `FriendInfo`、`CampaignTarget`、`UnitDataForView`；五个写操作（`friend/request` 除外，它解析 `favorite_unit`）的响应为空模型。
- 写操作成功时服务端 `data` 可能为空（`[]` 或 `{}`，实测 `friend/remove` 如此）。`callapi` 在 `result_code=1` 时把空 `data` 当正常空响应返回 `{}`，不再抛 `NoneResponseError` 误报网络异常；非成功码的空 `data` 仍按无响应处理。
- `friend/pending_list` / `friend/request_list` 的收发方向与真实响应字段尚未在 B 服验证；协议层只按 autopcr 的生成模型解析字段，不承诺未确认的字段语义。
- 台服未验证。好友功能只支持 B服 / 渠道服，平台限制由 `pcr-friends` 插件负责，`pcr_client` 的好友方法不额外做平台分支。
- 只包含上述查询与写操作端点，不包含 `friend/search`、好友对战、好友任务等范围外协议。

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

# 台服引继绑定：玩家 ID + 引继密码，返回 BindOutcome
outcome = await service.bind_by_tw_transition(qq, "100000001", transfer_password)

# 监控类指令选号：空字符串 = 默认账号
account, error = await service.select_account(qq, "2")
```

#### 台服绑定与引继

- 三要素绑定 `bind_by_tw(user_id, short_udid, udid, viewer_id, want_default=False)` 仍按原方式保存，可直接用于直登；旧的三要素绑定继续可用。
- 引继绑定 `bind_by_tw_transition(user_id, viewer_id, transfer_password, want_default=False)` 先调 `login_tw_with_transition_code` 完成引继登录；成功后把 `result.credentials` 的 `short_udid` / `udid` / `viewer_id` 存为新三要素，并用 `ClientSession.remember` 直接登记 `result.client` 和 `result.index`，不再二次登录或 `check_client`——每次引继都会换绑新 UDID，二次登录会把刚绑好的账号再换到另一个 UDID 上。返回既有的 `BindOutcome`。
- 引继密码只用于本次请求：不写入 `account` / `refreshaccount` 表，不写日志、不进异常文案，也不出现在返回值里；同一 `viewer_id` 的旧记录若残留续期凭据会被清掉（引继绑定没有可续期的帐密）。账号库里保存的只有新三要素。
- 每次成功引继都会创建新的 UDID 并把目标账号引继过去，旧三要素随即失效。同一 QQ 重复绑定同一 `viewer_id` 是原地更新；其他 QQ 或插件里保存的旧三要素不会自动更新，也会失效，需要重新绑定（三要素或引继）。
- 失败时不新增、不改写账号库，也不替换已有缓存会话。引继提交后的复核失败会提示「引继可能已完成，请用同一引继码重试」——这时账号可能已经换绑到新 UDID，请用**同一引继码（引继密码）**重试，重试成功同样会生成新的 UDID。失败文案已脱敏，不会回显引继密码。
- 账号层把协议异常包装为 `BindError`，文案可直接展示；`台引继绑定账号` 指令对 `BindError` 不打印 traceback，未预期异常仍记日志。台服不参与 B服 / 渠道服的共享登录会话，引继绑定只复用 `ClientSession` 的进程内缓存；进程重启后按保存的新三要素重新直登。

#### 登录缓存与「顶号」保护

- 登录成功后客户端按 `(游戏ID, 服务器)` 缓存在进程内，`verify_ttl`（默认 300 秒）内直接复用，**不再请求游戏服**。以前每条指令都会拉一次完整的 `load_index`，现在最多每 5 分钟一次。
- 超过 TTL 才做一次探活；探活遇到网络错误时保留缓存、不登录，把客户端直接交给调用方。
- 玩家自己登录游戏会让机器人的会话失效（服务端返回 201 / 4 / 6002，或消息里带「回到标题界面」）。这时 `query()` **不会自动登录**，而是抛 `SessionTakenOverError`——自动登录会把正在游戏的玩家踢下线。
- 游戏维护**不是会话失效**：维护期间 `callapi` 抛 `MaintenanceError`，不会置 `session_invalid`、不会把共享登录会话标成 `invalidated`，`query()`/`login()` 也不会调用 `get_access_key` 续期或触发过码，异常原样上抛给调用方。维护判定看 `tool/sdk_login` 等响应的 `result_code`（101、2700–2999）或「维护」文案；`source_ini/get_maintenance_status` 在维护期间不一定返回 `maintenance_message`（`login_stop` 也可能为 0），所以不能只依赖它。`check_maintenance()` 的文案里没有开服时间时抛通用文案的 `MaintenanceError`，不会崩溃。
- 每天 5:00 的每日重置也会让旧会话失效，但那是游戏本身的重置：登录时记下 `load_index` 的 `daily_reset_time`，到点后按原流程登录，不会顶掉玩家。
- 明确要**强制重登**（可能把玩家顶号）的调用方传 `is_force=True`（绑定、用户主动发起的监控启动等）；进程重启后内存缓存丢失，第一次查询会按正常流程登录。
- B服 / 渠道服的登录会话同时登记在**共享登录会话**里（见下节）。共享会话有效时，`query()` 直接创建或复用 `BCRClient` 并采用共享会话，不执行 B 站登录或完整游戏登录；登录成功后发布会话头、`viewer_id`、`expires_at` 并清除 `invalidated`。顶号时共享会话也会被标记 `invalidated`。
- 自定义 TTL 可以注入会话对象：

```python
from pcr_account import (
    AccountService,
    AccountSettings,
    AccountStore,
    ClientSession,
)

settings = AccountSettings.load("/var/lib/pcr-account")
store = AccountStore(settings.db_path)
await store.create_all()
session = ClientSession(store, verify_ttl=600)
service = AccountService(settings, store=store, session=session)
```

#### 共享登录会话（B服 / 渠道服）

同一进程内的多个插件（kanna 的监控、autopcr 的定时任务等）对同一个**游戏角色**共用一份**共享登录会话**。它由 `AccountService` 实例创建并注入其 `ClientSession`：通过 `get_ready_service()` 取进程级单例的插件看到同一份；独立创建的 `AccountService` 互相隔离。台服 `TWClient`、独立使用的 `pcr_client` 不参与。

- 键是 `(viewer_id, platform)`；登录前 `viewer_id` 尚不可知时用临时键串行，拿到 `viewer_id` 后合并到正式键。已在临时键上等待的请求/登录拿到锁后会解析到正式键，不会重复登录。
- 保存的会话状态：`SID`（已 MD5 的请求头值）、`REQUEST-ID`、`DEVICE-ID`、`APP-VER`、`MANIFEST-VER`、`RES-KEY`，以及 `viewer_id`、`expires_at`、`invalidated`。
- 每份共享会话有一把可重入的异步锁：请求在锁内「**采用** → 发送 → **发布**」，登录在锁内「检查 → 登录 → 发布」。登录任务里的嵌套请求可以重入锁，不会自锁；登录进行中的嵌套请求不采用/发布中间状态，所以登录失败不会把共享会话误标为有效。
- 登录权还在服务器范围内串行（同一服务器同一时刻只有一次登录）。登录前 `viewer_id` 未知，临时键无法提前对应到正式键；按服务器排队后，临时键登录与正式键登录不会并发，后取得登录权的一方会重新检查是否已有有效会话，不会做第二次登录。
- 共享会话有效时，`query()` 不完整登录；有响应后由绑定的 `BCRClient` 自动采用/回写。没有共享会话、或每日重置后 `expires_at` 已过时，按原流程在登录锁内登录并发布新会话（即使之前带 `invalidated`，每日重置后的登录也会清除它）。
- **顶号**（201 / 4 / 6002、「回到标题界面」、探活失败且未到每日重置）会把共享会话标记 `invalidated`。默认 `query()` 抛 `SessionTakenOverError` 且不自动登录（不**强制重登**）；`is_force=True` 允许**强制重登**并发布新会话。网络错误保留共享会话、不标记失效、不登录。**维护**（`MaintenanceError`）不标记失效、不登录、不续期，共享会话保持原样。
- 解绑账号（`forget`）只清该账号自己的本地缓存与临时键别名，**不会**清掉整个游戏角色的共享会话（同一角色可能还被其他 QQ / 插件共用）；`AccountService.close()` 清空全部共享会话。共享会话只在进程内，不落盘、不跨进程。

只读判断（例如 support_query 的后台刷新、kanna 的 `live_session`）不触发登录：

```python
snapshot = service.shared_session(account)  # 或 service.shared_sessions.snapshot(viewer_id, platform)
if snapshot is not None and snapshot.is_valid():
    # 会话有效：可以读取/采用
    ...
elif snapshot is not None and snapshot.invalidated and not snapshot.is_expired():
    # 被顶号：非显式自动任务应快速失败，不要自动登录
    ...
# 没有会话、已过期：后台任务跳过；前台查询/显式动作再走 service.query(account)
```

后台任务要真正“不触发登录”时，用只读查询 `await service.query_existing(account)`（或 `ClientSession.query_existing`）：共享会话有效时返回采用它的客户端，没有有效会话时返回 `None`，绝不登录、也不发探活请求。`support_query` 的定时 BOX 刷新就用它，因此不会在“检查有效”之后、取客户端之前跨过每日重置而意外登录。

`SharedSessionState`（快照）字段：`viewer_id`、`platform`、`headers`、`expires_at`、`invalidated`，方法 `is_valid(now=None)`、`is_expired(now=None)`。快照是副本，修改它不会影响共享会话。

##### 给外部客户端（例如 autopcr 自己的协议客户端）的通用接口

不依赖 `BCRClient` 类型。外部客户端在自己的每个请求中采用/发布；登录时取得登录权，检查后决定是否跳过登录。`pcr_account.SharedSessions` 就是 `service.shared_sessions`。

```python
from pcr_account import get_ready_service
from pcr_account.shared_session import expires_at_from_daily_reset

service = await get_ready_service()
shared = service.shared_sessions

platform = account.platform  # 账号库的服务器编号：B服 0 / 渠道服 1
viewer_id = account.viewer_id
key = shared.key(viewer_id, platform)        # 正式键 (viewer_id, platform)
# 登录前 viewer_id 未知时用临时键；发布带 viewer_id 后自动合并到正式键
key = shared.pending_key(platform, account.account)

# 请求：锁内 采用 -> 发送 -> 发布
async with shared.request(key) as lease:
    lease.adopt(client.headers)              # 只覆盖 SESSION_HEADER_NAMES 里的会话头
    if lease.viewer_id is not None:
        client.viewer_id = lease.viewer_id
    response_headers = await client.send_request(...)   # 客户端自己的发送逻辑
    client.headers.update(convert_headers(response_headers))  # 转换成 SID/REQUEST-ID 等会话头
    lease.publish(client.headers, replace=True)          # 错误响应只要带了新头也回写
    # 会话失效响应（201/4/6002、回到标题界面）时：
    # lease.invalidate()

# 登录权：锁内 检查 -> 登录 -> 发布
async with shared.login(key) as lease:
    state = lease.session
    if state is not None and state.is_valid():
        # 复用：采用 state.headers；跳过完整 B 站/SDK 登录（仍按需做初始化请求）
        client.headers.update(state.headers)
    elif state is not None and state.invalidated and not state.is_expired():
        # 顶号：调用方按策略决定快速失败，或由显式动作/到点定时任务强制重登
        ...
    else:
        # 登录过程中的嵌套请求用 shared.request(key) 或绑定好的客户端钩子，
        # 不会死锁，也不会发布中间状态。
        viewer_id = await do_login(...)       # 使用发起登录的插件自己的验证码通道
        lease.publish(
            client.headers,
            viewer_id=viewer_id,
            expires_at=expires_at_from_daily_reset(index.daily_reset_time),
            replace=True,
        )
        # 临时键已合并到正式键：lease.key 现在是 (viewer_id, platform)
        key = lease.key
```

`SharedSessions` 的主要接口：

| 接口 | 作用 |
| --- | --- |
| `key(viewer_id, platform)` / `pending_key(platform, identifier)` | 正式键 / 登录前临时键 |
| `snapshot(viewer_id, platform)` / `snapshot_key(key)` | 只读快照或 `None`；不登录、不请求游戏服 |
| `is_valid(viewer_id, platform)` | 是否有有效共享会话 |
| `request(key)` | 请求作用域的异步上下文管理器，得到租约：`adopt()` / `publish()` / `invalidate()` / `viewer_id` / `headers` / `invalidated` |
| `login(key)` | 登录权作用域的异步上下文管理器，得到租约：`session`（检查）、`publish(...)`、`key` |
| `attach(key)` | 生成给 `BCRClient.bind_shared_session(...)` 使用的请求钩子；`BCRClient` 每次 `callapi` 自动采用/回写 |
| `record(key, headers, viewer_id=..., expires_at=...)` | 同步登记已确认成功的会话（`remember` 这类同步入口用）；不会用不同的旧 `SID` 覆盖更新会话，默认不清 `invalidated`；正常流程优先用 `request`/`login` |

自己持有 `BCRClient` 时，也可以只绑定请求钩子，让每个请求自动采用/回写：

```python
client = BCRClient(uid, access_key, platform)
client.bind_shared_session(shared.attach(shared.key(viewer_id, platform)))
```

登录成功后如果键从临时键变成正式键，记得重新 `bind`（或直接用 `shared.attach(lease.key)`）。`lease.publish()` 的 `viewer_id` 用于临时键合并；`replace=True` 用传入的会话头替换旧会话头，`replace=False` 只更新给出的键。`publish(headers=None, ...)` 可以只更新 `expires_at` 等元数据。默认登录发布清除 `invalidated`，请求发布保留它；可用 `clear_invalidated=` 显式覆盖。`record()` 是同步入口，无法等锁，所以只做状态保护：已有不同 `SID` 时拒绝旧会话覆盖（`force=True` 才允许强制替换），默认也不清 `invalidated`。

#### 多插件共享登录（进程级单例）

上面直接 `AccountService(...)` 是独立实例。多个插件要共享账号库和已登录客户端，用 `pcr_account.runtime` 的进程级单例：

同一进程里如果每个插件都 `AccountService(...)`，账号库虽然是同一个 SQLite 文件，但每个插件会有自己的 engine 和登录缓存，同一个账号可能被重复登录。

```python
from pcr_account import get_ready_service

# 不要在 import 阶段调用；放到 on_startup 或指令处理函数里。
service = await get_ready_service()
account, error = await service.select_account(qq, "")
client = await service.query(account)
```

- `pcr_account.runtime` 里只有一个 `AccountService`，所有插件共用同一个 `AccountStore`（engine）、`ClientSession`（已登录客户端缓存）和 `SharedSessions`（共享登录会话），不会重复登录同一个账号，也不会互相顶掉会话。
- 过码通知也共用：pcr-account 插件壳已经注入 `private_send`，其他插件不用再注入。
- 第一次 `configure_service()` 决定数据目录；之后传入不同目录会抛 `RuntimeError`，避免两个插件各连一个库还以为在共享。
- 不要在 `import` 阶段调用 `get_service()` / `get_ready_service()` / `configure_service()`；放到 `on_startup` 或指令处理函数里。
- 所有插件必须 import **同一份**安装好的 `pcr_account`，不要把库再 vendor 一份到插件目录里，否则 `runtime` 单例也会各有一份。
- 只在**单进程**内有效。多进程部署需要外部共享存储，当前不支持。
- 不要用 `AccountService(...)` 再建独立实例来“共享”；那会绕过单例，回到各自缓存和各自共享会话。脚本/测试里需要独立实例时除外。

非 Hoshino 的独立进程可以自己初始化单例：

```python
from pcr_account import AccountSettings, configure_service

service = configure_service(AccountSettings.load("/var/lib/pcr-account"))
await service.init()
```

kanna 已经按这个模式迁移：`login.py`、`client/` 和账号表都删掉了，业务模块只保留
一个 `account.query` 兼容壳，子模块不用改：

```python
# kanna/account.py
from pcr_account import get_ready_service

async def query(account, is_force=False):
    service = await get_ready_service()
    return await service.query(account, is_force)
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
- **进程级单例**：`pcr_account.runtime` 让多个插件共享同一个 `AccountService`（账号库、登录缓存、共享登录会话、过码通知）。直接 `AccountService(...)` 仍是独立实例，适合脚本和测试；独立实例的共享登录会话也互相隔离。
- **共享登录会话**：同一**游戏角色**的会话状态由 `AccountService` 实例内的 `SharedSessions` 持有，按 `(viewer_id, platform)` 共享，见 ADR 0001 / 0003。各插件仍保留自己的客户端与登录实现；只共享会话头、`viewer_id`、`expires_at`、`invalidated` 与串行锁。共享会话只在进程内，不落盘、不跨进程（见 ADR 0003）。
- **会话失效不自动登录**：玩家自己登录游戏会顶掉机器人的会话。`query()` 只做缓存/共享会话复用和 TTL 探活，检测到会话失效就抛 `SessionTakenOverError`；只有显式 `is_force=True` 才会**强制重登**，避免把玩家踢下线。每日 5:00 的重置是例外，到 `daily_reset_time` 会按原流程登录；每日重置后的过期会话即使带 `invalidated` 也允许安全登录并清除失效标记（见 ADR 0004）。顶号后的重登策略（显式动作、到点定时任务、非定时自动重试）由调用方按 ADR 0004 决定。
- **`重登pcr` 是人工恢复入口**：账号管理插件壳注册的唯一强制重登指令，只解析发送者的默认账号并调用 `AccountService.query(account, is_force=True)`；群聊走 Service 全匹配触发器，私聊走全局 `on_command`。成功与失败都给用户可见反馈，失败详情写日志；无绑定账号时只提示绑定，不调用登录。它可能把正在游戏的你**顶号**，这是用户显式发起该指令时接受的代价。
- **台服引继绑定**：`login_tw_with_transition_code` 每次都用新 UDID 把目标账号引继过来，所以「成功一次 = 换绑一次」；账号层复用协议层返回的会话而不重登，避免重复换绑。引继密码只作本次请求的输入，不进入任何持久化、日志或异常文案；引继提交后的复核失败会提示用同一引继码重试，因为失败时换绑可能已经发生。
- **台服版本与 TLS**：台服 APP-VER 由 `tw_version` 独立配置（默认 `DEFAULT_TW_VERSION`），不读写国服 `version.txt`；台服请求使用标准 HTTPS 并校验 TLS 证书，不再关闭证书验证。
- **凭据续期与会话登录是两回事**：`access_key` 过期由保存的 B 站账密自动续期并写回数据库；会话失效则交给调用方决定要不要**强制重登**（顶号）。
- **per-QQ 账号 vs 单账号配置**：pcr-query / pcrjjc2 是单账号 `config.json`，只需要 `pcr_client`；`pcr_account` 的 per-QQ 模型是给 bot 用的。
- **过码通知注入**：库不直接发 QQ 消息；插件把 `private_send` 作为 `notifier` 注入。共享单例时只需要 pcr-account 插件壳注入一次。

## 开发

```bash
cd /path/to/pcr-account
python -m venv .venv
. .venv/bin/activate
pip install -e ".[dev]"
pytest -q
```

- 需要 Python >= 3.10。
- `lib/` 下的 `pcr_client` / `pcr_account` 不 import hoshino / nonebot；测试里有隔离断言，新增代码别破坏它。
- 默认测试不联网：登录、协议、过码都用 fake / mock 覆盖。
- 真实功能测试单独一组，默认跳过：

```bash
# 本地 SQLite 账号生命周期（真实读写数据目录、重开进程恢复）
PCR_ACCOUNT_FUNCTIONAL=1 pytest -m functional -q

# 再加真实账号凭据时，会额外跑 B 服登录探活（不提供则自动跳过该用例）
PCR_ACCOUNT_FUNCTIONAL=1 PCR_FUNCTIONAL_UID=... PCR_FUNCTIONAL_ACCESS_KEY=... \
  pytest -m functional -q
```

- 单独跑某个文件：`pytest tests/test_runtime.py -q`。

### 版本与发布

版本号只在 `pyproject.toml` 的 `[project] version` 维护；发版流程：

1. 更新 `pyproject.toml` 的版本号（遵循 SemVer：破坏性改动升 minor、修复升 patch，0.x 阶段 minor 也可能不兼容），更新 `CHANGELOG.md`；
2. `pytest -q` 与 `PCR_ACCOUNT_FUNCTIONAL=1 pytest -m functional -q` 通过；
3. 提交并打 annotated tag：`git tag -a v0.3.4 -m "pcr-account 0.3.4"`；
4. 推送 `main` 和 tag：`git push origin main --follow-tags`；
5. 消费方按 tag 安装：`pip install "pcr-account @ git+https://github.com/cofedream/pcr-account.git@v0.3.4"`。

其他项目依赖本仓库时，**用仓库地址 + 版本 tag，不要用相对路径或 `@main`**：

```text
pcr-account @ git+https://github.com/cofedream/pcr-account.git@v0.3.4
```

本地开发需要改 pcr-account 时，再在目标项目的 venv 里用 `pip install -e /path/to/pcr-account` 覆盖；不要把 `-e ../pcr-account` 写进提交的依赖文件。

## 测试

```bash
pytest -q
```

测试覆盖：

- 账号文本、选号、解绑目标解析；
- 多账号 / 默认账号 / 续期凭据 / 旧库导入；
- 绑定编排、解绑、切换默认、上传文件；台服 PlayerPrefs 当前 `*_lowBits/_highBits` 与旧格式解析、渠道服解析回归；
- 重登pcr：群聊/私聊入口、默认账号解析、`is_force=True`、无绑定提示、成功/失败反馈、帮助文本与无别名（注入最小 hoshino / nonebot 桩的离线插件壳测试）；
- 台服引继登录协议：请求顺序与会话头更新、默认/显式 `server_id` 与 UDID 生成、返回的新三要素与可直接调用 `load_index` 的客户端、`result_code=208` 重试提示、引继提交后复核失败的 `chain_submitted` 提示、引继密码不出现在异常/日志、台服版本与国服隔离、TLS 证书校验；
- 台服引继绑定与指令：保存新三要素并复用协议层 client/index、引继密码不落库/不进日志、失败不改库、复核失败提示同一引继码重试、同一 viewer 原地更新、`台引继绑定账号` 的注册、参数、默认标志、错误反馈与帮助文本，以及旧三要素指令语义不变；
- 登录缓存与 access_key 过期续期；
- 共享登录会话：状态与键、临时键合并、采用/发布、串行锁与登录锁重入、登录权检查、客户端接入、顶号/每日重置/网络错误、实例隔离与进程级单例共享；
- 进程级单例：多插件拿到同一个 `AccountService`、同一份登录缓存与共享登录会话；
- `pcr_client` 的纯逻辑（版本缓存、过码配置、服务器选择、`check_client` 重试、SDK 登录设备指纹覆盖）；
- `pcr_client` 好友协议：请求 URL 与 `target_viewer_id` 序列化、响应解析（含 `favorite_unit`）、空响应、`BaseClient` 方法转发与错误原样抛出；
- 库不 import hoshino / nonebot 的隔离测试。

## 后续

这个仓库先完成 `pcr_client` + `pcr_account` 的抽取和 Hoshino 插件壳。已完成与尚未做的：

1. kanna 改成 `from pcr_account import ...`，删掉自己的 `login.py`、`client/` 和账号表
   （已完成；kanna 的业务库仍保留会战/竞技场/BOX/成员等表）；
2. pcr-query 改用 `pcr_client`（已完成，见 pcr-query 仓库的 `game/client.py`）；
3. autopcr 适配层：账号凭据与游戏登录会话统一来自 `pcr_account`，autopcr 保留自己的 `pcrclient` / `datamgr`（已完成；共享登录会话见 ADR 0001/0003/0004）；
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
