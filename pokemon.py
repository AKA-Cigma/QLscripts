#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
cron: 35 0 3-24/7 * *
new Env('宝可梦')
依赖：pip install telethon (版本>=1.36)
邀请码：https://love3.p6m6.com/#/register?code=Izay0Q4m

每月免费续费：TG 群发「激活码」取当月兑换码 → 站点 API 用优惠码
下单「入门精灵球」月付并结账（优惠后 0 元）。状态文件记录每账号
本月是否已续，本月已续静默跳过，cron 每天跑也安全。

Telegram 会话失效/第一次运行时：青龙docker运行 python3 telegram_login.py "tg绑定手机号"（带区号）（tg_session.session，与 keyruo 共用同一会话）
环境变量（POKEMON_TOKENS、POKEMON_ACCOUNTS任选一个配置即可，其余均为可选）：
  POKEMON_TOKENS     多账号 auth_data（推荐，免账密登录）：token1&token2
                     浏览器登录后 F12 控制台 localStorage.getItem('auth_data') 取
  POKEMON_ACCOUNTS   多账号账密：邮箱1###密码1&&&邮箱2###密码2（或换行分隔账号）
                     兼容单账号 POKEMON_EMAIL / POKEMON_PASSWORD
  POKEMON_BASE_URL   站点域名（默认 https://service.p6m6.com，域名失效时改这个）
  POKEMON_PLAN_ID    套餐 id（默认 8 入门精灵球）
  POKEMON_PERIOD     周期（默认 month_price）
  POKEMON_GROUP      TG 群 id（默认 -1002107439699）
  POKEMON_NOTIFY     设 false 关闭推送
  TG_API_ID / TG_API_HASH  见 tg_common.py
手动验证：python3 pokemon_renew.py --dry-run  只取码+校验优惠，不下单
"""
import asyncio
import base64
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

BASE = (os.environ.get("POKEMON_BASE_URL") or "https://service.p6m6.com").rstrip("/")
def load_accounts():
    raw = os.environ.get("POKEMON_ACCOUNTS") or ""
    accounts = []
    for part in re.split(r"&&&|\n+", raw):
        part = part.strip()
        if not part:
            continue
        if "###" in part:
            email, password = part.split("###", 1)
            accounts.append((email.strip(), password.strip()))
    if not accounts and os.environ.get("POKEMON_EMAIL"):
        accounts.append((os.environ["POKEMON_EMAIL"],
                         os.environ.get("POKEMON_PASSWORD") or ""))
    return accounts
PLAN_ID = int(os.environ.get("POKEMON_PLAN_ID") or 8)
PERIOD = os.environ.get("POKEMON_PERIOD") or "month_price"
GROUP = int(os.environ.get("POKEMON_GROUP") or -1002107439699)
TZ = datetime.timezone(datetime.timedelta(hours=8))

send_notify = None
if os.environ.get("POKEMON_NOTIFY", "true").lower() != "false":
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


# ---------- TG 取兑换码 ----------
async def fetch_code():
    """群里发「激活码」，等机器人回复并解析兑换码。返回 (code, raw)。"""
    c = tg_common.get_client()
    try:
        await c.connect()
        if not await c.is_user_authorized():
            return None, tg_common.LOGIN_HINT
        group = await c.get_entity(GROUP)
        last = await c.get_messages(group, limit=1)
        baseline = last[0].id if last else 0
        await c.send_message(group, "激活码")
        deadline = asyncio.get_event_loop().time() + 30
        while asyncio.get_event_loop().time() < deadline:
            await asyncio.sleep(2)
            msgs = [m async for m in c.iter_messages(group, min_id=baseline, reverse=True)
                    if not getattr(m, "out", False)]
            for m in msgs:
                text = m.raw_text or ""
                code = parse_code(text)
                if code:
                    return code, text
        return None, "群里 30 秒内没有带兑换码的回复"
    except Exception as e:
        return None, f"Telegram 操作异常: {type(e).__name__}"
    finally:
        await c.disconnect()


def parse_code(text):
    """从回复解析兑换码：优先「兑换码: xxx」行，其次取冒号后独立一行。"""
    m = re.search(r"兑换码[:：]\s*([^\s，。]+)", text or "")
    if m:
        return m.group(1).strip()
    lines = [ln.strip() for ln in (text or "").splitlines() if ln.strip()]
    for i, ln in enumerate(lines):
        if "兑换码" in ln and i + 1 < len(lines):
            cand = lines[i + 1]
            if " " not in cand and len(cand) <= 32:
                return cand
    return None


# ---------- 站点 API（Xboard 风格） ----------
_SRC = "nsz{gAWrkXlx08J6Eq:V4[deO1DQTCwm2oB3ty9jSYI]7RM5bHiUaf,c}KuPGpNhZLvF"
_DST = "abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789,[]{}:"
_TRANS = str.maketrans(_SRC, _DST)


def decode_body(raw):
    """响应体解码：base64 → 字符映射 ×10 → JSON（前端拦截器同款）。"""
    text = raw.decode("utf-8", "replace").strip()
    try:
        return json.loads(text)
    except ValueError:
        pass
    try:
        a = base64.b64decode(text).decode("utf-8", "replace")
        for _ in range(10):
            a = a.translate(_TRANS)
        return json.loads(a)
    except Exception:
        return {}


class Api:
    def __init__(self):
        self.token = None

    def call(self, method, path, data=None):
        url = BASE + "/api/v1" + path
        body, ctype = None, None
        if data is not None:
            boundary = "----pokemonrenew7MA4YWxkTrZu0gW"
            parts = []
            for k, v in data.items():
                if v is None:
                    continue
                parts.append(f"--{boundary}\r\nContent-Disposition: form-data; "
                             f'name="{k}"\r\n\r\n{v}\r\n')
            body = ("".join(parts) + f"--{boundary}--\r\n").encode()
            ctype = f"multipart/form-data; boundary={boundary}"
        req = urllib.request.Request(url, data=body, method=method)
        req.add_header("theme-ua", "mala-pro")
        req.add_header("User-Agent", "Mozilla/5.0 (Windows NT 10.0; Win64; x64)")
        if ctype:
            req.add_header("Content-Type", ctype)
        if self.token:
            req.add_header("Authorization", self.token)
        try:
            with urllib.request.urlopen(req, timeout=20) as r:
                return r.status, decode_body(r.read())
        except urllib.error.HTTPError as e:
            return e.code, decode_body(e.read())
        except (urllib.error.URLError, TimeoutError, OSError) as e:
            return 0, {"message": f"网络异常 {type(e).__name__}"}

    def login(self, email, password):
        st, resp = self.call("POST", "/passport/auth/login",
                             {"email": email, "password": password})
        data = resp.get("data") or {}
        self.token = data.get("auth_data") or data.get("token")
        return bool(self.token), resp.get("message") or f"HTTP {st}"


def fmt_ts(ts):
    if not ts:
        return "未知"
    return datetime.datetime.fromtimestamp(int(ts), TZ).strftime("%Y-%m-%d %H:%M")


def run_account(account, code, dry):
    """单账号续费，返回 (ok, 结果行)。account 为 ('token', 值) 或 ('pwd', 邮箱, 密码)。"""
    api = Api()
    if account[0] == "token":
        api.token = account[1]
    else:
        ok, msg = api.login(account[1], account[2])
        if not ok:
            return False, f"登录失败：{msg}"
    st, resp = api.call("GET", "/user/info")
    info = resp.get("data") or {}
    expired = info.get("expired_at")
    st, resp = api.call("POST", "/user/coupon/check",
                        {"code": code, "plan_id": PLAN_ID})
    coupon = resp.get("data") or {}
    if st != 200 or not coupon:
        msg = resp.get("message") or str(st)
        if "只能用" in msg or "已使用" in msg:
            return True, f"本月优惠券已用过，跳过（到期 {fmt_ts(expired)}）"
        return False, f"优惠码校验失败：{msg}"
    if dry:
        return True, f"dry-run 校验通过，未下单（到期 {fmt_ts(expired)}）"
    # 前端下单传校验返回的 coupon.code，不是输入原文
    st, resp = api.call("POST", "/user/order/save",
                        {"plan_id": PLAN_ID, "period": PERIOD,
                         "coupon_code": coupon.get("code") or code})
    trade_no = resp.get("data")
    if st != 200 or not trade_no or not isinstance(trade_no, str):
        return False, f"下单失败：{resp.get('message') or st}"
    # 前端免费订单也调 checkout，method 传支付方式列表第一项 id，取不到兜底 1
    method = 1
    st, resp = api.call("GET", "/user/order/getPaymentMethod")
    methods = resp.get("data") or []
    if methods and isinstance(methods, list) and isinstance(methods[0], dict) \
            and methods[0].get("id") is not None:
        method = methods[0]["id"]
    st, resp = api.call("POST", "/user/order/checkout",
                        {"trade_no": trade_no, "method": method})
    # 前端以响应 data 真值判结账成功，不只看 HTTP 状态
    if st != 200 or not resp.get("data"):
        return False, f"订单 {trade_no} 结账失败：{resp.get('message') or st}"
    # 结账后 info 到期字段延迟刷新，每 10 秒复查、总等待约 60 秒
    new_expired = None
    for attempt in range(7):
        if attempt:
            time.sleep(10)
        st, resp = api.call("GET", "/user/info")
        new_expired = (resp.get("data") or {}).get("expired_at")
        if new_expired and (not expired or new_expired > expired):
            break
    if expired and new_expired and new_expired <= expired:
        return False, (f"订单 {trade_no} 结账已返回成功，但到期未延长"
                       f"（仍为 {fmt_ts(new_expired)}），请核对")
    return True, f"续费完成 {fmt_ts(expired)} → {fmt_ts(new_expired)}"


STATE_FILE = os.path.join(os.path.dirname(os.path.abspath(__file__)),
                          "pokemon_renew_state.json")


def load_state():
    try:
        with open(STATE_FILE) as f:
            return json.load(f)
    except (OSError, ValueError):
        return {}


def save_state(state):
    tmp = STATE_FILE + ".tmp"
    with open(tmp, "w") as f:
        json.dump(state, f)
    os.replace(tmp, STATE_FILE)


def main():
    dry = "--dry-run" in sys.argv
    tokens = [t.strip() for t in re.split(r"[&\n]+", os.environ.get("POKEMON_TOKENS") or "") if t.strip()]
    accounts = [("token", t) for t in tokens] or \
        [("pwd", e, p) for e, p in load_accounts()]
    if not accounts:
        push("宝可梦续费: 成功0/共0",
             "未设置 POKEMON_TOKENS 或 POKEMON_ACCOUNTS\n----------------")
        return 1
    month = datetime.datetime.now(TZ).strftime("%Y-%m")
    state = load_state()
    if not dry and all(state.get(str(i)) == month for i in range(len(accounts))):
        print("所有账号本月已续，本次跳过", flush=True)
        return 0
    cached = state.get("coupon") or {}
    from_cache = cached.get("month") == month and bool(cached.get("code"))
    if from_cache:
        code = cached["code"]
        print(f"使用本月缓存兑换码（{code[:2]}…，共 {len(code)} 字）", flush=True)
    else:
        code, raw = asyncio.run(fetch_code())
        if not code:
            push(f"宝可梦续费: 成功0/共{len(accounts)}",
                 f"取兑换码失败：{raw[:200]}\n----------------")
            return 1
        state["coupon"] = {"month": month, "code": code}
        save_state(state)
        print(f"兑换码已获取并缓存（{code[:2]}…，共 {len(code)} 字）", flush=True)
    def run_all(code):
        results, success, failed = [], 0, []
        for i, account in enumerate(accounts, 1):
            if account[0] == "pwd" and "@" in account[1]:
                masked = account[1][:2] + "***" + account[1][account[1].find("@"):]
            else:
                masked = f"账号{i}"
            if not dry and state.get(str(i - 1)) == month:
                ok, line = True, "本月已续，跳过"
            else:
                ok, line = run_account(account, code, dry)
                if ok and not dry:
                    state[str(i - 1)] = month
                    save_state(state)
            success += ok
            results.append(f"{'✅' if ok else '❌'} {masked}：{line}")
            if not ok and "优惠码校验失败" in line:
                failed.append(i)
            print(results[-1], flush=True)
        return results, success, failed

    results, success, failed = run_all(code)
    if failed and from_cache:
        print("缓存兑换码校验失败，清缓存重新取码重试", flush=True)
        state.pop("coupon", None)
        save_state(state)
        code, raw = asyncio.run(fetch_code())
        if code:
            state["coupon"] = {"month": month, "code": code}
            save_state(state)
            results, success, failed = run_all(code)
    push(f"宝可梦续费: 成功{success}/共{len(accounts)}",
         "\n".join(results) + "\n----------------")
    return 0 if success == len(accounts) else 1


if __name__ == "__main__":
    raise SystemExit(main())
