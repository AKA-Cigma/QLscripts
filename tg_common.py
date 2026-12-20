#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Telegram 通用模块（Telethon）：供青龙里所有需要 Telegram 用户会话的脚本复用。

用法（其他脚本里）：
    import asyncio
    import tg_common

    async def work():
        client = tg_common.get_client()          # 默认会话 tg_session
        await client.connect()
        try:
            if not await client.is_user_authorized():
                raise SystemExit(tg_common.LOGIN_HINT)
            bot = await client.get_entity("somebot")
            await client.send_message(bot, "/start")
        finally:
            await client.disconnect()

    asyncio.run(work())

重新登录（会话失效时手动跑一次）：
    python3 tg_common.py login "tg绑定手机号"   # 手机号含区号
    python3 telegram_login.py "tg绑定手机号"    # 等价入口

环境变量（全部可选）：
    TG_API_ID / TG_API_HASH  自己的 Telegram API 凭据（https://my.telegram.org 申请；
                             不填则用 Telegram Desktop 公开凭据）
    TG_SESSION_DIR           session 文件目录（默认本模块所在目录；
                             兼容旧名 KEYRUO_STATE_DIR）
    TG_SESSION_NAME          默认会话名（默认 tg_session，对应 tg_session.session）

依赖：pip install telethon (版本>=1.36)
注意：session 文件等于 Telegram 登录态，不要提交到 Git 或外传。
"""
import asyncio
import getpass
import os
import sys

from telethon import TelegramClient
from telethon.errors import SessionPasswordNeededError

# Telegram Desktop 的公开 api_id/api_hash（Telethon 示例常用）；建议用自己的。
API_ID = int(os.environ.get("TG_API_ID") or 2040)
API_HASH = os.environ.get("TG_API_HASH") or "b18441a1ff607e10a989891a5462e627"

HERE = os.path.dirname(os.path.abspath(__file__))
SESSION_DIR = (os.environ.get("TG_SESSION_DIR")
               or os.environ.get("KEYRUO_STATE_DIR") or HERE)
DEFAULT_SESSION = os.environ.get("TG_SESSION_NAME") or "tg_session"

LOGIN_HINT = ("Telegram 会话已失效：请运行 `python3 tg_common.py login \"tg绑定手机号\"` "
              "重新登录生成 session 文件")


def session_path(name=None):
    """会话文件路径（不带 .session 后缀，Telethon 自动补）。"""
    return os.path.join(SESSION_DIR, name or DEFAULT_SESSION)


def get_client(name=None):
    """按会话名创建 TelegramClient（未连接，调用方负责 connect/disconnect）。"""
    return TelegramClient(session_path(name), API_ID, API_HASH)


async def login(phone, name=None):
    """交互式登录并保存 session；已登录则直接返回。返回退出码。"""
    client = get_client(name)
    await client.connect()
    try:
        if await client.is_user_authorized():
            me = await client.get_me()
            print(f"已是登录状态：{me.first_name} (id={me.id})，无需重新登录")
            return 0
        sent = await client.send_code_request(phone)
        print(f"验证码已发送（发送方式：{type(sent.type).__name__}，"
              "通常会发到 Telegram 官方对话里）")
        code = input("请输入验证码: ").strip()
        try:
            await client.sign_in(phone, code, phone_code_hash=sent.phone_code_hash)
        except SessionPasswordNeededError:
            pwd = getpass.getpass("账号开了两步验证，请输入 2FA 密码: ")
            await client.sign_in(password=pwd)
        me = await client.get_me()
        print(f"✅ 登录成功：{me.first_name} (@{me.username}, id={me.id})，"
              f"已保存 {session_path(name)}.session")
        return 0
    finally:
        await client.disconnect()


def login_cli(argv):
    """login 命令行入口：手机号取参数。"""
    phone = (argv[0] if argv else "").replace(" ", "")
    if not phone:
        print("用法: python3 tg_common.py login <手机号，含国家区号，如 +86138...>")
        return 2
    return asyncio.run(login(phone))


if __name__ == "__main__":
    if len(sys.argv) > 1 and sys.argv[1] == "login":
        raise SystemExit(login_cli(sys.argv[2:]))
    print(__doc__)
