#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
cron: 30 0-18/6 * * *
new Env('ssrdog')
依赖：pip install telethon (版本>=1.36)
邀请码：https://st1.hosbb.com/#/register?code=YchNCWhj

ssrdog 每日签到：用 Telethon（tg_session.session，与 keyruo 共用同一会话）
给 @SsrDogbot 发 /checkin，读回复判定签到结果并推送。
机器人严格按 24 小时冷却，且回复里给出「下次签到时间」：脚本解析该时间
写入状态文件（+2 秒缓冲），每小时由青龙唤醒检查，未到时间静默退出，
到点等待后签到。解析不到下次时间时回落到发送时刻 +24h+2 秒。

Telegram 会话失效/第一次运行时：青龙docker运行 python3 telegram_login.py "tg绑定手机号"（带区号）
环境变量（全部可选，青龙「环境变量」里设置）：
  TG_API_ID / TG_API_HASH  自己的 Telegram API 凭据（见 tg_common.py）
  SSRDOG_BOT               签到机器人用户名（默认 SsrDogbot）
  SSRDOG_NOTIFY            设 false 关闭青龙 sendNotify 推送
  SSRDOG_STATE_DIR         状态文件目录（默认脚本同目录，兼容 KEYRUO_STATE_DIR）
  SSRDOG_DELAY_SECONDS     每天推迟秒数（默认 2）
"""
import asyncio
import datetime
import os
import re
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import tg_common

BOT = os.environ.get("SSRDOG_BOT") or "SsrDogbot"
TZ = datetime.timezone(datetime.timedelta(hours=8))
HERE = os.path.dirname(os.path.abspath(__file__))
STATE_DIR = (os.environ.get("SSRDOG_STATE_DIR")
             or os.environ.get("KEYRUO_STATE_DIR") or HERE)
STATE_FILE = os.path.join(STATE_DIR, "ssrdog_next_checkin.txt")
DELAY_SECONDS = int(os.environ.get("SSRDOG_DELAY_SECONDS") or 2)

send_notify = None
if os.environ.get("SSRDOG_NOTIFY", "true").lower() != "false":
    try:
        from sendNotify import send as send_notify
    except ImportError:
        try:
            from notify import send as send_notify
        except ImportError:
            send_notify = None


def push(title, content):
    print(f"\n{title}\n{content}", flush=True)
    if send_notify is not None:
        try:
            send_notify(title, content)
        except Exception as e:
            print(f"消息推送失败：{type(e).__name__}", flush=True)


async def bot_checkin():
    """返回 dict(state, text)；state ∈ checked / already / unknown / error。"""
    c = tg_common.get_client()
    try:
        await c.connect()
    except Exception as e:
        return {"state": "error", "text": f"Telegram 连接失败: {type(e).__name__}"}
    try:
        if not await c.is_user_authorized():
            return {"state": "error", "text": tg_common.LOGIN_HINT}
        bot = await c.get_entity(BOT)
        last = await c.get_messages(bot, limit=1)
        baseline = last[0].id if last else 0
        sent_at = datetime.datetime.now(TZ)
        await c.send_message(bot, "/checkin")

        # 等机器人回复（最多 18 秒）
        deadline = asyncio.get_event_loop().time() + 18
        new = []
        while asyncio.get_event_loop().time() < deadline:
            await asyncio.sleep(1.5)
            # iter_messages 也会返回自己刚发的 /checkin，必须过滤 outgoing，
            # 否则第一轮轮询就误以为机器人已回复、提前结束等待。
            new = [m async for m in c.iter_messages(bot, min_id=baseline, reverse=True)
                   if not getattr(m, "out", False)]
            if new and any((m.raw_text or "").strip() for m in new):
                await asyncio.sleep(1.0)
                new = [m async for m in c.iter_messages(bot, min_id=baseline, reverse=True)
                       if not getattr(m, "out", False)]
                break

        blob = "\n".join((m.raw_text or "").strip() for m in new if (m.raw_text or "").strip())
        if "已经签到" in blob or "已签到" in blob:
            return {"state": "already", "text": blob, "sent_at": sent_at}
        if "签到成功" in blob or "成功" in blob:
            return {"state": "checked", "text": blob, "sent_at": sent_at}
        return {"state": "unknown", "text": blob or "(机器人没有回复)", "sent_at": sent_at}
    except Exception as e:
        return {"state": "error", "text": f"Telegram 操作异常: {type(e).__name__}"}
    finally:
        await c.disconnect()


def parse_reply(blob):
    """从机器人回复解析 (奖励流量, 下次签到时间)。"""
    reward = None
    m = re.search(r"获得\s*([0-9.]+\s*[KMGT]?B)", blob or "")
    if m:
        reward = m.group(1).replace(" ", "")
    nxt = None
    m = re.search(r"下次签到时间[:：]\s*(\d{4}-\d{2}-\d{2} \d{2}:\d{2}:\d{2})", blob or "")
    if m:
        nxt = datetime.datetime.strptime(m.group(1), "%Y-%m-%d %H:%M:%S").replace(tzinfo=TZ)
    return reward, nxt


def wait_until_eligible():
    """等到状态文件记录的下次可签时间（上次签到 +24h+推迟秒数）。

    文件不存在/损坏则立即执行；等待超过 1 小时说明 cron 与状态文件错位，
    不再傻等，直接执行并由机器人回复判定。
    """
    try:
        with open(STATE_FILE) as f:
            nxt = datetime.datetime.strptime(f.read().strip(), "%Y-%m-%d %H:%M:%S")
        nxt = nxt.replace(tzinfo=TZ)
    except (OSError, ValueError):
        return True
    wait = (nxt - datetime.datetime.now(TZ)).total_seconds()
    if wait > 3600:
        print(f"未到下次可签时间 {nxt:%Y-%m-%d %H:%M:%S}（还有 {wait/3600:.1f} 小时），本次跳过", flush=True)
        return False
    if wait > 0:
        print(f"距下次可签时间 {nxt:%Y-%m-%d %H:%M:%S} 还有 {wait:.0f} 秒，等待中...", flush=True)
        time.sleep(wait)
    return True


def record_next_eligible(sent_at=None, bot_next=None):
    """记录下次可签时间：优先用机器人回复给出的时间，+推迟秒数缓冲；
    解析不到时回落到发出 /checkin 时刻 +24 小时 + 推迟秒数。"""
    if bot_next is not None:
        nxt = bot_next + datetime.timedelta(seconds=DELAY_SECONDS)
    else:
        base = sent_at or datetime.datetime.now(TZ)
        nxt = base + datetime.timedelta(days=1, seconds=DELAY_SECONDS)
    tmp = STATE_FILE + ".tmp"
    with open(tmp, "w") as f:
        f.write(nxt.strftime("%Y-%m-%d %H:%M:%S"))
    os.replace(tmp, STATE_FILE)
    print(f"下次可签时间: {nxt:%Y-%m-%d %H:%M:%S}", flush=True)


def main():
    if not wait_until_eligible():
        return 0
    today = datetime.datetime.now(TZ).strftime("%Y-%m-%d")
    r = asyncio.run(bot_checkin())
    first_line = (r["text"] or "").splitlines()[0] if r.get("text") else ""
    reward, bot_next = parse_reply(r.get("text") or "")
    if r["state"] == "checked":
        record_next_eligible(r.get("sent_at"), bot_next)
        lines = [f"✅ ssrdog 每日签到完成（{today}）"]
        if reward:
            lines.append(f"本次获得：{reward} 流量")
        if bot_next:
            lines.append(f"下次签到：{bot_next:%Y-%m-%d %H:%M:%S}")
        lines.append("----------------")
        push("ssrdog签到: 成功1/共1", "\n".join(lines))
        return 0
    if r["state"] == "already":
        if bot_next:
            record_next_eligible(r.get("sent_at"), bot_next)
        push("ssrdog签到: 成功1/共1",
             f"ℹ️ ssrdog 今日已签到（{today}）\n签到：{first_line}\n----------------")
        return 0
    push("ssrdog签到: 成功0/共1",
         f"账号: ssrdog\n状态: 签到失败\n提示: {r['text'][:200]}\n----------------")
    return 1


if __name__ == "__main__":
    raise SystemExit(main())
