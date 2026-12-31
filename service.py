"""账号管理 Hoshino 插件壳：只负责指令、消息和启动钩子。

核心逻辑都在安装好的 ``pcr_account`` 包里；这个文件不直接碰数据库和
游戏客户端，也不在 import 阶段初始化单例或修改 ``PCR_ACCOUNT_DATA_DIR``。
所有插件共享 ``pcr_account.runtime`` 的进程级 ``AccountService`` 单例，
拿到同一个账号库、登录缓存和过码通知。
出刀/竞技场监控的运行状态（原来的 ``run_group`` 和「缓存运行群」指令）
不属于账号层，留在 kanna。
"""

from __future__ import annotations

import traceback

import httpx
from hoshino import Service
from hoshino.typing import CommandSession, CQEvent, HoshinoBot
from nonebot import NoticeSession, logger, on_command, on_notice, on_startup

from pcr_account import (
    NOT_BOUND_TEXT,
    BindError,
    configure_service,
    format_bind_success,
    format_relogin_done,
    split_default_flag,
)
from pcr_client import AccessKeyExpiredError, decrypt_access_key

try:
    from ..multicq_send import private_send
except ImportError:  # 独立测试或没装 multicq_send 时，过码消息降级为日志
    async def private_send(qq_id: int, message: str) -> None:
        logger.warning(f"multicq_send 不可用，未向 {qq_id} 发送过码消息：{message}")


sv_help = """
（加好友私聊）
【绑定账号+账号+密码】加号为空格，access_key过期可自动续期
【B绑定账号+uid+access_key】加号为空格，无需帐密，凭据过期后需重新提取并重新绑定
【渠绑定账号+login_id+token】加号为空格
【台绑定账号+short_udid+udid_viewer_id】加号为空格
【台引继绑定账号+玩家ID+引继密码】加号为空格，建议私聊使用；引继密码等同于账号凭据，只用于本次引继登录，不会保存
每次成功引继都会换绑新 UDID，旧的 short_udid/udid 三要素随即失效；失败若提示可能已换绑，请用同一引继码重试
同一个QQ可以绑定多个账号（同一服务器也可以绑多个），绑定指令末尾加「默认」可把它设为默认账号
【查看绑定账号】查看自己绑定的所有账号，带 [默认] 的账号供指令默认使用
【切换默认账号+序号】把列表里的某个账号设为默认账号，之后所有指令默认使用它
【重登pcr】强制重登当前默认账号（会顶掉正在游戏的你），顶号后用它恢复登录
【解绑账号+服务器或序号】立即删除绑定，如：解绑账号 B服 / 解绑账号 2
login_id和token群里有提取器
short_udid、udid和viewer_id也有提取器
B服的uid和access_key也有提取器
"""

sv = Service("账号管理", help_=sv_help, visible=True, bundle="pcr账号")


async def _notify(qq_id: int, message: str) -> None:
    await private_send(qq_id, message)


@on_startup
async def init_database() -> None:
    service = configure_service(notifier=_notify)
    imported = await service.init()
    if imported is not None:
        logger.info(
            "pcr账号：已从旧库导入 "
            f"{imported.accounts} 个账号、{imported.refresh_accounts} 份续期凭据"
        )


async def _ensure_ready():
    # 启动钩子理论上已经建表；单测或热重载直接调指令时再兜底一次。
    service = configure_service(notifier=_notify)
    await service.init()
    return service


@sv.on_fullmatch("绑定账号帮助", only_to_me=False)
async def send_bind_help(bot: HoshinoBot, ev: CQEvent):
    await bot.send(ev, sv_help)
    await bot.send_private_msg(user_id=ev.user_id, message=sv_help)


@on_command("绑定账号帮助", only_to_me=False)
async def send_bind_help_private(session: CommandSession):
    """私聊里的「绑定账号帮助」。

    Hoshino 的 Service 触发器只处理群消息，私聊需要交给 nonebot 的命令处理器；
    群消息仍由上面的 sv 处理器负责，这里直接跳过。
    """
    if session.ctx.detail_type != "private":
        return
    await session.send(sv_help)


@on_command("绑定账号")
async def bind_support(session: CommandSession):
    content, want_default = split_default_flag(
        session.ctx.message.extract_plain_text().split()
    )
    qq_id = session.ctx.user_id
    if len(content) != 3:
        await session.send(sv_help)
        return

    service = await _ensure_ready()
    try:
        outcome = await service.bind_by_password(
            qq_id, content[1], content[2], want_default
        )
        await session.send(format_bind_success(outcome.account, outcome.default))
    except Exception as e:
        logger.error(traceback.format_exc())
        await session.send(f"绑定失败{str(e)}")


@on_command(
    "B绑定账号",
    aliases=("b绑定账号", "B服绑定账号", "b服绑定账号"),
)
async def bind_support_b(session: CommandSession):
    content, want_default = split_default_flag(
        session.ctx.message.extract_plain_text().split()
    )
    qq_id = session.ctx.user_id
    if len(content) != 3:
        await session.send(sv_help)
        return
    uid, access_key = content[1], content[2]
    if not uid.isdigit():
        await session.send(
            "uid 应为B站数字账号（例如 123456789）\n"
            "如果你想用B站帐密绑定，请发送【绑定账号 账号 密码】"
        )
        return
    service = await _ensure_ready()
    try:
        outcome = await service.bind_by_access_key(
            qq_id, uid, access_key, want_default
        )
        await session.send(format_bind_success(outcome.account, outcome.default))
    except AccessKeyExpiredError as e:
        await session.send(str(e))
    except Exception as e:
        logger.error(traceback.format_exc())
        await session.send(f"绑定失败{str(e)}")


@on_command("渠绑定账号")
async def bind_support_qu(session: CommandSession):
    content, want_default = split_default_flag(
        session.ctx.message.extract_plain_text().split()
    )
    qq_id = session.ctx.user_id
    if len(content) == 3:
        token = content[2]
    elif len(content) == 4:
        token = decrypt_access_key(f"{content[2]} {content[3]}")
    else:
        await session.send(sv_help)
        return
    service = await _ensure_ready()
    try:
        outcome = await service.bind_by_channel(
            qq_id, content[1], token, want_default
        )
        await session.send(format_bind_success(outcome.account, outcome.default))
    except Exception as e:
        logger.error(traceback.format_exc())
        await session.send(f"绑定失败{str(e)}")


@on_command("台绑定账号")
async def bind_support_tw(session: CommandSession):
    content, want_default = split_default_flag(
        session.ctx.message.extract_plain_text().split()
    )
    qq_id = session.ctx.user_id
    if len(content) < 4:
        await session.send(sv_help)
        return
    short_udid = content[1]
    udid = content[2]
    view_id = int(content[3])
    service = await _ensure_ready()
    try:
        outcome = await service.bind_by_tw(
            qq_id, short_udid, udid, view_id, want_default
        )
        await session.send(format_bind_success(outcome.account, outcome.default))
    except Exception as e:
        logger.error(traceback.format_exc())
        await session.send(f"绑定失败{str(e)}")


@on_command("台引继绑定账号")
async def bind_support_tw_transition(session: CommandSession):
    """台服「玩家 ID + 引继密码」绑定：引继密码只用于本次请求，不保存。"""
    content, want_default = split_default_flag(
        session.ctx.message.extract_plain_text().split()
    )
    qq_id = session.ctx.user_id
    if len(content) != 3:
        await session.send(sv_help)
        return
    service = await _ensure_ready()
    try:
        outcome = await service.bind_by_tw_transition(
            qq_id, content[1], content[2], want_default
        )
        await session.send(format_bind_success(outcome.account, outcome.default))
    except BindError as e:
        # 文案由账号层生成且已脱敏，直接展示，不打 traceback。
        await session.send(str(e))
    except Exception as e:
        logger.error(traceback.format_exc())
        await session.send(f"绑定失败{str(e)}")


@sv.on_fullmatch("查看绑定账号", "查询绑定账号")
async def view_bound_account(bot: HoshinoBot, ev: CQEvent):
    service = await _ensure_ready()
    await bot.send(ev, await service.list_text(ev.user_id))


@sv.on_prefix("解绑账号", "删除绑定账号")
async def unbind_bound_account(bot: HoshinoBot, ev: CQEvent):
    service = await _ensure_ready()
    await bot.send(
        ev, await service.unbind_text(ev.user_id, ev.message.extract_plain_text())
    )


@sv.on_prefix("切换默认账号", "设定默认账号", "设为默认账号")
async def switch_default_account(bot: HoshinoBot, ev: CQEvent):
    service = await _ensure_ready()
    await bot.send(
        ev,
        await service.switch_default_text(
            ev.user_id, ev.message.extract_plain_text()
        ),
    )


@on_command("查看绑定账号", aliases=("查询绑定账号",))
async def view_bound_account_private(session: CommandSession):
    service = await _ensure_ready()
    await session.send(await service.list_text(session.ctx.user_id))


@on_command("解绑账号", aliases=("删除绑定账号",))
async def unbind_bound_account_private(session: CommandSession):
    service = await _ensure_ready()
    args = session.current_arg_text or ""
    await session.send(await service.unbind_text(session.ctx.user_id, args))


@on_command(
    "切换默认账号",
    aliases=("设定默认账号", "设为默认账号"),
)
async def switch_default_account_private(session: CommandSession):
    service = await _ensure_ready()
    args = session.current_arg_text or ""
    await session.send(await service.switch_default_text(session.ctx.user_id, args))


async def _relogin_text(user_id: int) -> str:
    service = await _ensure_ready()
    account = await service.default_account(user_id)
    if account is None:
        return NOT_BOUND_TEXT
    try:
        await service.query(account, is_force=True)
    except Exception as e:
        logger.error(traceback.format_exc())
        return f"重登失败：{e}"
    return format_relogin_done(account)


@sv.on_fullmatch("重登pcr")
async def relogin_pcr(bot: HoshinoBot, ev: CQEvent):
    await bot.send(ev, await _relogin_text(ev.user_id))


@on_command("重登pcr")
async def relogin_pcr_private(session: CommandSession):
    if session.ctx.detail_type != "private":
        return
    await session.send(await _relogin_text(session.ctx.user_id))


@on_notice("offline_file")
async def qu_bind(session: NoticeSession):
    file = session.event.file
    # 防止贱民传过大文件搞事情
    if file["size"] // 1024 // 1024 >= 1 or (
        "v2.playerprefs" not in file["name"] and "base.track" not in file["name"]
    ):
        return

    qq_id = session.ctx.user_id
    service = await _ensure_ready()
    async with httpx.AsyncClient() as client:
        res = await client.get(url=file["url"])
    try:
        outcome = await service.save_playerprefs(
            qq_id, file["name"], res.content.decode()
        )
    except Exception as e:
        logger.error(traceback.format_exc())
        await session.send(f"绑定失败{str(e)}")
        return

    await session.send("接受文件成功")
    if outcome.saved is None:
        return
    if outcome.verified:
        await session.send("绑定成功")
    elif outcome.error is not None:
        logger.error(f"pcr账号：上传文件已保存，但登录校验失败：{outcome.error}")
