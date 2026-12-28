#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
cron: 45 0 * * *
new Env('皮皮智绘')

pipiwangcom.com 每日签到：POST /api/v1/pc/checkin（Bearer token）。

环境变量（青龙「环境变量」里设置）：
  PIPI_TOKENS   登录 token，多账号 & 或换行分隔（必填）
                浏览器登录后 F12 控制台 localStorage.getItem('pipi_pc_token') 取
  PIPI_BASE_URL API 基址（默认 https://img.pipiwangcom.com）
  PIPI_NOTIFY   设 false 关闭推送
"""
import base64
import datetime
import json
import os
import re
import urllib.error
import urllib.request

BASE = (os.environ.get("PIPI_BASE_URL") or "https://img.pipiwangcom.com").rstrip("/")
TZ = datetime.timezone(datetime.timedelta(hours=8))

send_notify = None
if os.environ.get("PIPI_NOTIFY", "true").lower() != "false":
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


def checkin(token):
    req = urllib.request.Request(BASE + "/api/v1/pc/checkin",
                                 data=b"{}", method="POST")
    req.add_header("Content-Type", "application/json")
    req.add_header("Authorization", "Bearer " + token)
    req.add_header("Origin", "https://pipiwangcom.com")
    req.add_header("Referer", "https://pipiwangcom.com/")
    req.add_header("User-Agent",
                   "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
                   "AppleWebKit/537.36 (KHTML, like Gecko) "
                   "Chrome/159.0.0.0 Safari/537.36")
    try:
        with urllib.request.urlopen(req, timeout=20) as r:
            return r.status, json.loads(r.read().decode("utf-8", "replace"))
    except urllib.error.HTTPError as e:
        try:
            return e.code, json.loads(e.read().decode("utf-8", "replace"))
        except Exception:
            return e.code, {}
    except (urllib.error.URLError, TimeoutError, OSError) as e:
        return 0, {"message": f"网络异常 {type(e).__name__}"}


def describe(resp):
    """从响应里挑可读信息：message + 积分/天数类字段。"""
    data = resp.get("data") if isinstance(resp.get("data"), dict) else resp
    parts = []
    msg = resp.get("message") or resp.get("msg") or data.get("message")
    if msg:
        parts.append(str(msg))
    for key, label in (("points", "积分"), ("point", "积分"),
                       ("checkinPoints", "签到积分"), ("reward", "奖励"),
                       ("balance", "余额"), ("streak", "连续天数"),
                       ("continuousDays", "连续天数")):
        if isinstance(data, dict) and data.get(key) is not None:
            parts.append(f"{label} {data[key]}")
    return "，".join(parts)


def main():
    tokens = [t.strip() for t in re.split(r"[&\n]+", os.environ.get("PIPI_TOKENS") or "")
              if t.strip()]
    if not tokens:
        push("皮皮智绘签到: 成功0/共0", "未设置 PIPI_TOKENS\n----------------")
        return 1
    today = datetime.datetime.now(TZ).strftime("%Y-%m-%d")
    results, success = [], 0
    for i, token in enumerate(tokens, 1):
        # token 为 JWT 且无 refresh_token, 解析 exp 提前预警 (不回显 token)
        try:
            payload = token.split('.')[1]
            payload += '=' * (-len(payload) % 4)
            exp = json.loads(base64.urlsafe_b64decode(payload)).get('exp')
            if exp:
                days = (exp - datetime.datetime.now(TZ).timestamp()) / 86400
                print(f"账号{i} token 剩余有效期 {days:.0f} 天", flush=True)
                if days < 7:
                    results.append(f"⚠️ 账号{i} token 将于 {days:.0f} 天后过期, 请重新登录取 pipi_pc_token")
        except Exception:
            pass
        st, resp = checkin(token)
        info = describe(resp)
        already = any(k in info for k in ("已签到", "已经签到", "重复"))
        ok = st == 200 and resp.get("code") in (0, 200, None) or already
        if st == 401:
            ok, info = False, "token 已失效，请重新取 pipi_pc_token"
        success += bool(ok)
        line = f"{'✅' if ok else '❌'} 账号{i}：{info or f'HTTP {st}'}"
        results.append(line)
        print(line, flush=True)
    push(f"皮皮智绘签到: 成功{success}/共{len(tokens)}",
         f"📅 {today}\n" + "\n".join(results) + "\n----------------")
    return 0 if success == len(tokens) else 1


if __name__ == "__main__":
    raise SystemExit(main())
