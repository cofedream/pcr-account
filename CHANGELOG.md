# Changelog

## 0.2.0

首个按版本发布的版本。

- `pcr_client`：B 站 SDK 登录、游戏客户端、过码配置、版本缓存、会话失效分类等纯协议层。
- `pcr_account`：多账号绑定（账密 / access_key / 渠道服 / 台服 / playerprefs 上传）、默认账号、续期凭据、独立 SQLite 账号库、旧库导入、进程级 `AccountService` 单例与登录会话缓存。
- 提供 Hoshino 插件壳（仓库根目录 `__init__.py` / `service.py`）。
- 插件壳不再注入 `sys.path` 或改写 `PCR_ACCOUNT_DATA_DIR`，统一使用按版本安装的 `pcr-account` 发行版；数据目录由部署环境统一配置。
- 增加 `pcr_account.__version__` / `pcr_client.__version__`，新增功能测试（`PCR_ACCOUNT_FUNCTIONAL=1 pytest -m functional`）。
