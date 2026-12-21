#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
cron: 50 0 * * *
new Env('NBAPI签到')

nbapi.moyuhut.top（Sub2API）每日签到：
POST /api/v1/user/daily-checkin/claim（Bearer auth_token，空 body）。

环境变量（青龙「环境变量」里设置）：
  NBAPI_TOKENS          auth_token，多账号 & 或换行分隔（必填）
                        浏览器登录后 F12 控制台 localStorage.getItem('auth_token') 取
  NBAPI_REFRESH_TOKENS  refresh_token，与上面一一对应（可选，强烈建议填）
                        localStorage.getItem('refresh_token') 取；
                        access 过期时自动刷新并把轮换后的 token 存
                        nbapi_auth.json（0600）续期，勿提交 GitHub
  NBAPI_BASE_URL        默认 https://nbapi.moyuhut.top
  NBAPI_NOTIFY          设 false 关闭推送
"""
import datetime
import hashlib
import json
import os
import re
import urllib.error
import urllib.request

BASE = (os.environ.get("NBAPI_BASE_URL") or "https://nbapi.moyuhut.top").rstrip("/")
TZ = datetime.timezone(datetime.timedelta(hours=8))
STATE = os.path.join(os.path.dirname(os.path.abspath(__file__)), "nbapi_auth.json")

send_notify = None
if os.environ.get("NBAPI_NOTIFY", "true").lower() != "false":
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


def call(method, path, token=None, body=None):
    data = json.dumps(body).encode() if body is not None else (b"" if method == "POST" else None)
    req = urllib.request.Request(BASE + path, data=data, method=method)
    if body is not None:
        req.add_header("Content-Type", "application/json")
    if token:
        req.add_header("Authorization", "Bearer " + token)
    req.add_header("x-user-ui-request", "1")
    req.add_header("Origin", BASE)
    req.add_header("Referer", BASE + "/")
    req.add_header("User-Agent",
                   "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
                   "AppleWebKit/537.36 (KHTML, like Gecko) "
                   "Chrome/159.0.0.0 Safari/537.36")
    try:
        with urllib.request.urlopen(req, timeout=20) as r:
            return r.status, json.loads(r.read().decode("utf-8", "replace") or "{}")
    except urllib.error.HTTPError as e:
        try:
            return e.code, json.loads(e.read().decode("utf-8", "replace") or "{}")
        except Exception:
            return e.code, {}
    except (urllib.error.URLError, TimeoutError, OSError) as e:
        return 0, {"message": f"网络异常 {type(e).__name__}"}


def load_state():
    try:
        return json.load(open(STATE, encoding="utf-8"))
    except Exception:
        return {}


def save_state(state):
    tmp = STATE + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(state, f)
    os.chmod(tmp, 0o600)
    os.replace(tmp, STATE)


def describe(resp):
    data = resp.get("data") if isinstance(resp.get("data"), dict) else resp
    parts = []
    msg = resp.get("message") or resp.get("msg")
    if msg and str(msg).lower() not in ("success", "ok"):
        parts.append(str(msg))
    for key, label in (("amount", "奖励"), ("reward", "奖励"), ("balance", "余额"),
                       ("quota", "额度"), ("streak", "连续天数"),
                       ("continuous_days", "连续天数"), ("days", "天数")):
        if isinstance(data, dict) and data.get(key) is not None:
            parts.append(f"{label} {data[key]}")
    return "，".join(parts)


def main():
    split = lambda v: [t.strip() for t in re.split(r"[&\n]+", v or "") if t.strip()]
    tokens = split(os.environ.get("NBAPI_TOKENS"))
    refreshes = split(os.environ.get("NBAPI_REFRESH_TOKENS"))
    if not tokens:
        push("NBAPI签到: 成功0/共0", "未设置 NBAPI_TOKENS\n----------------")
        return 1
    state = load_state()
    today = datetime.datetime.now(TZ).strftime("%Y-%m-%d")
    results, success = [], 0
    for i, token in enumerate(tokens, 1):
        fp = hashlib.sha256(token.encode()).hexdigest()[:16]
        saved = state.get(fp) or {}
        access = saved.get("access_token") or token
        refresh = saved.get("refresh_token") or (refreshes[i - 1] if i - 1 < len(refreshes) else "")
        st, resp = call("POST", "/api/v1/user/daily-checkin/claim", access)
        if st == 401 and refresh:
            rst, rresp = call("POST", "/api/v1/auth/refresh",
                              body={"refresh_token": refresh})
            rdata = rresp.get("data") if isinstance(rresp.get("data"), dict) else rresp
            if rst == 200 and rdata.get("access_token"):
                access = rdata["access_token"]
                state[fp] = {"access_token": access,
                             "refresh_token": rdata.get("refresh_token") or refresh}
                save_state(state)
                st, resp = call("POST", "/api/v1/user/daily-checkin/claim", access)
        info = describe(resp)
        already = any(k in info for k in ("已签到", "已经签到", "重复", "already"))
        ok = already or (st == 200 and resp.get("code") in (0, 200, None))
        if st == 401:
            ok, info = False, "token 已失效，请重新取 auth_token/refresh_token"
        if ok:
            mst, me = call("GET", "/api/v1/auth/me?timezone=Asia%2FShanghai", access)
            if mst == 200:
                bal = describe(me)
                if bal and bal not in info:
                    info = f"{info}，{bal}" if info else bal
        success += bool(ok)
        line = f"{'✅' if ok else '❌'} 账号{i}：{info or ('签到成功' if ok else f'HTTP {st}')}"
        results.append(line)
        print(line, flush=True)
    push(f"NBAPI签到: 成功{success}/共{len(tokens)}",
         f"📅 {today}\n" + "\n".join(results) + "\n----------------")
    return 0 if success == len(tokens) else 1


if __name__ == "__main__":
    raise SystemExit(main())
