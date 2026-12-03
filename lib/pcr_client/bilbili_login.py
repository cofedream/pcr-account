import asyncio
import base64
import contextlib
import hashlib
import json
import time
import urllib
from typing import Dict, Optional, Tuple

import httpx
from Crypto.Cipher import PKCS1_v1_5 as Cipher_pkcs1_v1_5
from Crypto.PublicKey import RSA
from loguru import logger

from .config import CaptchaNotifier, CaptchaConfig, get_config
from .errors import (
    NeedCaptchError,
    PassCaptchError,
    PasswordError,
    RiskControlError,
    UnknowError,
)

TIMEOUT = 20

bililogin = "https://line1-sdk-center-login-sh.biligame.net/"

header = {
    "User-Agent": "Mozilla/5.0 BSGameSDK",
    "Content-Type": "application/x-www-form-urlencoded",
    "Host": "line1-sdk-center-login-sh.biligame.net",
}

modolrsa = '{"operators":"5","merchant_id":"1","isRoot":"0","domain_switch_count":"0","sdk_type":"1","sdk_log_type":"1","timestamp":"1613035485639","support_abis":"x86,armeabi-v7a,armeabi","access_key":"","sdk_ver":"3.4.2","oaid":"","dp":"1280*720","original_domain":"","imei":"227656364311444","version":"1","udid":"KREhESMUIhUjFnJKNko2TDQFYlZkB3cdeQ==","apk_sign":"e89b158e4bcf988ebd09eb83f5378e87","platform_type":"3","old_buvid":"XZA2FA4AC240F665E2F27F603ABF98C615C29","android_id":"84567e2dda72d1d4","fingerprint":"","mac":"08:00:27:53:DD:12","server_id":"1592","domain":"line1-sdk-center-login-sh.biligame.net","app_id":"1370","version_code":"90","net":"4","pf_ver":"6.0.1","cur_buvid":"XZA2FA4AC240F665E2F27F603ABF98C615C29","c":"1","brand":"Android","client_timestamp":"1613035486888","channel_id":"1","uid":"","game_id":"1370","ver":"2.4.10","model":"MuMu"}'
modollogin = '{"operators":"5","merchant_id":"1","isRoot":"0","domain_switch_count":"0","sdk_type":"1","sdk_log_type":"1","timestamp":"1613035508188","support_abis":"x86,armeabi-v7a,armeabi","access_key":"","sdk_ver":"3.4.2","oaid":"","dp":"1280*720","original_domain":"","imei":"227656364311444","gt_user_id":"fac83ce4326d47e1ac277a4d552bd2af","seccode":"","version":"1","udid":"KREhESMUIhUjFnJKNko2TDQFYlZkB3cdeQ==","apk_sign":"e89b158e4bcf988ebd09eb83f5378e87","platform_type":"3","old_buvid":"XZA2FA4AC240F665E2F27F603ABF98C615C29","android_id":"84567e2dda72d1d4","fingerprint":"","validate":"84ec07cff0d9c30acb9fe46b8745e8df","mac":"08:00:27:53:DD:12","server_id":"1592","domain":"line1-sdk-center-login-sh.biligame.net","app_id":"1370","pwd":"rxwA8J+GcVdqa3qlvXFppusRg4Ss83tH6HqxcciVsTdwxSpsoz2WuAFFGgQKWM1+GtFovrLkpeMieEwOmQdzvDiLTtHeQNBOiqHDfJEKtLj7h1nvKZ1Op6vOgs6hxM6fPqFGQC2ncbAR5NNkESpSWeYTO4IT58ZIJcC0DdWQqh4=","version_code":"90","net":"4","pf_ver":"6.0.1","cur_buvid":"XZA2FA4AC240F665E2F27F603ABF98C615C29","c":"1","brand":"Android","client_timestamp":"1613035509437","channel_id":"1","uid":"","captcha_type":"1","game_id":"1370","challenge":"efc825eaaef2405c954a91ad9faf29a2","user_id":"doo349","ver":"2.4.10","model":"MuMu"}'
modolcaptch = '{"operators":"5","merchant_id":"1","isRoot":"0","domain_switch_count":"0","sdk_type":"1","sdk_log_type":"1","timestamp":"1613035486182","support_abis":"x86,armeabi-v7a,armeabi","access_key":"","sdk_ver":"3.4.2","oaid":"","dp":"1280*720","original_domain":"","imei":"227656364311444","version":"1","udid":"KREhESMUIhUjFnJKNko2TDQFYlZkB3cdeQ==","apk_sign":"e89b158e4bcf988ebd09eb83f5378e87","platform_type":"3","old_buvid":"XZA2FA4AC240F665E2F27F603ABF98C615C29","android_id":"84567e2dda72d1d4","fingerprint":"","mac":"08:00:27:53:DD:12","server_id":"1592","domain":"line1-sdk-center-login-sh.biligame.net","app_id":"1370","version_code":"90","net":"4","pf_ver":"6.0.1","cur_buvid":"XZA2FA4AC240F665E2F27F603ABF98C615C29","c":"1","brand":"Android","client_timestamp":"1613035487431","channel_id":"1","uid":"","game_id":"1370","ver":"2.4.10","model":"MuMu"}'


def _captcha_config() -> CaptchaConfig:
    return get_config().captcha


async def _notify_user(
    qq_id: int,
    message: str,
    notifier: Optional[CaptchaNotifier] = None,
) -> None:
    """把过码消息发出去。

    没有通知回调时直接报错：手动过码必须有人把链接发给用户，静默等 90 秒
    只会让登录线程白占着。
    """
    target = notifier or get_config().notifier
    if target is None:
        raise PassCaptchError("需要手动过码，但没有配置通知回调")
    await target(qq_id, message)


def rsacreate(message: str, public_key: str) -> str:
    cipher = Cipher_pkcs1_v1_5.new(
        RSA.importKey(public_key)
    )  # 创建用于执行pkcs1_v1_5加密或解密的密码
    return base64.b64encode(cipher.encrypt(message.encode("utf-8"))).decode("utf-8")


async def sendpost(url: str, data: dict) -> dict:
    async with httpx.AsyncClient(timeout=TIMEOUT) as client:
        return (await client.post(url=url, data=data, headers=header)).json()


def setsign(data: Dict[str, str]) -> str:
    """把请求体拼成 ``k=v&...&sign=...``。

    两个细节缺一不可：

    - 签名按**原始值**拼（服务端也是这么算的）；
    - 请求体里的每个值都要 URL 编码。设备指纹里的 ``udid`` 是 base64，
      可能带 ``+`` / ``=``；不编码时服务端会把它解析成空格/分隔符，签名
      随即对不上，``/api/client/rsa`` 返回 ``{"code": -3, "message": "sign error"}``。
    """
    data["timestamp"] = int(time.time())
    data["client_timestamp"] = int(time.time())
    sign = (
        "".join([f"{data[key]}" for key in sorted(data)])
        + "fe8aac4e02f845b8ad67c427d48bfaf1"
    )
    body = "&".join(
        f"{key}={urllib.parse.quote(str(value), safe='')}"
        for key, value in data.items()
    )
    return f"{body}&sign={hashlib.md5(sign.encode()).hexdigest()}"


def _mask(text: str, keep_head: int = 3, keep_tail: int = 2) -> str:
    """账号只打掩码，避免日志里出现完整 B 站账号。"""
    text = "" if text is None else str(text)
    if len(text) <= keep_head + keep_tail:
        return "*" * len(text)
    return f"{text[:keep_head]}{'*' * (len(text) - keep_head - keep_tail)}{text[-keep_tail:]}"


def _apply_device(data: dict, device: Optional[dict]) -> dict:
    """把部署方提供的设备指纹写进 SDK 请求体。

    模板里的 imei / udid / android_id / mac / buvid / model / dp 都是占位值；
    所有部署共用一套会把「设备封禁」变成「全部部署一起被封」。pcr-query 这类
    调用方可以从自己的状态目录读出持久化指纹后传进来。
    """
    if device:
        data.update(device)
    return data


async def try_login(
    account: str,
    password: str,
    challenge: Optional[str] = "",
    gt_user: Optional[str] = "",
    validate: Optional[str] = "",
    device: Optional[dict] = None,
) -> Tuple[str]:
    rsa = await sendpost(
        f"{bililogin}api/client/rsa",
        setsign(_apply_device(json.loads(modolrsa), device)),
    )
    if "rsa_key" not in rsa:
        # 以前这里直接 rsa["rsa_key"]，服务端返回 sign error 时只会抛一个
        # 没有上下文的 KeyError；把 code/message 带出来方便定位。
        raise UnknowError(
            f"获取 RSA 公钥失败：{rsa.get('code')} {rsa.get('message', '')}".strip()
        )
    data = _apply_device(json.loads(modollogin), device)
    public_key = rsa["rsa_key"]
    data["access_key"] = ""
    data["gt_user_id"] = gt_user
    data["uid"] = ""
    data["challenge"] = challenge
    data["user_id"] = account
    data["validate"] = validate
    if validate:
        data["seccode"] = f"{validate}|jordan"
    data["pwd"] = rsacreate(rsa["hash"] + password, public_key)
    res = await sendpost(f"{bililogin}api/client/login", setsign(data))
    # 500002 / PWD_INVALID 是帐密校验失败；过码票据不合法时服务端返回的是
    # 200001 / "geetest or captcha verify fail"（见下面的 PassCaptchError）。
    if res.get("message", "") == "用户名或密码错误" or res.get("code") == 500002:
        raise PasswordError("用户名或密码错误")
    if res["code"] == 200000:
        raise NeedCaptchError
    if res["code"] == 200001:
        raise PassCaptchError
    if res["code"] == 500053:
        raise RiskControlError
    if "access_key" in res:
        return str(res["uid"]), str(res["access_key"])
    logger.error(str(res))
    raise UnknowError(f"{res.get('code')} {res.get('message', '')}".strip())


async def make_captch(
    gt: str,
    challenge: str,
    user_id: str,
    qq_id: int,
    notifier: Optional[CaptchaNotifier] = None,
) -> dict:
    cfg = _captcha_config()
    if cfg.lulu_token:
        try:
            logger.info("使用路路自动过码")
            return await lulu_captch(gt, challenge, user_id, cfg.lulu_token)
        except Exception as e:
            logger.warning(f"路路自动过码失败{str(e)}")
    if cfg.ellye_token:
        try:
            logger.info("使用怡宝自动过码")
            return await ellye_captch(cfg.ellye_token)
        except Exception as e:
            logger.warning(f"怡宝自动过码失败{str(e)}")
    if cfg.lulu_public:
        try:
            logger.info("使用路路公用自动过码")
            return await lulu_public_captch(gt, challenge, user_id)
        except Exception as e:
            logger.warning(f"路路自动过码失败{str(e)}")

    logger.info("寄了，使用手动过码")
    return await manual_captch(challenge, gt, user_id, qq_id, notifier=notifier)


async def lulu_captch(
    gt: str,
    challenge: str,
    user_id: str,
    token: str,
) -> dict:
    try:
        async with httpx.AsyncClient(timeout=30) as AsyncClient:
            res = await AsyncClient.get(
                f"https://api.fuckmys.tk/geetest?token={token}&gt={gt}&challenge={challenge}"
            )
            res = res.json()
            # print(res)
            if res.get("code", -1) != 0:
                raise PassCaptchError(f"{res}")
            return {
                "challenge": challenge,
                "gt_user_id": user_id,
                "validate": res["data"]["validate"],
            }
    except httpx.HTTPError:
        raise
    except Exception as e:
        raise PassCaptchError(f"自动过码异常：{e}") from e


async def lulu_public_captch(gt, challenge, userid):
    async with httpx.AsyncClient(timeout=30) as AsyncClient:
        try:
            res = await AsyncClient.get(
                url=f"https://pcrd.tencentbot.top/geetest_renew?captcha_type=1&challenge={challenge}&gt={gt}&userid={userid}&gs=1",
                headers={
                    "Content-Type": "application/json",
                    "User-Agent": "pcrjjc2/1.0.0",
                },
            )
            res = res.json()
            uuid = res["uuid"]
            for _ in range(10):
                res = await AsyncClient.get(
                    url=f"https://pcrd.tencentbot.top/check/{uuid}",
                    headers={
                        "Content-Type": "application/json",
                        "User-Agent": "pcrjjc2/1.0.0",
                    },
                )
                res = res.json()

                if "queue_num" in res:
                    tim = min(int(res["queue_num"]), 3) * 10
                    logger.info(
                        f"过码排队，当前有{res['queue_num']}个在前面，等待{tim}s"
                    )
                    await asyncio.sleep(tim)
                    continue

                info = res["info"]
                if "validate" in info:
                    return {
                        "challenge": info["challenge"],
                        "gt_user_id": info["gt_user_id"],
                        "validate": info["validate"],
                    }
                if res["info"] in ["fail", "url invalid"]:
                    raise PassCaptchError(f"{res}")
                if res["info"] == "in running":
                    logger.info("正在过码。等待5s")
                    await asyncio.sleep(5)

            raise PassCaptchError("自动过码多次失败")

        except Exception as e:
            raise PassCaptchError(f"自动过码异常，{e}") from e


async def ellye_captch(token: str):
    """
    怡宝自动过码模块
    """

    try:
        async with httpx.AsyncClient() as client:
            url = f"https://:{token}@captcha-api.bot.hwmoe.com/geetest-captcha/validate"
            response = await client.get(url, timeout=60)
            response.raise_for_status()
            res = response.json()
            assert res.get("code", -1) == 0, str(res)
            return {
                "challenge": res["data"]["challenge"],
                "gt_user_id": res["data"]["gt_user"],
                "validate": res["data"]["validate"],
            }
    except Exception as e:
        raise PassCaptchError(f"自动过码异常，{e}") from e


async def manual_captch_listener(user_id: str):
    url = f"https://captcha.ellye.cn/api/block?userid={user_id}"
    while True:
        async with httpx.AsyncClient() as client:
            with contextlib.suppress(httpx.TimeoutException):
                response = await client.get(url, timeout=28)
                if response.status_code == 200:
                    res = response.json()
                    return res["validate"]
                else:
                    logger.warning(f"手动过码异常,返回{response.text}")


async def manual_captch(
    challenge: str,
    gt: str,
    user_id: str,
    qqid: int,
    notifier: Optional[CaptchaNotifier] = None,
) -> dict:
    """
    怡宝手动过码模块

    Args:
        challenge (str): 程序生成
        gt (str): 程序生成
        userId (str): 程序生成
        qqid (int): 发送验证链接。
        notifier: 私聊发送回调；不传时用全局配置，都没有就报错。

    Raises:
        Exception: 向[qqid]私发过码验证消息失败，可能尚未添加好友。
        Exception: 其它异常（超时等）

    Returns:
        dict: 过码结果
    """

    cfg = _captcha_config()
    url = f"https://captcha.ellye.cn/?captcha_type=1&challenge={challenge}&gt={gt}&userid={user_id}&gs=1"
    await _notify_user(
        qqid,
        f"pcr账号登录触发验证码，请在{cfg.wait_seconds}秒内完成以下链接中的验证内容。",
        notifier,
    )
    await _notify_user(qqid, url, notifier)

    try:
        return {
            "challenge": challenge,
            "gt_user_id": user_id,
            "validate": await asyncio.wait_for(
                manual_captch_listener(user_id), cfg.wait_seconds
            ),
        }
    except asyncio.TimeoutError as e:
        await _notify_user(qqid, "手动过码获取结果超时", notifier)
        raise RuntimeError("手动过码获取结果超时") from e
    except Exception as e:
        await _notify_user(qqid, f"手动过码获取结果异常：{e}", notifier)
        raise


async def get_access_key(
    bili_account: str,
    bili_pwd: str,
    qq_id: int = 0,
    notifier: Optional[CaptchaNotifier] = None,
    device: Optional[dict] = None,
) -> Tuple[str, str]:
    """用 B 站帐密换 ``(uid, access_key)``，需要时自动过码。

    ``qq_id`` 只用于把验证链接私聊给对应用户；独立脚本可以传 0 并注入自己的
    ``notifier``。``device`` 是可选设备指纹（下发到 SDK 的 imei / udid /
    android_id / mac / buvid / model / dp 等字段），不传则用模板里的默认值。
    日志不会输出密码。
    """
    logger.info(f"logging in with acc={_mask(bili_account)}")
    try:
        return await try_login(bili_account, bili_pwd, device=device)
    except NeedCaptchError:
        logger.info("需要验证码，尝试过码")
        cap = await sendpost(
            f"{bililogin}api/client/start_captcha",
            setsign(_apply_device(json.loads(modolcaptch), device)),
        )
        validate = await make_captch(
            cap["gt"],
            cap["challenge"],
            cap["gt_user_id"],
            qq_id,
            notifier=notifier,
        )
        return await try_login(
            bili_account,
            bili_pwd,
            validate["challenge"],
            validate["gt_user_id"],
            validate["validate"],
            device=device,
        )
