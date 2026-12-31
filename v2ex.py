#!/usr/bin/env python3
# coding: utf-8
'''
项目名称: AKA-Cigma / QLscripts
Author: AKA-Cigma
功能：v2ex论坛自动签到
抓电脑网页端v2ex论坛积分页面请求头的完整cookie填到环境变量'v2exck'里，多账号&连接
Date: 2024/10/31
cron: 9 8 * * *
new Env('v2ex');
'''
import requests, json, time, os, sys, re, hashlib
from lxml import html
from datetime import datetime
try:
    from notify import send
except:
    pass

accounts = os.getenv('v2exck')

if accounts is None:
    print('未检测到v2exck')
    exit(1)

accounts_list = accounts.split('&')
print(f"获取到 {len(accounts_list)} 个账号\n")

urls = ['https://www.v2ex.com/mission/daily',
    'https://www.v2ex.com',
    'https://www.v2ex.com/balance',
]

headers = {
    'accept': 'text/html,application/xhtml+xml,application/xml;q=0.9,image/avif,image/webp,image/apng,*/*;q=0.8,application/signed-exchange;v=b3;q=0.7',
    'accept-language': 'zh-CN,zh;q=0.9,zh-TW;q=0.8,en-US;q=0.7,en;q=0.6',
    'priority': 'u=0, i',
    'sec-ch-ua': '"Chromium";v="130", "Google Chrome";v="130", "Not?A_Brand";v="99"',
    'sec-ch-ua-mobile': '?0',
    'sec-ch-ua-platform': '"Windows"',
    'sec-fetch-dest': 'document',
    'sec-fetch-mode': 'navigate',
    'sec-fetch-site': 'same-origin',
    'sec-fetch-user': '?1',
    'upgrade-insecure-requests': '1',
    'user-agent': 'Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/130.0.0.0 Safari/537.36'
}


# ---- Cookie 自动续期：保存服务器下发的 Cookie，下次优先使用，失效回落环境变量 ----
COOKIE_FILE = os.path.join(os.path.dirname(os.path.abspath(__file__)), 'v2ex_cookies.json')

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
        print(f"账号{index} 已保存续期 Cookie，下次优先使用")
    except Exception as e:
        print(f"账号{index} 续期 Cookie 保存失败：{e}")

def _is_logged_in(text):
    return '每日登录奖励已领取' in text or '领取 X 铜币' in text

result = []

for i, account in enumerate(accounts_list, start=1):
    print(f"=======开始执行账号{i}=======\n")

    session = requests.Session()
    saved = _load_saved_cookie(i, account)
    cookie = saved or account
    if saved:
        print(f"账号{i} 使用上次保存的续期 Cookie")
    headers['Cookie'] = cookie

    data = session.get(urls[0], headers=headers)
    if saved and not _is_logged_in(data.text):
        print(f"账号{i} 存档 Cookie 已失效，回落环境变量 Cookie 重试")
        cookie = account
        headers['Cookie'] = cookie
        data = session.get(urls[0], headers=headers)
    cookie = _merge_cookie(cookie, session)
    headers['Cookie'] = cookie
    if data and '每日登录奖励已领取' in data.text:
        result.append(f"账号{i}今日已签到！")
    elif data and '领取 X 铜币' in data.text:
        tree = html.fromstring(data.text)
        link = tree.xpath('//input[@class="super normal button"]/@onclick')
        match  = re.search(r"'/([^']+)'", link[0])
        if match:
            url = f"/{match.group(1)}"
        else:
            result.append(f"账号{i}未获取到签到链接：{link[0]}\n")
            continue

        data = session.get(urls[1] + url, headers=headers)
        result.append(f"账号{i}已尝试签到！")
    else:
        result.append(f"账号{i}签到异常：{data}\n")

    data = session.get(urls[2], headers=headers)
    cookie = _merge_cookie(cookie, session)
    if _is_logged_in(data.text) or 'balance_area' in data.text:
        _save_cookie(i, account, cookie)
    if data and data.text:
        tree = html.fromstring(data.text)
        signin_time = tree.xpath('//table[@class="data"]/tr[2]/td[1]/small/text()')[0]
        time = datetime.fromisoformat(signin_time.replace(" +08:00", "")).date()
        today = datetime.now().date()
        if time == today:
            amount_value = tree.xpath('//table[@class="data"]/tr[2]/td[3]/span/strong/text()')
            result.append(f"今日签到成功，获得铜币：{amount_value[0]}\n")
        else:
            result.append(f"签到失败：{time}\n")

        # 查找账户余额区域
        balance_div = tree.xpath('//div[@class="balance_area bigger"]')
        if balance_div:
            balance_div = balance_div[0]  # 获取第一个匹配的余额区域

            # 提取数字和币种图片信息
            numbers = balance_div.xpath('text()')  # 提取文字部分（数字）
            image_sources = balance_div.xpath('.//img/@src')  # 提取图片路径

            # 初始化金银铜币
            gold, silver, bronze = 0, 0, 0

            # 遍历图片路径与数字对应
            index = 0
            for src in image_sources:
                while index < len(numbers) and not numbers[index].strip():
                    index += 1  # 跳过空白字符
                if index >= len(numbers):
                    break
                num = int(numbers[index].strip())  # 提取数字
                if "gold" in src:
                    gold = num
                elif "silver" in src:
                    silver = num
                elif "bronze" in src:
                    bronze = num
                index += 1

            result.append(f"金币数量：{gold}，银币数量：{silver}，铜币数量：{bronze}\n")
        else:
            result.append(f"获取余额异常：{data}\n")
    else:
        result.append(f"获取余额异常：{data}\n")

# 青龙 notify 的一言(hitokoto)请求无超时, 网络不通时会挂死数小时, 关掉
os.environ.setdefault("HITOKOTO", "false")
try:
    send("v2ex论坛签到",f"{''.join(result)}")
except Exception as e:
    print(f"消息推送失败：{e}！\n{result}\n")
