# Changelog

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
