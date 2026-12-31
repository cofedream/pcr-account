# Changelog

## Unreleased

台服「玩家 ID + 引继密码」引继登录与绑定：

- `pcr_client` 新增 `login_tw_with_transition_code(viewer_id, transfer_password, *, server_id=None, udid_factory=None, http_client=None)`：匿名游客注册 → 游客正式会话 → 引继目标账号 → 目标新会话复核，最后以目标账号拉一次 `load_index`。成功返回 `TWLoginResult`（`credentials` 为本次引继得到的新三要素、`client` 为已完成目标 `load_index` 的 `TWClient`、`index` 为 `LoadIndexResponse`）；顶层同时导出 `TWLoginCredentials`、`TWLoginResult`。
- 引继登录安全约束：引继密码只用于本次请求，只以协议要求的摘要形式进入请求体，不写入日志、异常文案或返回值；引继提交之后的复核失败会带 `chain_submitted=True` 与「引继可能已完成，请用同一引继码重试」，`result_code=208` 映射为稍后使用同一引继码重试的可读提示。
- 台服客户端与版本隔离：`TWClient` 仍用于三要素直登，新增可选 `server_id`（不传时按 `viewer_id` 首位推断）与 `http_client`；台服 APP-VER 改为独立配置 `tw_version`（默认 `DEFAULT_TW_VERSION`），不再读写国服 `version.txt`，可用 `configure(tw_version=...)` 覆盖；台服 APP/Unity 版本与游客/登录阶段 RES-VER 由台服常量维护；台服 HTTPS 恢复 TLS 证书校验。
- `pcr_account` 新增 `AccountService.bind_by_tw_transition(user_id, viewer_id, transfer_password, want_default=False)`：成功后保存新三要素，并直接复用协议层已登录的 `client` / `index`（`ClientSession.remember`），不再二次登录，避免重复引继换绑；引继密码不落库、不写 `refreshaccount`、不进日志或异常文案；失败不新增、不改写账号库；同一 QQ 同一 `viewer_id` 原地更新；旧的三要素绑定 `bind_by_tw` 继续可用。
- 机器人新增 `台引继绑定账号 玩家ID 引继密码 [默认]` 指令：只注册这一个名字、无别名，参数错误返回帮助；`BindError` 文案原样展示且不打印 traceback；帮助文本与 README 说明建议私聊使用、引继密码不保存、每次成功引继会创建新 UDID 并使旧三要素失效、复核失败需用同一引继码重试。
- 目标账号资料（`user_info.viewer_id`）也在引继提交后的复核范围内；成功日志不记录玩家 ID。新增协议层引继登录、账号层引继绑定与机器人指令的离线测试，覆盖会话复用、引继密码脱敏/不落库、失败不改库、版本隔离与 TLS 校验；README 补充台服两种绑定方式、引继语义、库 API 与版本/TLS 说明。
- 修复台服 PlayerPrefs 导入：当前版本把 `VIEWER_ID` / `SHORT_UDID` 存为 `*_lowBits/_highBits`，原 `decryptxml(..., tw)` 会因缺少旧键名而失败，且 `parse_playerprefs()` 映射的 `account/password` 与 `TWClient` 所需顺序相反。新增 `decode_tw_playerprefs(content)`（兼容当前位拆分格式与旧直接字段格式），`decryptxml(..., tw)` 现返回 `(short_udid, udid, viewer_id, server_id)`，`parse_playerprefs()` 正确产出 `account=short_udid`、`password=udid(32 hex)`；补充合成夹具测试，渠道服解析保持不变。README 记录台服三要素即持久凭据、`SID` 不是持久令牌，以及 PlayerPrefs 解析说明。

## 0.3.4

- 修复 B 服 / 渠道服成功响应 `data` 为空时被误判为**网络异常**的问题：`BCRClient.callapi` 在 `data` 为空且 `result_code=1` 时返回空响应 `{}`（`request.header` 请求附带 `data_headers`），不再抛 `NoneResponseError` → `DetailHttpError`；非成功码的空 `data` 仍按无响应处理。`friend/accept`、`friend/reject`、`friend/cancel`、`friend/remove` 等空响应写操作不再误报“操作失败：网络异常”。
- 新增空成功响应、非成功码空 `data` 与真实 `friend/remove` 响应重放的离线回归测试；README 记录空响应语义。

## 0.3.3

- 修复维护期间 `tool/sdk_login` 的维护响应（`result_code=101` / `status=3` / 标题「维护」）被误判为**会话失效**，继而触发 `NeedRefreshError` → `access_key` 续期/过码循环的问题：
  - 新增 `is_maintenance(result_code, title="", message="")`：`result_code` 为 `101` 或 `2700..2999`，或 `title`/`message` 含「维护」时判定为维护；
  - `BCRClient.callapi` / `TWClient.callapi` 先判维护：抛 `MaintenanceError`，不置 `session_invalid`、不使共享登录会话失效、日志记 `WARNING` 而非 `ERROR`；维护判定优先于 `is_session_expired` 与预期业务错误分支；
  - `check_dangerous` 不再把维护 `ApiException` 转成 `NeedRefreshError`；`check_maintenance` 对没有开服时间的维护文案不再抛异常；
  - `MaintenanceError(open_time=None, detail="")` 提供可读文案（有开服时间时带时间）；维护错误不触发 `get_access_key` 续期或过码，异常原样上抛。
- 新增维护分类、共享会话保持有效、会话层不续期/不缓存/不发布会话等离线测试；README 记录维护语义。

## 0.3.2

- 调整 `clan_battle/top` 这类「会话失效响应可能是业务错误」请求的日志级别：预期的行会币过期等业务错误记 `WARNING`，不再记成 `ERROR`；真正的会话失效仍记 `ERROR`。行为不变：不标记共享会话失效，交由调用方刷新数据后重试。
- 新增日志级别回归测试（业务错误走 `WARNING`，真实会话失效走 `ERROR`）。

## 0.3.1

- 修复 `clan_battle/top` 在行会币数过旧时返回 `status 3` /「回到标题界面」被误判为**顶号**的问题：`ClanBattleTopRequest` 允许把这类响应当作业务错误，`BCRClient` 不再据此标记共享登录会话失效；kanna 仍会刷新行会币后重试，真正被顶号时由后续请求判定。
- 新增共享会话的业务错误回归测试与 kanna 刷新行会币重试测试。

## 0.3.0

共享登录会话（B 服 / 渠道服）：

- 新增进程内**共享登录会话**：同一进程中的多个插件按**游戏角色**和服务器共享游戏登录会话状态（`SID`、`REQUEST-ID` 等会话头、`viewer_id`、每日重置时间、失效标记）。共享会话有效时可直接复用，不再重复登录把其他插件的长驻监控顶掉。
- 每个共享会话带可重入串行锁：请求在锁内“采用 → 发送 → 发布”，登录在锁内“检查 → 登录 → 发布”；支持 `viewer_id` 未知时的临时键并在登录后合并到正式键。
- **顶号**不会触发自动重登；每日重置后允许安全重登；网络错误不标记失效、不重登；`is_force=True` 允许强制重登。`AccountService` 持有并注入共享会话，新增只读查询（不登录、不探活）。
- 更新 README、GLOSSARY 与 ADR，记录共享会话的接口与语义；新增/扩展测试覆盖并发、采用/发布、顶号、每日重置、强制重登、实例隔离与跨客户端场景。
- 消费方（autopcr / kanna）已在对应仓库接入共享登录会话；升级 pcr-account 后需同步更新其依赖 pin。

## 0.2.0

首个按版本发布的版本。

- `pcr_client`：B 站 SDK 登录、游戏客户端、过码配置、版本缓存、会话失效分类等纯协议层。
- `pcr_account`：多账号绑定（账密 / access_key / 渠道服 / 台服 / playerprefs 上传）、默认账号、续期凭据、独立 SQLite 账号库、旧库导入、进程级 `AccountService` 单例与登录会话缓存。
- 提供 Hoshino 插件壳（仓库根目录 `__init__.py` / `service.py`）。
- 插件壳不再注入 `sys.path` 或改写 `PCR_ACCOUNT_DATA_DIR`，统一使用按版本安装的 `pcr-account` 发行版；数据目录由部署环境统一配置。
- 增加 `pcr_account.__version__` / `pcr_client.__version__`，新增功能测试（`PCR_ACCOUNT_FUNCTIONAL=1 pytest -m functional`）。
