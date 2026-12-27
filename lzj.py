#!/usr/bin/env python3
# -*- coding: utf-8 -*-

"""
项目名称: 林子菌自动签到
Author: Gemini & AKA-Cigma
功能：林子菌 APP 每日自动签到、金币钻石查询

环境变量说明:
抓安卓林子菌 APP 端签到请求的cookie、User-Agent、启动时init_app请求Body、请求链接的token、app_version、android_shell填到环境变量'YHB_COOKIE'里，多账号#连接或者新建
变量名: YHB_COOKIE
变量值格式:
Cookie值@User-Agent@init_app的Body@SMZ_TOKEN@SMZ_APP_VERSION@SMZ_ANDROID_SHELL
- 前 4 项（Cookie、User-Agent、init_app的Body、SMZ_TOKEN）为必填，签到 Body 从 init_app Body 读取 uuid/device_name 自动拼 page=1
- 第 5 项 SMZ_APP_VERSION 可选，留空或省略时默认使用 10.2.01
- 第 6 项 SMZ_ANDROID_SHELL 可选，留空或省略时默认使用 15

示例:
laravel_session_cordova=***@Mozilla/5.0 (Linux; Android 16...)@uuid=***&username=***&password=***&device_name=***@app***@10.2.01@15
laravel_session_cordova=***@Mozilla/5.0 (Linux; Android 16...)@uuid=***&username=***&password=***&device_name=***@app***

Date: 2026/12/16
cron: 1 0 * * *
new Env('林子菌');
"""

import datetime
import hashlib
import json
import logging
import os
import sys
import time
from typing import Any, Dict, List, Tuple
from urllib.parse import urlencode

import requests

# 尝试加载 notify 推送模块
try:
    from notify import send
except Exception:
    def send(title, content):
        pass

# ================= 配置与常量 =================

ENV_COOKIES_KEY = "YHB_COOKIE"
BASE_FULI_URL = "https://www.smlinzi.com/sml-app/get_fuli"
BASE_INIT_URL = "https://www.smlinzi.com/sml-app/init_app"
DEFAULT_LANG = "cn"
DEFAULT_APP_VERSION = "10.2.01"
DEFAULT_ANDROID_SHELL = "15"

HEADERS_TEMPLATE = {
    "accept": "application/json, text/javascript, */*; q=0.01",
    "accept-language": "zh-CN,zh;q=0.9,en-US;q=0.8,en;q=0.7",
    "content-type": "application/x-www-form-urlencoded; charset=UTF-8",
    "sec-ch-ua": '"Android WebView";v="159", "Not/A)Brand";v="8", "Chromium";v="159"',
    "sec-ch-ua-mobile": "?1",
    "sec-ch-ua-platform": '"Android"',
    "user-agent": (
        "Mozilla/5.0 (Linux; Android 16; 2304FPN6DC Build/BP2A.250605.031.A3; wv) "
        "AppleWebKit/537.36 (KHTML, like Gecko) Version/4.0 Chrome/159.0.8154.58 "
        "Mobile Safari/537.36"
    ),
    "x-requested-with": "com.smlinzi.app",
    "sec-fetch-site": "cross-site",
    "sec-fetch-mode": "cors",
    "sec-fetch-dest": "empty",
}

# ================= 日志设置 =================


def beijing_time_converter(timestamp):
    utc_dt = datetime.datetime.fromtimestamp(timestamp, tz=datetime.timezone.utc)
    beijing_tz = datetime.timezone(datetime.timedelta(hours=8))
    beijing_dt = utc_dt.astimezone(beijing_tz)
    return beijing_dt.timetuple()


logging.basicConfig(level=logging.INFO, format="%(asctime)s - %(levelname)s - %(message)s")
root_logger = logging.getLogger()
for handler in root_logger.handlers:
    if hasattr(handler, "formatter") and handler.formatter is not None:
        handler.formatter.converter = beijing_time_converter

logger = logging.getLogger(__name__)

# ================= 核心功能函数 =================



# ---- Cookie 自动续期：保存服务器下发的 Cookie，下次优先使用，失效回落环境变量 ----
COOKIE_FILE = os.path.join(os.path.dirname(os.path.abspath(__file__)), 'lzj_cookies.json')

def _fingerprint(cookie):
    return hashlib.sha256(cookie.strip().encode()).hexdigest()[:16]

def _parse_cookie(cookie):
    jar = {}
    for part in cookie.split(';'):
        if '=' in part:
            k, v = part.split('=', 1)
            if k.strip():
                jar[k.strip()] = v.strip()
    return jar

def _merge_cookie(cookie, session):
    jar = _parse_cookie(cookie)
    jar.update(session.cookies.get_dict())
    return '; '.join(f'{k}={v}' for k, v in jar.items())

def _load_saved_cookie(index, env_cookie):
    try:
        with open(COOKIE_FILE, encoding='utf-8') as f:
            store = json.load(f)
        entry = store.get(str(index), {})
        if entry.get('base') == _fingerprint(env_cookie) and entry.get('cookie'):
            return entry['cookie']
    except Exception:
        pass
    return None

def _save_cookie(index, env_cookie, cookie):
    try:
        store = {}
        if os.path.exists(COOKIE_FILE):
            with open(COOKIE_FILE, encoding='utf-8') as f:
                store = json.load(f)
        store[str(index)] = {'base': _fingerprint(env_cookie), 'cookie': cookie}
        with open(COOKIE_FILE, 'w', encoding='utf-8') as f:
            json.dump(store, f)
        os.chmod(COOKIE_FILE, 0o600)
        logger.info(f"账号{index} 已保存续期 Cookie，下次优先使用")
    except Exception as e:
        logger.warning(f"账号{index} 续期 Cookie 保存失败: {e}")

def get_accounts() -> List[Dict[str, str]]:
    """
    获取并解析 YHB_COOKIE 环境变量
    格式: Cookie值@User-Agent@Body参数@SMZ_TOKEN@SMZ_APP_VERSION@SMZ_ANDROID_SHELL
    多账号使用 '#' 或换行符 '\n' 分隔
    """
    raw_env = os.environ.get(ENV_COOKIES_KEY)

    if not raw_env:
        logger.error(f"环境变量 '{ENV_COOKIES_KEY}' 未设置，请在青龙面板中添加。")
        sys.exit(1)

    raw_list = raw_env.replace("#", "\n").split("\n")

    accounts = []
    for idx, item in enumerate(raw_list, 1):
        item = item.strip()
        if not item:
            continue

        parts = item.split("@")
        if len(parts) < 4:
            logger.error(
                f"❌ 第 {idx} 个账号格式错误！期望格式为 "
                "'Cookie@User-Agent@Body@SMZ_TOKEN[@SMZ_APP_VERSION[@SMZ_ANDROID_SHELL]]'（至少包含 3 个 '@'）。"
            )
            logger.error(f"当前分段数量为 {len(parts)}，内容: {item}")
            logger.error("终止运行，请修改环境变量配置后重试。")
            sys.exit(1)

        cookie_str = parts[0].strip()
        ua_str = parts[1].strip()
        body_str = parts[2].strip()
        token_str = parts[3].strip()
        app_version_str = parts[4].strip() if len(parts) > 4 and parts[4].strip() else DEFAULT_APP_VERSION
        android_shell_str = parts[5].strip() if len(parts) > 5 and parts[5].strip() else DEFAULT_ANDROID_SHELL

        if not cookie_str or not ua_str or not body_str or not token_str:
            logger.error(
                f"❌ 第 {idx} 个账号缺少必填项！Cookie、User-Agent、Body、SMZ_TOKEN 均不能为空。"
            )
            sys.exit(1)

        accounts.append({
            "cookie": cookie_str,
            "ua": ua_str,
            "body": body_str,
            "token": token_str,
            "app_version": app_version_str,
            "android_shell": android_shell_str,
        })

    logger.info(f"已成功解析并校验环境变量，共发现 {len(accounts)} 个格式正确的账号。")
    return accounts


def build_request_url(account: Dict[str, str]) -> str:
    """
    根据账号参数构建请求 URL
    """
    query_params = {
        "token": account["token"],
        "app_version": account["app_version"],
        "lang": DEFAULT_LANG,
        "android_shell": account["android_shell"],
    }
    return f"{BASE_FULI_URL}?{urlencode(query_params)}"


def do_checkin(account: Dict[str, str], index: int = 1) -> Dict[str, Any]:
    """
    执行 APP 端单账号签到请求
    """
    headers = HEADERS_TEMPLATE.copy()
    session = requests.Session()
    saved = _load_saved_cookie(index, account["cookie"])
    cookie = saved or account["cookie"]
    if saved:
        logger.info(f"账号{index} 使用上次保存的续期 Cookie")
    # 发请求只带 laravel_session_cordova 一行，其余 Cookie 字段不发送
    headers["cookie"] = '; '.join(
        part.strip() for part in cookie.split(';')
        if part.strip().startswith('laravel_session_cordova=')
    ) or cookie
    headers["user-agent"] = account["ua"]

    # Cookie 续期: 先调 init_app 重新登录, 合并服务器下发的 Set-Cookie
    init_body = account["body"]  # 环境变量第 3 项即 init_app Body
    if init_body:
        try:
            init_url = f"{BASE_INIT_URL}?{urlencode({'token': account['token'], 'app_version': account['app_version'], 'lang': DEFAULT_LANG, 'android_shell': account['android_shell']})}"
            r = session.post(init_url, headers=headers, data=init_body, timeout=15)
            new_cookie = _merge_cookie(cookie, session)
            if new_cookie != cookie:
                cookie = new_cookie
                headers["cookie"] = '; '.join(
                    part.strip() for part in cookie.split(';')
                    if part.strip().startswith('laravel_session_cordova=')
                ) or cookie
                _save_cookie(index, account["cookie"], cookie)
                logger.info(f"账号{index} init_app 续期完成, 已更新 Cookie")
            else:
                logger.info(f"账号{index} init_app 已调用, 服务器未下发新 Cookie")
        except Exception as e:
            logger.warning(f"账号{index} init_app 续期失败: {e}")
    else:
        logger.info(f"账号{index} init_app Body 为空, 跳过续期")

    url = build_request_url(account)
    # 签到 Body 从 init_app Body 读取 uuid/device_name, 固定 page=1
    from urllib.parse import parse_qsl
    _init = dict(parse_qsl(account["body"]))
    body_data = urlencode({"uuid": _init.get("uuid", ""), "device_name": _init.get("device_name", ""), "page": "1"})

    result_info = {
        "status": "签到失败",
        "msg": "",
        "money": "未知",
        "diamond": "未知",
        "earned": "",
    }

    max_retries = 3
    for attempt in range(1, max_retries + 1):
        try:
            response = session.post(url, headers=headers, data=body_data, timeout=15)

            if response.ok:
                logger.info(f"接口原始响应内容: {response.text}")
                try:
                    payload = response.json()
                    code = payload.get("code")
                    data_obj = payload.get("data") if isinstance(payload.get("data"), dict) else {}
                    res_obj = data_obj.get("result") if isinstance(data_obj.get("result"), dict) else {}

                    info_msg = (
                        payload.get("info")
                        or payload.get("msg")
                        or payload.get("message")
                        or payload.get("error")
                        or ""
                    )

                    if payload.get("api_load_completed") == 0:
                        if saved and cookie != account["cookie"]:
                            logger.info(f"账号{index} 存档 Cookie 已失效，回落环境变量 Cookie 重试")
                            cookie = account["cookie"]
                            headers["cookie"] = '; '.join(
                                part.strip() for part in cookie.split(';')
                                if part.strip().startswith('laravel_session_cordova=')
                            ) or cookie
                            saved = None
                            continue
                        result_info["status"] = "账号参数已失效"
                        result_info["msg"] = "登录态失效，请重新抓取 APP 的 Cookie 和 Body"
                        return result_info

                    _save_cookie(index, account["cookie"], _merge_cookie(cookie, session))

                    success = data_obj.get("success", payload.get("success", 0))
                    money = data_obj.get("money", res_obj.get("money_have", payload.get("money", "未知")))
                    diamond = data_obj.get("diamond", payload.get("diamond", "未知"))
                    earned = res_obj.get("money_earned", "")

                    result_info["msg"] = str(info_msg) if info_msg else ("签到成功" if success == 1 else "无返回提示")
                    result_info["money"] = str(money) if money is not None else "未知"
                    result_info["diamond"] = str(diamond) if diamond is not None else "未知"
                    result_info["earned"] = str(earned) if earned != "" else ""

                    if code == 200 and success == 1:
                        result_info["status"] = "签到成功"
                    elif code == 200:
                        result_info["status"] = f"已签到/未发放(success={success})"
                    else:
                        result_info["status"] = f"签到失败(code={code}, success={success})"

                    return result_info

                except json.JSONDecodeError:
                    result_info["msg"] = f"返回非 JSON 内容: {response.text[:120]}"
                    logger.error(f"解析响应失败，返回内容: {response.text}")
            else:
                logger.warning(f"请求失败 (第 {attempt}/{max_retries} 次)，状态码 {response.status_code}")

        except requests.exceptions.RequestException as e:
            logger.error(f"网络请求异常 (第 {attempt}/{max_retries} 次): {e}")

        if attempt < max_retries:
            time.sleep(2)

    return result_info


def format_notification(results: List[Dict[str, Any]]) -> Tuple[str, str]:
    """
    格式化通知消息
    """
    success_count = sum(1 for r in results if r["status"] == "签到成功")
    title = f"林子菌APP每日签到: 成功{success_count}/共{len(results)}"

    content_lines = []
    for i, res in enumerate(results, 1):
        earned_part = f" (本次+{res['earned']})" if res.get("earned") else ""
        line = (
            f"账号 [{i}]\n"
            f"结果: {res['status']}\n"
            f"提示: {res['msg']}\n"
            f"余额: 金币 {res['money']}{earned_part} | 钻石 {res['diamond']}\n"
            f"----------------"
        )
        content_lines.append(line)

    return title, "\n".join(content_lines)

# ================= 主程序 =================


def main():
    logger.info("开始执行 林子菌APP 每日福利签到...")

    accounts = get_accounts()
    if not accounts:
        return

    results = []

    for idx, acc in enumerate(accounts, 1):
        logger.info(f"=== 正在处理第 {idx} 个账户 ===")

        masked_cookie = acc["cookie"][:12] + "******" if len(acc["cookie"]) > 12 else "未配置Cookie"
        masked_ua = acc["ua"][:24] + "******" if len(acc["ua"]) > 24 else "未配置UA"
        masked_body = acc["body"][:24] + "******" if len(acc["body"]) > 24 else "未配置Body"
        masked_token = acc["token"][:6] + "******" if len(acc["token"]) > 6 else acc["token"]

        logger.info(f"Cookie: {masked_cookie}")
        logger.info(f"User-Agent: {masked_ua}")
        logger.info(f"Body 载荷: {masked_body}")
        logger.info(
            f"Token: {masked_token} | app_version: {acc['app_version']} | android_shell: {acc['android_shell']}"
        )

        res = do_checkin(acc, idx)
        logger.info(
            f"签到状态: {res['status']} | 消息: {res['msg']} | "
            f"金币: {res['money']} | 钻石: {res['diamond']}"
        )

        results.append(res)

        if idx < len(accounts):
            time.sleep(2)

    title, content = format_notification(results)
    print(f"\n{title}\n{content}")

    try:
        send(title, content)
    except Exception as e:
        logger.error(f"消息推送失败：{e}")


if __name__ == "__main__":
    main()
