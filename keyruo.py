#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
cron: 30 0 * * *
new Env('keyruo')
依赖：pip install telethon (版本>=1.36)

Telegram 会话失效/第一次运行时：青龙docker运行 python3 telegram_login.py "tg绑定手机号"（带区号） 登录获取tg_session.session（逻辑在 tg_common.py，其他 Telegram 脚本可直接 import tg_common 复用同一会话）
keyruo auth_token获取：在自己浏览器登录 keyruo.com →F12 Console 执行
  copy(JSON.stringify({auth_token:localStorage.getItem('auth_token'),refresh_token:localStorage.getItem('refresh_token'),token_expires_at:localStorage.getItem('token_expires_at')}))
  把结果覆盖保存为 `keyruo_auth.json`。 
tg_session.session、keyruo_auth.json默认放在脚本相同目录，可用环境变量 KEYRUO_STATE_DIR 指定目录

环境变量（全部可选，青龙「环境变量」里设置）：
  TG_API_ID / TG_API_HASH  自己的 Telegram API 凭据（建议 https://my.telegram.org 申请；不填则用 Telegram Desktop 公开凭据）
  KEYRUO_STATE_DIR         tg_session.session / keyruo_auth.json 所在目录（默认脚本同目录）
  KEYRUO_BOT               签到机器人用户名（默认 keyruobot）
  KEYRUO_BASE_URL          API 地址（默认 https://keyruo.com/api/v1）
  KEYRUO_UA                请求 User-Agent
  KEYRUO_NOTIFY            设 false 关闭青龙 sendNotify 推送

| 文件 | 说明 |
|---|---|
| `keyruo.py` | 主脚本：每日签到 + 兑换 |
| `tg_common.py` | Telegram 通用模块（会话/登录/凭据），其他 Telegram 脚本可直接复用 |
| `telegram_login.py` | 会话失效时重新登录的入口（逻辑在 tg_common.py） |
| `tg_session.session` | 你的 Telegram 登录会话（Telethon），**敏感，别外传** |
| `keyruo_auth.json` | keyruo 的 auth_token / refresh_token，**敏感，别外传**；过期会自动刷新写回 |

流程：
1. 用 Telethon（tg_session.session，用户自己的 Telegram 会话）打开 @keyruobot，
   点击「✅ 每日签到」按钮，读回复拿到当天的 32 位兑换码；
   如果机器人说今天已经签到过，就找今天那条签到成功消息里的兑换码。
2. 用 keyruo_auth.json 里的 token 调 https://keyruo.com/api/v1 的 API（过期自动 refresh）：
   - 先查 /redeem/history：该码已兑换过 → 报告已兑换（幂等，可安全重跑）；
   - 否则 POST /redeem 兑换，报告结果与当前余额。

隐私：日志与推送中的兑换码只显示首尾各 4 位；token/session 永不打印。
"""

import asyncio
import datetime
import json
import os
import re
import sys
import time
import urllib.error
import urllib.request

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import tg_common

# ----------------------------------------------------------------------------
# 配置
# ----------------------------------------------------------------------------
BOT = os.environ.get("KEYRUO_BOT") or "keyruobot"
BASE_URL = (os.environ.get("KEYRUO_BASE_URL") or "https://keyruo.com/api/v1").rstrip("/")
UA = os.environ.get("KEYRUO_UA") or (
    "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/158.0.0.0 Safari/537.36")
TZ = datetime.timezone(datetime.timedelta(hours=8))  # 北京时间（签到按此时区零点刷新）
CODE_RE = re.compile(r"\b[0-9a-f]{32}\b")

HERE = os.path.dirname(os.path.abspath(__file__))
STATE_DIR = os.environ.get("KEYRUO_STATE_DIR") or HERE
AUTH_FILE = os.path.join(STATE_DIR, "keyruo_auth.json")


def now_cst():
    return datetime.datetime.now(TZ)


def log(msg):
    print(f"[{now_cst().strftime('%Y-%m-%d %H:%M:%S')}] {msg}", flush=True)


def mask_code(code):
    """兑换码脱敏：只留首尾各 4 位，日志/推送不出现完整码。"""
    return f"{code[:4]}…{code[-4:]}" if code and len(code) > 8 else "****"


send_notify = None
if os.environ.get("KEYRUO_NOTIFY", "true").lower() != "false":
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
            log(f"消息推送失败：{type(e).__name__}")


# ----------------------------------------------------------------------------
# keyruo.com API 客户端
# ----------------------------------------------------------------------------
def auth_load():
    try:
        with open(AUTH_FILE) as f:
            return json.load(f)
    except (OSError, ValueError):
        return {}


def auth_save(d):
    tmp = AUTH_FILE + ".tmp"
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    os.write(fd, json.dumps(d).encode())
    os.close(fd)
    os.replace(tmp, AUTH_FILE)


def _http(method, path, body=None, token=None, timeout=25):
    url = BASE_URL + path
    data = json.dumps(body).encode() if body is not None else None
    r = urllib.request.Request(url, data=data, method=method)
    r.add_header("Content-Type", "application/json")
    r.add_header("Accept", "application/json")
    r.add_header("User-Agent", UA)
    origin = re.match(r"https?://[^/]+", BASE_URL).group(0)
    r.add_header("Origin", origin)
    r.add_header("Referer", origin + "/redeem")
    if token:
        r.add_header("Authorization", "Bearer " + token)
    try:
        with urllib.request.urlopen(r, timeout=timeout) as resp:
            return resp.status, json.loads(resp.read().decode() or "{}")
    except urllib.error.HTTPError as e:
        raw = e.read().decode(errors="replace")[:500]
        try:
            return e.code, json.loads(raw)
        except Exception:
            return e.code, {"raw": raw}
    except (urllib.error.URLError, TimeoutError, OSError) as e:
        return 0, {"error": f"网络异常: {type(e).__name__}"}


def auth_refresh():
    """用 refresh_token 换新 token；成功返回 (True, 响应)，失败 (False, 响应)。"""
    a = auth_load()
    st, j = _http("POST", "/auth/refresh", {"refresh_token": a.get("refresh_token", "")})
    if st == 200 and j.get("code") == 0 and j.get("data"):
        d = j["data"]
        a["auth_token"] = d["access_token"]
        if d.get("refresh_token"):
            a["refresh_token"] = d["refresh_token"]
        a["token_expires_at"] = str(
            int(time.time() * 1000) + int(d.get("expires_in", 3600)) * 1000)
        auth_save(a)
        return True, j
    return False, j


def api_call(method, path, body=None, retry=True):
    """带自动续期与 401 重试的 API 调用，返回 (http_status, json)。"""
    a = auth_load()
    exp = int(a.get("token_expires_at") or 0)
    if exp and exp - int(time.time() * 1000) < 120000:
        ok, j = auth_refresh()
        if not ok:
            return 401, {"refresh_failed": j}
        a = auth_load()
    st, j = _http(method, path, body, token=a.get("auth_token", ""))
    if st == 401 and retry:
        ok, rj = auth_refresh()
        if not ok:
            return 401, {"refresh_failed": rj}
        a = auth_load()
        return _http(method, path, body, token=a.get("auth_token", ""))
    return st, j


def get_balance():
    st, j = api_call("GET", "/user/profile")
    if st == 200 and j.get("code") == 0 and j.get("data"):
        return j["data"].get("balance")
    return None


def history_entry(code):
    st, j = api_call("GET", "/redeem/history")
    if st == 200 and j.get("code") == 0 and isinstance(j.get("data"), list):
        for it in j["data"]:
            if it.get("code") == code:
                return it
    return None


def do_redeem(code):
    # 网络异常(HTTP 0)重试 2 次; 超时可能服务端已兑换, 重试前先查历史防重复
    st, j = api_call("POST", "/redeem", {"code": code})
    for _ in range(2):
        if st != 0:
            break
        time.sleep(5)
        entry = history_entry(code)
        if entry:
            return 200, {"code": 0, "data": {"value": entry.get("value"), "type": "balance"}}
        st, j = api_call("POST", "/redeem", {"code": code})
    return st, j


# ----------------------------------------------------------------------------
# Telegram：点 @keyruobot 的「✅ 每日签到」
# ----------------------------------------------------------------------------
async def bot_checkin():
    """返回 dict(state, text, code)；state ∈ checked / already / unknown / error。"""
    c = tg_common.get_client()
    try:
        await c.connect()
    except Exception as e:
        return {"state": "error", "text": "", "code": None,
                "error": f"Telegram 连接失败: {type(e).__name__}"}
    res = {"state": "error", "error": "unknown", "text": "", "code": None}
    try:
        if not await c.is_user_authorized():
            res["error"] = tg_common.LOGIN_HINT
            return res
        bot = await c.get_entity(BOT)
        last = await c.get_messages(bot, limit=1)
        baseline = last[0].id if last else 0

        # 在最近消息里找带「签到」按钮的菜单消息（不用每天发 /start）
        target = None
        async for m in c.iter_messages(bot, limit=60):
            if m.reply_markup:
                for row in m.reply_markup.rows:
                    for b in row.buttons:
                        if b.text and "签到" in b.text:
                            target = (m, b.text)
                            break
                    if target:
                        break
            if target:
                break

        click_answer = ""
        if target:
            ans = await target[0].click(text=target[1])
            click_answer = (getattr(ans, "message", "") or "").strip()
        else:
            await c.send_message(bot, "/start")

        # 等机器人回复（最多 18 秒）
        deadline = time.time() + 18
        new = []
        while time.time() < deadline:
            await asyncio.sleep(1.5)
            new = [m async for m in c.iter_messages(bot, min_id=baseline, reverse=True)]
            if new and any((m.raw_text or "").strip() for m in new):
                await asyncio.sleep(1.0)
                new = [m async for m in c.iter_messages(bot, min_id=baseline, reverse=True)]
                break

        texts = [click_answer] + [(m.raw_text or "") for m in new]
        blob = "\n".join(t.strip() for t in texts if t and t.strip())

        m = CODE_RE.search(blob)
        if m:
            res.update(state="checked", text=blob, code=m.group(0))
        elif ("已经签到" in blob) or ("已签到" in blob):
            # 今天已签过：翻今天的「签到成功」消息找兑换码
            todays_code = None
            async for msg in c.iter_messages(bot, limit=80):
                dt = msg.date.astimezone(TZ) if msg.date else None
                if not dt or dt.date() != now_cst().date():
                    continue
                t = msg.raw_text or ""
                if "签到成功" in t:
                    mm = CODE_RE.search(t)
                    if mm:
                        todays_code = mm.group(0)
                        break
            res.update(state="already", text=blob, code=todays_code)
        else:
            res.update(state="unknown", text=blob or "(机器人没有回复)", code=None)
    except Exception as e:
        res.update(state="error", error=f"Telegram 操作异常: {type(e).__name__}")
    finally:
        await c.disconnect()
    return res


# ----------------------------------------------------------------------------
# 主流程
# ----------------------------------------------------------------------------
def _fmt_ts(s):
    if not s:
        return ""
    try:
        dt = datetime.datetime.fromisoformat(s)
        return dt.astimezone(TZ).strftime("%m-%d %H:%M")
    except Exception:
        return s[:16]


def main():
    today = now_cst().strftime("%Y-%m-%d")
    r = asyncio.run(bot_checkin())

    if r["state"] == "error":
        push("keyruo签到: 成功0/共1",
             f"账号: keyruo\n状态: 签到失败\n提示: {r['error']}\n----------------")
        return 1

    first_line = (r["text"] or "").splitlines()[0] if r.get("text") else ""
    if r["state"] == "checked":
        head = f"✅ keyruo 每日签到完成（{today}）"
        state_line = f"签到：{first_line or '签到成功'}"
    elif r["state"] == "already":
        head = f"ℹ️ keyruo 今日已签到（{today}）"
        state_line = f"签到：{first_line or '今天已经签到过了'}"
    else:
        head = f"⚠️ keyruo 签到结果不确定（{today}）"
        state_line = f"机器人回复：{r['text'] or '(空)'}"

    code = r.get("code")
    state_line = CODE_RE.sub(lambda m: mask_code(m.group(0)), state_line)
    lines = [head, state_line]

    if not code:
        lines.append("兑换：未找到今天的兑换码（机器人回复里没有 32 位兑换码）")
        if r["state"] == "unknown" and r.get("text"):
            lines.append("原始回复：" + CODE_RE.sub(lambda m: mask_code(m.group(0)),
                                                  r["text"].replace("\n", " / "))[:200])
        push("keyruo签到: 成功0/共1", "\n".join(lines) + "\n----------------")
        return 1

    lines.append(f"兑换码：{mask_code(code)}（已脱敏）")

    entry = history_entry(code)
    if entry:
        used_at = _fmt_ts(entry.get("used_at"))
        bal = get_balance()
        lines.append(f"兑换：此前已兑换（{used_at}，+{entry.get('value')}），无需重复兑换")
        if bal is not None:
            lines.append(f"当前余额：{bal}")
        push("keyruo签到: 成功1/共1", "\n".join(lines) + "\n----------------")
        return 0

    st, j = do_redeem(code)
    if st == 200 and j.get("code") == 0:
        d = j.get("data") or {}
        bal = get_balance()
        lines.append(f"兑换：成功，+{d.get('value')} 积分（{d.get('type', 'balance')}）")
        if bal is not None:
            lines.append(f"当前余额：{bal}")
        push("keyruo签到: 成功1/共1", "\n".join(lines) + "\n----------------")
        return 0
    msg = str(j.get("message") or j.get("error") or j.get("raw") or j)
    lines.append(f"兑换：失败（HTTP {st}）{msg[:200]}")
    push("keyruo签到: 成功0/共1", "\n".join(lines) + "\n----------------")
    return 1



if __name__ == "__main__":
    raise SystemExit(main())
