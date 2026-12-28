#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
项目名称: AKA-Cigma / QLscripts
Author: AKA-Cigma
功能：linux.do Cookie 公共模块（供其他脚本复用）
- Cookie 自动续期：保存服务器下发的 Set-Cookie 到 linuxdo_cookie.json（0600），
  下次优先用存档，环境变量更换后指纹校验作废旧存档
- OAuth 授权：用登录 Cookie 走 connect.linux.do 授权，返回回调最终响应
  （调用方自行从 URL/Set-Cookie/响应体提取 token）

环境变量:
  LINUXDO_COOKIE   linux.do 登录 Cookie（connect.linux.do 请求的 Cookie 整行）

用法:
  from linuxdo_common import LinuxDoClient
  client = LinuxDoClient()                 # 读 LINUXDO_COOKIE
  resp = client.oauth_authorize(login_url) # login_url 为站点发起 OAuth 的地址
  # resp.url / resp.headers / resp.text 里找 token

Date: 2026/12/29
new Env('linuxdo_common');
"""
import hashlib
import json
import os
import re

COOKIE_FILE = os.path.join(os.path.dirname(os.path.abspath(__file__)), "linuxdo_cookie.json")
UA = os.environ.get("LINUXDO_UA") or ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
      "(KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36")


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


class LinuxDoClient:
    """linux.do 登录态客户端：Cookie 续期存档 + OAuth 授权。"""

    def __init__(self, cookie=None, env_key="LINUXDO_COOKIE"):
        self.env_cookie = (cookie or os.environ.get(env_key) or "").strip()
        self.cookie = self._load_saved() or self.env_cookie
        self.session = None

    def _load_saved(self):
        if not self.env_cookie:
            return None
        try:
            with open(COOKIE_FILE, encoding="utf-8") as f:
                entry = json.load(f)
            if entry.get("base") == _fingerprint(self.env_cookie) and entry.get("cookie"):
                return entry["cookie"]
        except Exception:
            pass
        return None

    def _save(self):
        if self.session is None or not self.env_cookie:
            return
        jar = _parse_cookie(self.cookie)
        jar.update(self.session.cookies.get_dict())
        self.cookie = '; '.join(f'{k}={v}' for k, v in jar.items())
        try:
            with open(COOKIE_FILE, "w", encoding="utf-8") as f:
                json.dump({"base": _fingerprint(self.env_cookie), "cookie": self.cookie}, f)
            os.chmod(COOKIE_FILE, 0o600)
            print("linux.do Cookie 已保存续期", flush=True)
        except Exception as e:
            print(f"linux.do Cookie 保存失败: {type(e).__name__}", flush=True)

    def _make_session(self):
        # connect.linux.do 有 Cloudflare 检查, 优先 curl_cffi 模拟 Chrome TLS 指纹
        try:
            from curl_cffi import requests as cffi_requests
            sess = cffi_requests.Session(impersonate="chrome131")
            print("linux.do client=curl_cffi impersonate=chrome131", flush=True)
        except ImportError:
            import requests
            sess = requests.Session()
            print("linux.do client=requests (未装 curl_cffi, 可能被 Cloudflare 403)", flush=True)
        sess.headers.update({"User-Agent": UA, "Cookie": self.cookie})
        proxy = os.environ.get("LINUXDO_PROXY") or ""
        if proxy:
            sess.proxies = {"http": proxy, "https": proxy}
            print("linux.do 使用代理出口", flush=True)
        self.session = sess
        return sess

    def get(self, url, **kwargs):
        """带登录 Cookie 的 GET，响应后自动保存续期 Cookie。"""
        sess = self._make_session()
        resp = sess.get(url, timeout=kwargs.pop("timeout", 20), **kwargs)
        self._save()
        return resp

    def oauth_authorize(self, login_url):
        """走 OAuth 授权：login_url 跳转到 connect.linux.do 授权页，
        提取 approve 链接点击，返回回调最终响应；失败返回 None。"""
        if not self.cookie:
            print("未配置 LINUXDO_COOKIE", flush=True)
            return None
        sess = self._make_session()
        try:
            r = sess.get(login_url, timeout=20)
            m = re.search(r'href="(/oauth2/approve/[^"]+)"', r.text)
            if not m:
                print(f"linux.do 授权页未找到 approve 链接 (status={r.status_code}, url={r.url[:80]})", flush=True)
                print(f"响应片段: {r.text[:200]!r}", flush=True)
                self._save()
                return None
            r = sess.get("https://connect.linux.do" + m.group(1), timeout=20)
            self._save()
            return r
        except Exception as e:
            print(f"linux.do OAuth 异常: {type(e).__name__} {e}", flush=True)
            return None
