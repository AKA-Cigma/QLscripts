#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""重新登录 Telegram 生成 tg_session.session（薄入口，逻辑在 tg_common.py）。

用法：python3 telegram_login.py "tg绑定手机号"   # 含国家区号
"""
import sys

import tg_common

if __name__ == "__main__":
    raise SystemExit(tg_common.login_cli(sys.argv[1:]))
