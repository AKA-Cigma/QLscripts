"""
项目名称: 恩山论坛自动签到
Author: Muse & AKA-Cigma
功能：恩山论坛每日自动签到、积分恩山币查询

环境变量说明:
复制恩山论坛网页端的cookie和UA用@连接填到环境变量'ENSHAN_COOKIE'里，多账号#或&&连接或者新建
@ 连接单个账号的 Cookie 与其 UA（UA 必须与获取该 Cookie 的浏览器一致）
#或&& 连接多个账号，每个账号可用不同 UA
单账号无 UA 时可只写 Cookie（用默认 UA）；UA 留空写成 Cookie@ 亦可。
变量名：ENSHAN_COOKIE = Cookie1@UA1#Cookie2@UA2
可选 ENSHAN_ACCOUNT = 用户名###密码（多账号 &&& 分隔，与 Cookie 账号一一对应）：Cookie 失效时自动账号密码重登
可选：ENSHAN_PROBE_SIGN=true 探测签到插件是否恢复（默认关，插件已关闭）
      ENSHAN_KEEP_WAF_COOKIE=true 保留 Cookie 里的 WAF 凭据（默认剔除）
      ENSHAN_RANDOM_DELAY=秒 启动前随机延迟上限（默认 0，每天一次无需设置）
      ENSHAN_CACHE_FILE=路径 积分缓存文件（默认脚本同目录 enshan_cache.json，
        缓存积分/恩山币/贡献三项，均从网站读取；总积分=恩山币×1+贡献×300 只做校验）
      ENSHAN_FORCE_CREDIT_PAGE=true 强制访问积分页（默认关：先读自己主题/回复作者栏的恩山币/贡献，不进 spacecp 敏感路径）

示例:
Cookie1@UA1#Cookie2@UA2
Cookie1@UA1&&Cookie2@UA2
Cookie1@UA1

Date: 2026/12/19
cron: 5 0 * * *
new Env('恩山论坛');
"""
import hashlib
import html as _html_lib
import json
import os
import sys
import random
import re
import time
import requests
from datetime import datetime
try:
    from zoneinfo import ZoneInfo
    _TZ = ZoneInfo('Asia/Shanghai')
except Exception:
    _TZ = None

# ---------------- 统一通知模块加载 ----------------
try:
    from notify import send
except Exception:
    def send(title, content):
        pass

# 配置项
enshan_cookie = os.environ.get('ENSHAN_COOKIE', '')
privacy_mode = os.getenv("PRIVACY_MODE", "true").lower() == "true"

# 恩山论坛配置
# 注意：right.com.cn 的路径大小写会影响可访问性；站点实际使用的是 /forum
BASE_URL = 'https://www.right.com.cn/forum'

# 积分读取（2026-12-19 在浏览器实测页面与站点 JS 后确认）：
# - 页眉「积分: N」链接 id=extcreditmenu，href 为 ...ac=credit&showcredit=1；
#   下拉容器 extcreditmenu_menu 不在原始页面里，悬停时 common_extra.js 的
#   _showCreditmenu 创建容器并 ajaxget 该 href，ajax.js 再拼
#   &inajax=1&ajaxtarget=extcreditmenu_menu。响应只含贡献/恩山币两项。
# - 积分页 op=base 正文同时含恩山币/贡献/总积分三项。
# 青龙实测（2026-12-19）：home.php 整条路径被 ESA 滑块拦截，只有 forum.php
# 放行。因此默认先走 forum.php 路径：guide?view=my 里 normalthread_<tid>
# 是自己的主题列表行，打开该主题后楼主作者栏含「N 主题 C 贡献 R 回帖」
# 与「恩山币 X 币」，去标签后可直读贡献/恩山币。
# 无自己主题时回落到自己回过帖的主题：guide?view=my&type=reply 的
# findpost 链接 301 跳转到自己回复所在页，按用户名锚定自己那层楼的作者栏。
# 读取顺序：自己主题作者栏 -> 回帖作者栏 -> AJAX 下拉接口 -> 积分页 op=base；
# 都读不到就维持未知，不推测。被 403/滑块拦时立即停，不再连打。
CREDIT_MENU_URL = (f'{BASE_URL}/home.php?mod=spacecp&ac=credit&showcredit=1'
                   f'&inajax=1&ajaxtarget=extcreditmenu_menu')
CREDIT_URLS = [
    f'{BASE_URL}/home.php?mod=spacecp&ac=credit&op=base',
]

# 签到插件候选页（按顺序探测）。2026-12 实测 erling_qd 已返回
# 「插件不存在或已关闭」；恩山现行奖励是每日登录访问 +1 恩山币，
# 因此探测不到可用插件时回落到每日登录访问，不再硬 POST 已关闭的插件。
SIGN_PAGE_URLS = [
    f'{BASE_URL}/erling_qd-sign_in.html',
    f'{BASE_URL}/k_misign-sign.html',
    f'{BASE_URL}/plugin.php?id=k_misign:sign',
]

# 插件已确认关闭，且 ESA 对 spacecp/plugin 等敏感路径的风控明显严于 forum.php：
# 短时间多次请求会从放行升级为滑块/403。因此默认不再探测签到插件，
# 全程只发 forum.php + 积分页两个请求；想确认插件是否恢复时设
# ENSHAN_PROBE_SIGN=true 手动跑一次即可，不要反复手动运行。
PROBE_SIGN = os.getenv('ENSHAN_PROBE_SIGN', 'false').lower() == 'true'

# UA 必须与获取 Cookie 的浏览器一致（WAF 的放行凭据通常绑定 UA + IP）。
# 在青龙里设置环境变量 ENSHAN_UA 为你浏览器里复制的完整 UA。
USER_AGENT = os.environ.get(
    'ENSHAN_UA',
    'Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 '
    '(KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36',
)

# requests 没有 brotli 时声明 br 会拿到解不开的乱码，formhash 正则自然匹配不到。
try:
    import brotli  # noqa: F401
    _ENCODING = 'gzip, deflate, br'
except Exception:
    _ENCODING = 'gzip, deflate'

HEADERS = {
    'User-Agent': USER_AGENT,
    'Accept': 'text/html,application/xhtml+xml,application/xml;q=0.9,image/avif,image/webp,image/apng,*/*;q=0.8,application/signed-exchange;v=b3;q=0.7',
    'Accept-Language': 'zh-CN,zh;q=0.9,en;q=0.8',
    'Accept-Encoding': _ENCODING,
    'Connection': 'keep-alive',
    'Upgrade-Insecure-Requests': '1',
    'Cache-Control': 'max-age=0'
}

# 阿里云 ESA/WAF 的放行 Cookie：绑定 IP/UA 且短时效。
# 把浏览器里的旧值带到另一台机器（青龙）上重放，反而容易被判定异常并升级为滑块验证，
# 因此默认剔除，让 WAF 重新下发 arg1 挑战（脚本能算 acw_sc__v2）。
# 若脚本与浏览器同 IP 且 Cookie 刚复制，可设 ENSHAN_KEEP_WAF_COOKIE=true 保留。
WAF_COOKIE_KEYS = {'acw_tc', 'cdn_sec_tc', 'acw_sc__v2', 'acw_sc__v3'}
KEEP_WAF_COOKIE = os.getenv('ENSHAN_KEEP_WAF_COOKIE', 'false').lower() == 'true'


def strip_waf_cookies(cookie_str):
    if KEEP_WAF_COOKIE:
        return cookie_str
    kept, dropped = [], []
    for raw in cookie_str.split(';'):
        part = raw.strip()
        if not part or '=' not in part:
            continue
        key = part.split('=', 1)[0].strip()
        (dropped if key in WAF_COOKIE_KEYS else kept).append(part)
    if dropped:
        print(f"🧹 已剔除 {len(dropped)} 个旧 WAF Cookie（acw_*/cdn_sec_tc），等待 WAF 重新下发挑战")
    return '; '.join(kept)


def mask_username(username):
    """用户名脱敏处理"""
    if not username:
        return username

    if privacy_mode:
        if len(username) <= 2:
            return '*' * len(username)
        elif len(username) <= 4:
            return username[0] + '*' * (len(username) - 2) + username[-1]
        else:
            return username[0] + '*' * 3 + username[-1]
    return username


def format_notification(results):
    success_count = sum(1 for r in results if r.get("success"))
    title = f"恩山论坛每日签到: 成功{success_count}/共{len(results)}"

    content_lines = []
    for i, res in enumerate(results, 1):
        status_text = "签到成功" if res.get("success") else "签到失败"
        msg_text = (res.get("msg") or ("签到成功" if res.get("success") else "签到失败"))[:300]
        # 注意 0 是有效余额（贡献常见为 0），不能用 `or` 判空。
        coin_text = res.get("coin")
        coin_text = "未知" if coin_text in (None, "") else coin_text
        point_text = res.get("point")
        point_text = "未知" if point_text in (None, "") else point_text
        contribution_text = res.get("contribution")
        contribution_part = (
            f" | 贡献 {contribution_text}分"
            if contribution_text not in (None, "", "未知") else " | 贡献 未知"
        )
        earned_text = res.get("earned") or ""
        earned_part = f" ({earned_text})" if earned_text else ""

        line = (
            f"账号 [{i}]\n"
            f"结果: {status_text}\n"
            f"提示: {msg_text}\n"
            f"余额: 恩山币 {coin_text}{earned_part}{contribution_part} | 积分 {point_text}\n"
            f"----------------"
        )
        content_lines.append(line)

    return title, "\n".join(content_lines)


def push_notification(title, content):
    print(f"\n{title}\n{content}")
    try:
        send(title, content)
    except Exception as e:
        print(f"消息推送失败：{e}")


def parse_accounts(env_value):
    """解析 ENSHAN_COOKIE，返回 [(cookie, ua_or_None), ...]。

    格式：Cookie1@UA1#Cookie2@UA2（@ 连接 Cookie 与 UA，# 连接账号）。
    UA 以 Mozilla/ 开头识别，因此 Cookie 值里即使含 @ 也不会误切；
    兼容旧格式：换行 / && 分隔多账号、无 UA 时用默认 UA。
    """
    if not env_value:
        return []
    value = env_value.strip().strip('"').strip("'")
    accounts = []
    for chunk in re.split(r'#|\n|&&', value):
        chunk = chunk.strip()
        if not chunk:
            continue
        cookie, ua = chunk, None
        m = re.search(r'@(Mozilla/.*)$', chunk, re.S)
        if m:
            cookie, ua = chunk[:m.start()].strip(), m.group(1).strip()
        elif chunk.endswith('@'):
            cookie = chunk[:-1].strip()
        if cookie:
            accounts.append((cookie, ua or None))
    # 按 Cookie 去重，保留首次出现的 UA
    seen, unique = set(), []
    for cookie, ua in accounts:
        if cookie not in seen:
            seen.add(cookie)
            unique.append((cookie, ua))
    return unique


# ---------------- 积分缓存 ----------------
# 积分页被滑块拦截时，用缓存里的昨日积分/恩山币与今日页眉积分对比，
# 自动判断每日登录奖励是否到账。缓存只存 uid 与数值，不存 Cookie。
CACHE_FILE = os.environ.get(
    'ENSHAN_CACHE_FILE',
    os.path.join(os.path.dirname(os.path.abspath(__file__)), 'enshan_cache.json'),
)


def _today_str():
    return datetime.now(_TZ).strftime('%Y-%m-%d')


# 总积分公式：总积分 = 恩山币×1 + 贡献×300（积分页公式原文）。
# 公式只做校验：所有数值必须从网站读取，缺失项维持 None，不换算补齐。
COIN_WEIGHT = 1
CONTRIBUTION_WEIGHT = 300


def _to_int(value):
    """把 '135' / '1,350币' / 135 转 int；'未知'/None/无数字返回 None。保留负号。"""
    if value is None or isinstance(value, bool):
        return None
    if isinstance(value, int):
        return value
    m = re.search(r'-?\d[\d,]*', str(value))
    return int(m.group(0).replace(',', '')) if m else None


def normalize_credits(point=None, coin=None, contribution=None):
    """整理网站直读的积分/恩山币/贡献，只校验、不换算补齐，返回 dict。

    所有数值必须从网站读取：缺失项维持 None（未知），即使另外两项已知
    也不用 总积分=恩山币+贡献×300 推出第三项。
    inconsistent=True 表示三项都读到但与公式对不上（保留页面直读值，不覆盖）。
    derived 恒为空列表，仅为兼容旧调用保留。
    """
    point, coin, contribution = _to_int(point), _to_int(coin), _to_int(contribution)
    inconsistent = (
        point is not None and coin is not None and contribution is not None
        and point != coin * COIN_WEIGHT + contribution * CONTRIBUTION_WEIGHT
    )
    return {
        'point': point, 'coin': coin, 'contribution': contribution,
        'derived': [], 'inconsistent': inconsistent,
    }


COOKIE_STORE_FILE = os.environ.get(
    'ENSHAN_COOKIE_FILE',
    os.path.join(os.path.dirname(os.path.abspath(__file__)), 'enshan_cookies.json'),
)


def _cookie_fingerprint(cookie):
    return hashlib.sha256(cookie.encode()).hexdigest()[:16]


def load_saved_cookie(index, env_cookie):
    """读取上次运行保存的续期 Cookie；环境变量 Cookie 已更换时不用旧存档。"""
    try:
        with open(COOKIE_STORE_FILE, 'r', encoding='utf-8') as f:
            store = json.load(f)
        entry = store.get(str(index)) or {}
        if entry.get('base') == _cookie_fingerprint(env_cookie) and entry.get('cookie'):
            return entry['cookie']
    except (OSError, ValueError):
        pass
    return None


def save_cookie(index, env_cookie, cookie):
    """保存服务器续期后的 Cookie（0600），下次优先使用，延长登录态。"""
    try:
        try:
            with open(COOKIE_STORE_FILE, 'r', encoding='utf-8') as f:
                store = json.load(f)
        except (OSError, ValueError):
            store = {}
        store[str(index)] = {'base': _cookie_fingerprint(env_cookie),
                             'cookie': cookie,
                             'saved_at': datetime.now().strftime('%Y-%m-%d %H:%M:%S')}
        tmp = COOKIE_STORE_FILE + '.tmp'
        with open(tmp, 'w', encoding='utf-8') as f:
            json.dump(store, f, ensure_ascii=False)
        os.chmod(tmp, 0o600)
        os.replace(tmp, COOKIE_STORE_FILE)
        print('💾 已保存续期 Cookie，下次优先使用')
    except OSError as e:
        print(f'⚠️ 续期 Cookie 保存失败: {e}')


def load_cache():
    try:
        with open(CACHE_FILE, 'r', encoding='utf-8') as f:
            data = json.load(f)
        return data if isinstance(data, dict) else {}
    except Exception:
        return {}


def save_cache(cache):
    try:
        tmp = CACHE_FILE + '.tmp'
        with open(tmp, 'w', encoding='utf-8') as f:
            json.dump(cache, f, ensure_ascii=False, indent=2)
        os.replace(tmp, CACHE_FILE)
        return True
    except Exception as e:
        print(f'⚠️ 积分缓存写入失败（{CACHE_FILE}）: {e}')
        return False


def judge_by_cache(entry, today, point, coin, contribution=None):
    """根据缓存判断签到状态，返回 (判定, 说明)。

    confirmed=奖励已到账确认；already=今日已记录成功；
    presumed=登录访问完成但数值无变化/无从对比（恩山币可能单独入账）；
    first=首次运行建立基线。
    新旧两侧都只用实读/缓存原值，不按公式补齐；
    今日只读到总积分时只对比总积分，不用缓存贡献推测今日恩山币。
    两侧恩山币都已知时只按恩山币判定：贡献变动会让总积分 ±300，
    不能把贡献带来的积分上涨误判为签到奖励到账。
    """
    if not entry:
        return 'first', '首次运行，已建立积分缓存基线'
    if entry.get('last_success_date') == today:
        return 'already', '今日已签到（积分缓存记录）'
    if entry.get('date', '') < today:
        old = normalize_credits(entry.get('point'), entry.get('coin'),
                                entry.get('contribution'))
        now = normalize_credits(point, coin, contribution)
        old_coin, old_point = old['coin'], old['point']
        coin, point = now['coin'], now['point']
        if coin is not None and old_coin is not None:
            if coin > old_coin:
                return 'confirmed', f'签到成功（恩山币 {old_coin}→{coin}，奖励已到账）'
            if coin < old_coin:
                return 'presumed', f'已完成登录访问（恩山币 {old_coin}→{coin}，有减少，可能为消费）'
            return 'presumed', f'已完成登录访问（恩山币与昨日相同，今日奖励可能已在首次访问时领取或尚未入账）'
        if point is not None and old_point is not None and point > old_point:
            return 'confirmed', f'签到成功（积分 {old_point}→{point}，奖励已到账）'
        if point is not None and old_point is not None and point < old_point:
            return 'presumed', f'已完成登录访问（积分 {old_point}→{point}，有减少，可能为消费）'
        return 'presumed', '已完成登录访问（积分与昨日相同，恩山币可能单独入账，待积分页恢复后核对）'
    return 'presumed', '已完成登录访问（今日基线已建立）'


def extract_number(text):
    """从文本中提取数字（无数字返回 0，保留负号）"""
    value = _to_int(text)
    return value if value is not None else 0


def extract_first(text, patterns, default=None, flags=0):
    """按顺序尝试正则，返回第一个匹配到的 group(1)（strip后）。"""
    for pattern in patterns:
        match = re.search(pattern, text, flags)
        if match:
            value = match.group(1)
            return value.strip() if isinstance(value, str) else value
    return default


# 标签与数值之间可夹 HTML 标签/&nbsp;/空白，实测两种页面形态：
#   页眉下拉：<li> 贡献: <span id="hcredit_1">0分</span></li>
#             <li> 恩山币: <span id="hcredit_2">135币</span></li>
#             <a id="extcreditmenu" ...>积分: 135</a>
#   积分页：  <em> 恩山币: </em>135 币 / <em> 贡献: </em>0 分 / <em>积分: </em>135
# 旧正则要求冒号后紧跟数字，被 <span> 挡住导致恩山币=None，故统一用 _GAP 跨标签。
_GAP = r'(?:\s|&nbsp;|<[^>]+>)*'
_NUM = r'(-?[\d,]+)'


def parse_credits(html):
    """从任意论坛页（页眉下拉或积分页）解析积分/恩山币/贡献。

    返回 normalize_credits 的 dict（int 或 None，含 derived/inconsistent）。
    标签式匹配优先，hcredit_1=贡献 / hcredit_2=恩山币 的 id 式作兜底；
    公式原文「总积分=(恩山币X1)+(贡献X300)」无冒号，不会被误匹配。
    """
    if not html:
        return normalize_credits()
    coin = extract_first(html, patterns=[
        rf'恩山币{_GAP}[:：]{_GAP}{_NUM}\s*(?:币|nb)',
        rf'恩山币{_GAP}[:：]{_GAP}{_NUM}',
        rf'id=["\']hcredit_2["\'][^>]*>{_GAP}{_NUM}',
        rf'hcredit_2["\']\s*\)\s*\.innerHTML\s*=\s*["\']\s*{_NUM}',
    ], default=None, flags=re.S)
    contribution = extract_first(html, patterns=[
        rf'贡献{_GAP}[:：]{_GAP}{_NUM}\s*分',
        rf'贡献{_GAP}[:：]{_GAP}{_NUM}',
        rf'id=["\']hcredit_1["\'][^>]*>{_GAP}{_NUM}',
        rf'hcredit_1["\']\s*\)\s*\.innerHTML\s*=\s*["\']\s*{_NUM}',
    ], default=None, flags=re.S)
    point = extract_first(html, patterns=[
        rf'id=["\']extcreditmenu["\'][^>]*>{_GAP}积分\s*[:：]{_GAP}{_NUM}',
        rf'<em>{_GAP}积分\s*[:：]{_GAP}</em>{_GAP}{_NUM}',
        rf'(?<!总)积分\s*[:：]{_GAP}{_NUM}',
    ], default=None, flags=re.S)
    if coin is None or contribution is None or point is None:
        # 文本兜底：去标签后按「标签: 数值 单位」匹配（实测渲染文本形态：
        # 恩山币: 135 币 / 贡献: 0 分 / 积分: 135）。只补缺失项。
        text = re.sub(r'\s+', ' ', _html_lib.unescape(re.sub(
            r'<[^>]+>', ' ', re.sub(r'<script.*?</script>', ' ', html, flags=re.S))))
        if coin is None:
            # 作者栏形态（无冒号）：恩山币 135 币；回复表单的「阅读权限 恩山币
            # 本版积分规则」无数值+币，不会误匹配。
            coin = extract_first(text, [rf'恩山币\s*[:：]\s*{_NUM}\s*币',
                                        rf'恩山币\s+{_NUM}\s*币'])
        if contribution is None:
            # 作者栏形态（数值在前）：1 主题 0 贡献 13 回帖。必须带「主题」
            # 上下文锚定，否则「贡献 13 回帖」会把回帖数误当贡献。
            contribution = extract_first(text, [rf'贡献\s*[:：]\s*{_NUM}\s*分',
                                                rf'主题\s+{_NUM}\s+贡献\s+(?:-?[\d,]+)\s+回帖'])
        if point is None:
            point = extract_first(text, [rf'(?<!总)积分\s*[:：]\s*{_NUM}'])
    credits = normalize_credits(point, coin, contribution)
    if credits['inconsistent']:
        print(f"⚠️ 积分换算不一致：页面积分={credits['point']}，"
              f"恩山币 {credits['coin']} + 贡献 {credits['contribution']}×300 = "
              f"{credits['coin'] + credits['contribution'] * CONTRIBUTION_WEIGHT}"
              f"（保留页面直读值）")
    return credits


def parse_sidebar_credits(html, username):
    """在主题页里按用户名锚定自己那层楼的作者栏，解析恩山币/贡献。

    回过帖的主题页有多个作者栏，直接取第一个会读到别人的数值。
    实测去标签文本中用户名在页眉出现一次、在自己作者栏出现两次，
    作者栏数值（主题 N 贡献 / 恩山币 X 币）在用户名后 400 字内；
    窗口不能放大到 1000，否则页眉段会串到第一个作者的数值。
    返回 normalize_credits dict（point 取页眉积分），未命中返回 None。
    """
    if not html or not username:
        return None
    text = re.sub(r'\s+', ' ', _html_lib.unescape(re.sub(
        r'<[^>]+>', ' ', re.sub(r'<script.*?</script>', ' ', html, flags=re.S))))
    for m in re.finditer(re.escape(username), text):
        seg = text[m.start():m.start() + 400]
        contribution = extract_first(
            seg, [rf'主题\s+{_NUM}\s+贡献\s+(?:-?[\d,]+)\s+回帖'])
        coin = extract_first(seg, [rf'恩山币\s+{_NUM}\s*币'])
        if contribution is not None and coin is not None:
            point = extract_first(html, patterns=[
                rf'id=["\']extcreditmenu["\'][^>]*>{_GAP}积分\s*[:：]{_GAP}{_NUM}',
                rf'(?<!总)积分\s*[:：]{_GAP}{_NUM}',
            ], default=None, flags=re.S)
            credits = normalize_credits(point, coin, contribution)
            # 页眉段若串到第一个作者的数值，与页眉总积分公式对不上，跳过。
            if not credits['inconsistent']:
                return credits
    return None


# ============ 阿里云 WAF（acw_sc__v2）求解 ============
_WAF_PERM = [0xf, 0x23, 0x1d, 0x18, 0x21, 0x10, 0x1, 0x26, 0xa, 0x9, 0x13, 0x1f, 0x28, 0x1b,
             0x16, 0x17, 0x19, 0xd, 0x6, 0xb, 0x27, 0x12, 0x14, 0x8, 0xe, 0x15, 0x20, 0x1a,
             0x2, 0x1e, 0x7, 0x4, 0x11, 0x5, 0x3, 0x1c, 0x22, 0x25, 0xc, 0x24]
_WAF_KEY = "3000176000856006061501533003690027800375"


def _unsbox(arg1):
    out = [''] * len(arg1)
    for i in range(len(arg1)):
        for j in range(len(_WAF_PERM)):
            if _WAF_PERM[j] == i + 1:
                out[j] = arg1[i]
    return ''.join(out)


def _hex_xor(a, b):
    n = min(len(a), len(b)) // 2
    return ''.join(format(int(a[i * 2:i * 2 + 2], 16) ^ int(b[i * 2:i * 2 + 2], 16), '02x')
                   for i in range(n))


def solve_acw_sc_v2(arg1):
    """把页面里的 arg1 算出 acw_sc__v2 cookie"""
    return _hex_xor(_unsbox(arg1.strip()), _WAF_KEY)


class EnShanSigner:
    name = "恩山论坛"

    def __init__(self, cookie: str, index: int = 1, user_agent: str = None,
                 env_cookie: str = None):
        self.env_cookie = env_cookie or cookie
        self.cookie = strip_waf_cookies(cookie)
        self.user_agent = user_agent or USER_AGENT
        self.headers = {**HEADERS, 'User-Agent': self.user_agent}
        self.index = index
        self.session = requests.Session()
        self.session.headers.update(self.headers)
        self.session.headers['Cookie'] = cookie

        # 用户信息
        self.user_name = None
        self.user_group = None
        self.coin_before = None
        self.point_before = None
        self.contribution = None
        self.contribution_before = None
        self.coin_after = None
        self.point_after = None
        self.contribution_after = None
        self.formhash = None
        self.uid = None
        self._credit_blocked = False
        self._own_tid = None
        self.cache_key = None
        self.cache_entry = None
        self.cache_verdict = None

    def login_with_password(self, username, password):
        """Cookie 失效时账号密码重登（Discuz 登录表单，cookietime 拉满）。
        成功返回 True 并更新 self.cookie；遇验证码/滑块立即停，不连打。"""
        login_url = f'{BASE_URL}/member.php?mod=logging&action=login'
        ok, msg, html = self._pass_waf(login_url)
        if not ok:
            print(f'⚠️ 自动登录取登录页失败: {msg}')
            return False
        formhash = self._extract_formhash(html)
        if not formhash:
            print('⚠️ 自动登录未取到 formhash')
            return False
        if 'seccode' in html or 'captcha' in html.lower():
            print('⚠️ 登录页要求验证码，自动登录无法继续，请手动更新 Cookie')
            return False
        # 登录表单 action 带 loginhash，缺了服务端直接判登录失败（实测）
        lh = re.search(r'loginhash=([A-Za-z0-9]+)', html)
        loginhash = lh.group(1) if lh else ''
        data = {
            'formhash': formhash,
            'referer': f'{BASE_URL}/forum.php',
            'username': username,
            'password': password,
            'questionid': '0',
            'answer': '',
            'cookietime': '2592000',
        }
        try:
            headers = self._get_clearance_headers()
            headers['Referer'] = login_url
            headers['Content-Type'] = 'application/x-www-form-urlencoded'
            resp = self.session.post(
                f'{BASE_URL}/member.php?mod=logging&action=login&loginsubmit=yes&inajax=1&loginhash={loginhash}',
                data=data, headers=headers, timeout=25)
        except Exception as e:
            print(f'⚠️ 自动登录请求异常: {type(e).__name__}')
            return False
        self._merge_response_cookies(resp)
        text = resp.text or ''
        # 登录接口 inajax 返回 XML，CDATA 里是结果文案，打出来定位失败原因
        m = re.search(r'<!\[CDATA\[(.*?)\]\]>', text, re.S)
        snippet = re.sub(r'<[^>]+>', ' ', m.group(1) if m else text)
        snippet = re.sub(r'\s+', ' ', snippet).strip()[:200]
        print(f'🔍 登录响应: {snippet}')
        if '_auth=' in self.cookie and ('succeed' in text or '欢迎' in text):
            # 以 auth 是否更新为准，最终由重跑签到验证 uid
            print('🔑 自动登录请求已提交，重跑签到验证')
            return True
        print('⚠️ 自动登录未成功（可能密码错误或需验证码）')
        return False

    def _sync_cookie_header(self):
        self.session.headers['Cookie'] = self.cookie

    @staticmethod
    def _upsert_cookie(base_cookies, new_cookie_kv):
        if not new_cookie_kv or '=' not in new_cookie_kv:
            return base_cookies
        new_key, new_value = new_cookie_kv.split('=', 1)
        new_key = new_key.strip()
        new_value = new_value.strip()

        parts = []
        replaced = False
        for raw in base_cookies.split(';'):
            part = raw.strip()
            if not part or '=' not in part:
                continue
            key, value = part.split('=', 1)
            key = key.strip()
            if key == new_key:
                parts.append(f"{new_key}={new_value}")
                replaced = True
            else:
                parts.append(f"{key}={value.strip()}")
        if not replaced:
            parts.append(f"{new_key}={new_value}")
        return '; '.join(parts)

    @staticmethod
    def _extract_formhash(html):
        patterns = [
            r'name=["\']formhash["\'][^>]*?value=["\']([0-9a-fA-F]+)["\']',
            r'value=["\']([0-9a-fA-F]+)["\'][^>]*?name=["\']formhash["\']',
            r'formhash=([0-9a-fA-F]{6,})',
            r'["\']formhash["\']\s*[:=]\s*["\']([0-9a-fA-F]+)["\']',
        ]
        return extract_first(html, patterns=patterns, default=None, flags=re.S)

    @staticmethod
    def _is_captcha_page(html):
        """阿里云 ESA 滑块验证页的特征（与 arg1 JS 挑战不同，requests 无法完成）。"""
        markers = (
            'initAliyunCaptcha', 'aliyunCaptcha', 'AliyunCaptcha',
            'id="renderData"', 'sceneId', '请完成以下操作，验证您是真人',
            'alibaba cloud esa', '阿里云esa',
        )
        low = html.lower()
        return any(m.lower() in low for m in markers)

    @staticmethod
    def _discuz_message(html):
        """提取 Discuz 提示页的正文（如「插件不存在或已关闭」），避免把整页 HTML 打进日志。"""
        m = re.search(r'id="messagetext"[^>]*>\s*<p>(.*?)</p>', html, re.S)
        if not m:
            m = re.search(r'class="alert_(?:error|right|info)"[^>]*>\s*<p>(.*?)</p>', html, re.S)
        if not m:
            return ''
        text = re.sub(r'<[^>]+>', '', m.group(1))
        return re.sub(r'\s+', ' ', text).strip()[:200]

    def _apply_credits(self, credits, is_after=False):
        """把 parse_credits/normalize_credits 的结果写入 before/after 字段（存字符串）。

        只覆盖读到的值，None 不清掉已有值；contribution 同步为最新读数。
        """
        def _s(v):
            return None if v is None else str(v)
        if is_after:
            if credits.get('coin') is not None:
                self.coin_after = _s(credits['coin'])
            if credits.get('point') is not None:
                self.point_after = _s(credits['point'])
            if credits.get('contribution') is not None:
                self.contribution_after = _s(credits['contribution'])
                self.contribution = self.contribution_after
        else:
            if credits.get('coin') is not None and self.coin_before is None:
                self.coin_before = _s(credits['coin'])
            if credits.get('point') is not None and self.point_before is None:
                self.point_before = _s(credits['point'])
            if credits.get('contribution') is not None:
                self.contribution_before = _s(credits['contribution'])
                self.contribution = self.contribution_before

    def _parse_header_info(self, html, update_credits=True):
        """从任意论坛页的页眉解析用户名/积分/恩山币/贡献/用户组，返回总积分（字符串或 None）。

        update_credits=False 时只取用户名/用户组（积分页 after 阶段用，
        避免把签到后数值写进 before 字段）。
        """
        name = extract_first(html, patterns=[
            r'title="访问我的空间">([^<]+)</a>',
            r'class="vwmy[^"]*"[^>]*>(?:<a[^>]*>)?([^<]+)',
        ], default=None, flags=re.S)
        if name and not self.user_name:
            self.user_name = name
        group = extract_first(html, patterns=[
            r'用户组\s*[:：]\s*([^<\s]+)</a>',
        ], default=None, flags=re.S)
        if group and not self.user_group:
            self.user_group = group
        # 页眉积分下拉里就有明细（总积分=恩山币×1+贡献×300），实测形态：
        # 贡献: <span id="hcredit_1">0分</span> / 恩山币: <span id="hcredit_2">135币</span>
        # 统一走 parse_credits 跨标签解析，无需再进 spacecp 积分页。
        credits = parse_credits(html)
        if update_credits:
            self._apply_credits(credits, is_after=False)
        return None if credits['point'] is None else str(credits['point'])

    def _get_clearance_headers(self):
        return {
            'User-Agent': self.user_agent,
            'Accept': (
                'text/html,application/xhtml+xml,application/xml;q=0.9,'
                'image/avif,image/webp,image/apng,*/*;q=0.8'
            ),
            'Accept-Encoding': _ENCODING,
            'Pragma': 'no-cache',
            'Cache-Control': 'no-cache',
            'Accept-Language': 'zh-CN,zh;q=0.9',
            'Upgrade-Insecure-Requests': '1',
            'Sec-Fetch-Site': 'same-origin',
            'Sec-Fetch-Mode': 'navigate',
            'Sec-Fetch-User': '?1',
            'Sec-Fetch-Dest': 'document',
            'Referer': f'{BASE_URL}/forum.php',
            'Cookie': self.cookie,
        }

    def _merge_response_cookies(self, response):
        # WAF 的 acw_tc 等常下发在 302 跳转响应上，只看最终响应会丢。
        for resp in list(getattr(response, 'history', [])) + [response]:
            for name, value in resp.cookies.items():
                self.cookie = self._upsert_cookie(self.cookie, f"{name}={value}")
        self._sync_cookie_header()

    def _pass_waf(self, url=None, max_rounds=4):
        """用页面里的 arg1 算出 acw_sc__v2，通过阿里云 WAF"""
        url = url or f'{BASE_URL}/forum.php'
        text = ''
        for rnd in range(1, max_rounds + 1):
            try:
                resp = self.session.get(url, headers=self._get_clearance_headers(),
                                        timeout=25, allow_redirects=True)
            except (requests.ConnectionError, requests.Timeout) as e:
                if rnd == 1:
                    print(f'⚠️ 网络异常，3 秒后重试一次: {type(e).__name__}')
                    time.sleep(3)
                    continue
                return False, f'请求页面失败（网络异常）: {type(e).__name__}', ''
            except Exception as e:
                return False, f'请求页面失败: {e}', ''
            self._merge_response_cookies(resp)
            text = resp.text
            title_m = re.search(r'<title[^>]*>(.*?)</title>', text, re.S | re.I)
            title = re.sub(r'\s+', ' ', title_m.group(1)).strip()[:60] if title_m else ''
            print(f'🔍 第{rnd}轮 status={resp.status_code} len={len(text)} '
                  f'final_url={resp.url} title={title!r} '
                  f'captcha={self._is_captcha_page(text)} arg1={"var arg1=" in text}')

            if self._is_captcha_page(text):
                return False, ('阿里云 ESA 滑块验证（非 arg1 挑战，requests 无法完成）；'
                               '需同 IP 浏览器放行后更新 Cookie，或改用真实浏览器运行'), text

            m = re.search(r"var arg1='([0-9A-Fa-f]+)'", text)
            if m:
                val = solve_acw_sc_v2(m.group(1))
                self.cookie = self._upsert_cookie(self.cookie, f'acw_sc__v2={val}')
                self._sync_cookie_header()
                print(f'🧩 第{rnd}轮 已算出 acw_sc__v2（值不打印）')
                continue

            # ESA 有时先回 403 + JS 跳转脚本（同时 Set-Cookie 下发新 WAF 凭据），
            # 浏览器会带新 Cookie 重新加载目标页；requests 不执行 JS，需手动跟随。
            # 实测 2026-12-19: 403 len=125, window.location.href="/forum/forum.php"
            js_m = re.search(r'window\.location\.href\s*=\s*["\']([^"\']+)["\']', text) \
                or re.search(r'location\.replace\(\s*["\']([^"\']+)["\']', text)
            if js_m and rnd < max_rounds:
                target = js_m.group(1)
                if target.startswith('/'):
                    target = 'https://www.right.com.cn' + target
                if target.startswith(BASE_URL):
                    print(f'↪️ 第{rnd}轮 ESA JS 跳转 -> {target}，带新下发的 Cookie 重试')
                    url = target
                    time.sleep(1.5)
                    continue

            if resp.status_code >= 400:
                preview = re.sub(r'\s+', ' ', re.sub(r'<[^>]+>', ' ', text)).strip()[:120]
                print(f'🔍 HTTP {resp.status_code} 响应摘要: {preview!r}')
                return False, f'HTTP {resp.status_code}，未拿到论坛页面', text

            return True, 'WAF已通过', text

        return False, f'arg1 挑战 {max_rounds} 轮仍未通过', text

    def daily_login(self):
        """通过 WAF 后从论坛页取 formhash 和 uid"""
        try:
            print("🔐 正在登录获取参数...")
            text = ''
            last_msg = ''
            for page in (f'{BASE_URL}/forum.php',
                         f'{BASE_URL}/home.php?mod=spacecp&ac=credit',
                         f'{BASE_URL}/forum.php?mod=guide&view=my'):
                ok, msg, text = self._pass_waf(page)
                if not ok:
                    # 滑块验证时换页面重试只会加重风控，直接报出真实原因。
                    print(f'⚠️ WAF 未通过: {msg}')
                    return False, msg
                last_msg = msg
                self.formhash = self._extract_formhash(text)
                if self.formhash:
                    break
                uid_m = re.search(r"discuz_uid\s*=\s*'(\d+)'", text)
                print(f'🔍 该页无 formhash，discuz_uid={uid_m.group(1) if uid_m else "未找到"}，换下一页试')
                if uid_m and uid_m.group(1) == '0':
                    return False, 'Cookie已失效（游客态，uid=0），请重新获取登录Cookie'

            if not self.formhash:
                # 只打印前 300 字符定位问题，不要把整页 HTML 打进日志。
                print(f'🔍 三个页面均未匹配到 formhash，末页预览: {text[:300]!r}')
                return False, ('未找到 formhash：页面已过 WAF 但不是登录态论坛页，'
                               '多半是 Cookie 登录态失效（游客页）或模板变更')


            print('✅ 获取formhash成功（值不打印）')
            header_point = self._parse_header_info(text)
            if header_point is not None and self.point_before is None:
                # 积分页被 WAF 拦时，至少能用页眉积分兜底显示。
                self.point_before = header_point
            # 诊断：原始 HTML 里到底有没有下拉明细（浏览器 DOM 里有不等于
            # 原始 HTML 有，下拉可能是 JS/AJAX 生成后才填值）。
            print(f"🔍 页眉余额解析: 积分={self.point_before} 恩山币={self.coin_before} "
                  f"贡献={self.contribution} hcredit={'hcredit_' in text} "
                  f"menu={'extcreditmenu_menu' in text}")
            uid_match = re.search(r"discuz_uid\s*=\s*'(\d+)'", text)
            if uid_match:
                self.uid = uid_match.group(1)
                print(f"✅ 获取uid成功: {self.uid[:3]}***" if privacy_mode else f'✅ 获取uid成功: {self.uid}')
                if self.uid == '0':
                    print('❌ uid=0，当前Cookie是游客状态（登录态已失效）')
                    return False, 'Cookie已失效（游客态，uid=0），请重新获取登录Cookie'
            # 积分缓存判定：key 用 uid（无 uid 时用 Cookie 的哈希，不存原文）
            self.cache_key = self.uid or hashlib.sha256(self.cookie.encode()).hexdigest()[:12]
            self.cache_entry = load_cache().get(self.cache_key)
            return True, '登录成功'

        except Exception as e:
            return False, f'登录过程发生错误: {e}'

    def _fetch_credit_menu(self, is_after=False):
        """请求与浏览器悬停页眉积分相同的 AJAX 下拉接口，读贡献/恩山币。

        实测站点 JS：_showCreditmenu 创建 extcreditmenu_menu 后
        ajaxget(extcreditmenu.href)，ajax.js 拼 &inajax=1&ajaxtarget=extcreditmenu_menu。
        返回 (状态, 说明)：ok=已读全，blocked=403/滑块（勿再打 spacecp），
        miss=未读全（可再试积分页 op=base）。
        """
        headers = {
            **self.headers,
            'Referer': f'{BASE_URL}/forum.php',
            'X-Requested-With': 'XMLHttpRequest',
            'Accept': '*/*',
        }
        try:
            resp = self.session.get(url=CREDIT_MENU_URL, headers=headers,
                                    timeout=20, allow_redirects=True)
        except Exception as e:
            print(f'🔍 积分下拉接口请求异常: {type(e).__name__}')
            return 'miss', f'积分下拉接口请求异常: {type(e).__name__}'
        self._merge_response_cookies(resp)
        credits = parse_credits(resp.text)
        print(f"🔍 积分下拉接口 status={resp.status_code} len={len(resp.text)} "
              f"恩山币={credits['coin']} 贡献={credits['contribution']} "
              f"hcredit={'hcredit_' in resp.text} "
              f"captcha={self._is_captcha_page(resp.text)} "
              f"msg={self._discuz_message(resp.text)!r}")
        if self._is_captcha_page(resp.text) or resp.status_code in (403, 429):
            self._credit_blocked = True
            return 'blocked', f'积分下拉接口被 WAF 拦截（HTTP {resp.status_code}）'
        if resp.status_code != 200:
            return 'miss', f'积分下拉接口状态码 {resp.status_code}'
        # 下拉只含贡献/恩山币，总积分合并页眉已读值（均为网站直读，不换算）。
        known_point = self.point_after if is_after else self.point_before
        merged = normalize_credits(
            credits['point'] if credits['point'] is not None else known_point,
            credits['coin'], credits['contribution'])
        if merged['coin'] is None or merged['contribution'] is None:
            return 'miss', '积分下拉接口未读到恩山币/贡献'
        if is_after:
            self.coin_after = self.point_after = self.contribution_after = None
        else:
            # 只清恩山币/贡献，保留页眉总积分；_apply_credits 按 merged 写入。
            self.coin_before = None
        self._apply_credits(merged, is_after=is_after)
        stage = '当前余额'
        print(f"💰 {stage} - 恩山币: {merged['coin']}, 贡献: {merged['contribution']}分, "
              f"积分: {merged['point'] if merged['point'] is not None else '未知'}"
              f"（积分下拉接口）")
        return 'ok', '积分下拉接口读取成功'

    def _fetch_thread_credits(self, is_after=False):
        """走 forum.php 路径读自己主题作者栏的恩山币/贡献（ESA 风控最松）。

        guide?view=my 中 normalthread_<tid> 是自己的主题列表行（页眉/搜索/
        公告区的 thread 链接没有这个标记）；主题页第一个作者栏即楼主本人，
        含「N 主题 C 贡献 R 回帖」与「恩山币 X 币」。
        返回 (状态, 说明)：ok=已读全，blocked=滑块/403（勿再连打），
        miss=无自己主题或未读全（可回落 spacecp）。
        """
        if self._own_tid is None:
            time.sleep(random.uniform(1.5, 3.0))
            ok, msg, text = self._pass_waf(f'{BASE_URL}/forum.php?mod=guide&view=my')
            print(f"🔍 我的帖子页 ok={ok} len={len(text)} "
                  f"captcha={self._is_captcha_page(text)}")
            if not ok:
                self._credit_blocked = True
                return 'blocked', f'我的帖子页被拦截: {msg}'
            m = re.search(r'normalthread_(\d+)', text)
            if not m:
                print('ℹ️ 我的帖子页无自己主题，改走回帖作者栏兜底')
                return self._fetch_reply_credits(is_after=is_after)
            self._own_tid = m.group(1)
        time.sleep(random.uniform(1.5, 3.0))
        ok, msg, text = self._pass_waf(f'{BASE_URL}/thread-{self._own_tid}-1-1.html')
        credits = parse_credits(text)
        print(f"🔍 自己主题页 ok={ok} len={len(text)} "
              f"captcha={self._is_captcha_page(text)} "
              f"积分={credits['point']} 恩山币={credits['coin']} "
              f"贡献={credits['contribution']}")
        if not ok:
            self._credit_blocked = True
            return 'blocked', f'自己主题页被拦截: {msg}'
        known_point = self.point_after if is_after else self.point_before
        merged = normalize_credits(
            credits['point'] if credits['point'] is not None else known_point,
            credits['coin'], credits['contribution'])
        if merged['coin'] is None or merged['contribution'] is None:
            return 'miss', '自己主题作者栏未读到恩山币/贡献'
        if is_after:
            self.coin_after = self.point_after = self.contribution_after = None
        else:
            self.coin_before = None
        self._apply_credits(merged, is_after=is_after)
        stage = '当前余额'
        print(f"💰 {stage} - 恩山币: {merged['coin']}, 贡献: {merged['contribution']}分, "
              f"积分: {merged['point'] if merged['point'] is not None else '未知'}"
              f"（自己主题作者栏）")
        return 'ok', '自己主题作者栏读取成功'

    def _fetch_reply_credits(self, is_after=False):
        """无自己主题时的兜底：读自己回过帖的主题里自己那层楼的作者栏。

        guide?view=my&type=reply 每条回复带 findpost 链接，请求它不跟随
        重定向，301 的 Location 给出自己回复所在页码；再打开该页伪静态
        地址，按用户名锚定作者栏。最多试前 3 条回复，仍读不到返回 miss
        回落 spacecp；被滑块/403 拦返回 blocked 停手。
        """
        if not self.user_name:
            return 'miss', '无用户名，无法锚定回帖作者栏'
        time.sleep(random.uniform(1.5, 3.0))
        ok, msg, text = self._pass_waf(
            f'{BASE_URL}/forum.php?mod=guide&view=my&type=reply')
        print(f"🔍 我的回复页 ok={ok} len={len(text)} "
              f"captcha={self._is_captcha_page(text)}")
        if not ok:
            self._credit_blocked = True
            return 'blocked', f'我的回复页被拦截: {msg}'
        findposts = re.findall(
            r'goto=findpost&(?:amp;)?ptid=(\d+)&(?:amp;)?pid=(\d+)', text)
        if not findposts:
            return 'miss', '我的回复页无回复记录（findpost 为空）'
        for ptid, pid in findposts[:3]:
            time.sleep(random.uniform(1.5, 3.0))
            try:
                resp = self.session.get(
                    f'{BASE_URL}/forum.php?mod=redirect&goto=findpost'
                    f'&ptid={ptid}&pid={pid}',
                    headers=self._get_clearance_headers(),
                    timeout=25, allow_redirects=False)
            except Exception as e:
                print(f'🔍 findpost 定位异常: {type(e).__name__}')
                continue
            self._merge_response_cookies(resp)
            location = resp.headers.get('Location', '')
            page_m = re.search(r'page=(\d+)', location)
            print(f"🔍 findpost 定位 status={resp.status_code} "
                  f"page={page_m.group(1) if page_m else '未知'}")
            if self._is_captcha_page(resp.text) or resp.status_code in (403, 429):
                self._credit_blocked = True
                return 'blocked', f'findpost 定位被 WAF 拦截（HTTP {resp.status_code}）'
            if not page_m:
                continue
            time.sleep(random.uniform(1.5, 3.0))
            ok, msg, thread_text = self._pass_waf(
                f'{BASE_URL}/thread-{ptid}-{page_m.group(1)}-1.html')
            credits = parse_sidebar_credits(thread_text, self.user_name)
            print(f"🔍 回帖主题页 ok={ok} len={len(thread_text)} "
                  f"captcha={self._is_captcha_page(thread_text)} "
                  f"恩山币={credits['coin'] if credits else None} "
                  f"贡献={credits['contribution'] if credits else None}")
            if not ok:
                self._credit_blocked = True
                return 'blocked', f'回帖主题页被拦截: {msg}'
            if credits is None:
                continue
            known_point = self.point_after if is_after else self.point_before
            merged = normalize_credits(
                credits['point'] if credits['point'] is not None else known_point,
                credits['coin'], credits['contribution'])
            if is_after:
                self.coin_after = self.point_after = self.contribution_after = None
            else:
                self.coin_before = None
            self._apply_credits(merged, is_after=is_after)
            stage = '当前余额'
            print(f"💰 {stage} - 恩山币: {merged['coin']}, "
                  f"贡献: {merged['contribution']}分, "
                  f"积分: {merged['point'] if merged['point'] is not None else '未知'}"
                  f"（回帖作者栏）")
            return 'ok', '回帖作者栏读取成功'
        return 'miss', '前 3 条回帖作者栏均未读到恩山币/贡献'

    def get_user_info(self, is_after=False):
        """获取用户信息和积分。页眉已解析到恩山币+贡献+积分（三者可由公式补齐）时
        跳过积分页，避免请求 ESA 风控更严的 spacecp 路径
        （ENSHAN_FORCE_CREDIT_PAGE=true 可强制）。"""
        header_credits = normalize_credits(self.point_before, self.coin_before,
                                           self.contribution)
        if (os.getenv('ENSHAN_FORCE_CREDIT_PAGE', '').lower() != 'true'
                and header_credits['coin'] is not None
                and header_credits['point'] is not None
                and header_credits['contribution'] is not None):
            self._apply_credits(header_credits, is_after=False)
            if is_after:
                self.coin_after = self.coin_before
                self.point_after = self.point_before
                self.contribution_after = self.contribution
            else:
                print(f"💰 页眉余额 - 恩山币: {self.coin_before}, 贡献: {self.contribution}分, "
                      f"积分: {self.point_before}（跳过积分页）")
            return True, '页眉已含余额，跳过积分页'
        if self._credit_blocked:
            print('⏭️ 积分页已被 WAF 拦截，本轮不再重复请求（避免加重风控）')
            return False, '积分页被 WAF 拦截，已跳过重复请求'
        try:
            print("👤 正在获取当前用户信息...")

            # 先走 forum.php 路径读自己主题作者栏（青龙实测 home.php 被滑块
            # 拦截、forum.php 放行）；被拦就停，读不到再回落 spacecp。
            if os.getenv('ENSHAN_FORCE_CREDIT_PAGE', '').lower() != 'true':
                thread_status, thread_msg = self._fetch_thread_credits(is_after=is_after)
                if thread_status == 'ok':
                    return True, thread_msg
                if thread_status == 'blocked':
                    return False, f'{thread_msg}，维持未知（不影响每日登录访问）'
                print(f'ℹ️ {thread_msg}，改读积分下拉接口')

            # 请求间隔拉开，降低 ESA 频率风控触发概率。
            time.sleep(random.uniform(1.5, 3.0))

            # 再走浏览器悬停同款 AJAX 下拉接口；被拦就停，读不到再试积分页。
            menu_status, menu_msg = self._fetch_credit_menu(is_after=is_after)
            if menu_status == 'ok':
                return True, menu_msg
            if menu_status == 'blocked':
                return False, f'{menu_msg}，维持未知（不影响每日登录访问）'
            print(f'ℹ️ {menu_msg}，改读积分页 op=base')

            response = None
            last_status = None
            for url in CREDIT_URLS:
                for attempt in range(1, 4):
                    headers = {
                        **self.headers,
                        'Referer': f'{BASE_URL}/forum.php',
                    }
                    resp = self.session.get(url=url, headers=headers, timeout=20, allow_redirects=True)
                    self._merge_response_cookies(resp)
                    last_status = resp.status_code
                    title_m = re.search(r'<title[^>]*>(.*?)</title>', resp.text, re.S | re.I)
                    print(f"🔍 积分页 status={resp.status_code} len={len(resp.text)} "
                          f"final_url={resp.url} "
                          f"title={(title_m.group(1).strip()[:40] if title_m else '')!r} "
                          f"has_coin={'恩山币' in resp.text} "
                          f"hcredit={'hcredit_' in resp.text} "
                          f"captcha={self._is_captcha_page(resp.text)} "
                          f"msg={self._discuz_message(resp.text)!r}")
                    if self._is_captcha_page(resp.text):
                        self._credit_blocked = True
                        return False, '积分页被阿里云 ESA 滑块验证拦截（不影响每日登录访问）'
                    # 200 不等于拿到积分明细：必须含恩山币或页眉积分才接受，
                    # 否则继续试下一个 URL，而不是拿 0/0 当结果。
                    if resp.status_code == 200 and ('恩山币' in resp.text or 'extcreditmenu' in resp.text):
                        response = resp
                        break

                    if resp.status_code in (403, 429):
                        self._credit_blocked = True
                        return False, f'积分页被 WAF 拦截（HTTP {resp.status_code}，维持未知，不影响每日登录访问）'
                    if resp.status_code == 521 or 500 <= resp.status_code < 600:
                        if attempt < 2:
                            time.sleep(3)
                            continue
                        break

                    break
                if response is not None:
                    break

            if response is None:
                error_msg = f"获取用户信息失败，状态码: {last_status}"
                print(f"🔍 用户信息响应状态码: {last_status}")
                print(f"❌ {error_msg}")
                return False, error_msg

            print(f"🔍 用户信息响应状态码: {response.status_code}")

            if response.status_code == 200:
                # 积分页形态：<em> 恩山币: </em>135 币 / <em> 贡献: </em>0 分 /
                # <em>积分: </em>135，与页眉下拉统一走 parse_credits 直读。
                credits = parse_credits(response.text)
                # 只取用户名/用户组，不让页眉解析覆盖 before/after 归属。
                self._parse_header_info(response.text, update_credits=False)
                if credits['coin'] is None and credits['point'] is None:
                    print('⚠️ 积分页已打开但恩山币/积分均未解析到，模板可能已变更')
                    return False, '积分解析失败（模板变更），请提供积分页诊断日志'
                # 积分页直读值优先于页眉旧值：先清对应阶段字段再写入。
                if is_after:
                    self.coin_after = self.point_after = self.contribution_after = None
                else:
                    self.coin_before = self.point_before = None
                self._apply_credits(credits, is_after=is_after)
                coin = '未知' if credits['coin'] is None else credits['coin']
                point = '未知' if credits['point'] is None else credits['point']
                contribution = ('未知' if credits['contribution'] is None
                                else credits['contribution'])
                stage = '当前余额'
                print(f"💰 {stage} - 恩山币: {coin}, 贡献: {contribution}分, 积分: {point}"
)

                if not is_after:
                    self.user_name = extract_first(
                        response.text,
                        patterns=[
                            r'title="访问我的空间">([^<]+)</a>',
                            r'class="vwmy[^"]*"[^>]*>(?:<a[^>]*>)?([^<]+)',
                        ],
                        default=self.user_name or "未知用户",
                        flags=re.S,
                    )

                    self.user_group = extract_first(
                        response.text,
                        patterns=[
                            r'用户组\s*[:：]\s*([^<\s]+)</a>',
                            r'用户组\s*[:：]\s*([^<\n]+)</',
                        ],
                        default=self.user_group or "未知等级",
                        flags=re.S,
                    )

                    # 贡献已由 parse_credits 写入 self.contribution，不再单独解析，
                    # 更不能解析不到就默认 0（会把真实贡献误报为 0）。
                    print(f"👤 用户: {mask_username(self.user_name)}")
                    print(f"🏅 等级: {self.user_group}")
                    print(f"🎯 贡献: {self.contribution if self.contribution is not None else '未知'}")

                return True, "用户信息获取成功"
            else:
                error_msg = f"获取用户信息失败，状态码: {response.status_code}"
                print(f"❌ {error_msg}")
                return False, error_msg

        except Exception as e:
            error_msg = f"获取用户信息异常: {str(e)}"
            print(f"❌ {error_msg}")
            return False, error_msg

    def perform_checkin(self):
        """执行签到：先探测签到插件页，插件已关闭时回落到每日登录访问。"""
        try:
            print("📝 正在执行签到...")

            if not self.formhash:
                login_ok, login_msg = self.daily_login()
                if not login_ok:
                    return False, f"请先执行登录获取formhash: {login_msg}"

            if not PROBE_SIGN:
                # 每日登录访问已在 daily_login 访问 forum.php 时完成；
                # 不再请求敏感路径，避免 ESA 风控升级。
                return True, '已完成每日登录访问（签到插件已关闭，奖励以积分变化为准）'

            closed = []
            for page_url in SIGN_PAGE_URLS:
                time.sleep(random.uniform(1.5, 3.0))
                ok, msg, text = self._pass_waf(page_url)
                if not ok:
                    # 探测被 WAF 拦不等于签到失败：登录访问已完成，停止继续探测。
                    print(f'⚠️ 签到页探测被拦截（{msg}），停止探测，按每日登录访问计')
                    return True, '已完成每日登录访问（签到页被 WAF 拦截，未继续探测）'
                message = self._discuz_message(text)
                print(f"🔍 签到页 {page_url.rsplit('/', 1)[-1]} "
                      f"len={len(text)} message={message!r}")
                if '插件不存在或已关闭' in message or '插件不存在或已关闭' in text:
                    closed.append(page_url)
                    continue
                if '今日已签到' in text or '已经签到' in text or '已签到' in message:
                    return True, '今日已签到'
                fresh = self._extract_formhash(text)
                if fresh:
                    self.formhash = fresh
                # 页面里找签到动作链接（erling_qd / k_misign 的 action=sign 等）
                action_m = re.search(
                    r'href="([^"]*(?:action=sign|mod=sign|sign[^"]*formhash)[^"]*)"',
                    text)
                if action_m:
                    action_url = action_m.group(1).replace('&amp;', '&')
                    if action_url.startswith('http'):
                        full = action_url
                    else:
                        full = f"{BASE_URL}/{action_url.lstrip('/')}"
                    if 'formhash=' not in full:
                        sep = '&' if '?' in full else '?'
                        full = f"{full}{sep}formhash={self.formhash}"
                    ok2, msg2, text2 = self._pass_waf(full)
                    if not ok2:
                        return False, msg2
                    message2 = self._discuz_message(text2)
                    print(f"🔍 签到动作响应 message={message2!r}")
                    if any(k in text2 for k in ('签到成功', '今日已签到', '已经签到')):
                        return True, message2 or '签到成功'
                    if message2:
                        return False, f'签到失败: {message2}'
                    return True, '签到请求已提交'
                print('🔍 该签到页未找到签到动作链接，继续探测下一个')

            # 所有签到插件均已关闭：恩山现行机制是每日登录访问奖励，
            # 前面的 forum.php + 积分页访问即完成当日登录。
            print(f'ℹ️ 签到插件均不可用（{len(closed)} 个已关闭），按每日登录访问计')
            return True, '签到插件已关闭，已完成每日登录访问（奖励以积分变化为准）'

        except Exception as e:
            return False, f"签到异常: {str(e)}"

    def main(self):
        """主执行函数"""
        print(f"\n==== 恩山论坛账号{self.index} 开始签到 ====")

        if not self.cookie.strip():
            error_msg = "Cookie为空，请在青龙面板中添加环境变量 ENSHAN_COOKIE"
            print(f"❌ {error_msg}")
            return {
                "success": False,
                "msg": error_msg,
                "coin": "未知",
                "point": "未知",
                "contribution": "未知",
                "earned": "",
            }

        login_success, login_msg = self.daily_login()
        if login_success:
            save_cookie(self.index, self.env_cookie, self.cookie)
        if not login_success:
            err = f"登录失败: {login_msg}"
            return {
                "success": False,
                "msg": err,
                "coin": "未知",
                "point": "未知",
                "contribution": "未知",
                "earned": "",
            }

        # 顺序：每日登录访问本身就是签到（daily_login 访问 forum.php 时已
        # 完成，访问自己主题页同样算登录访问），不存在「签到前余额」。
        # 因此先签到、再读当前余额，最后与昨日缓存对比判定奖励是否到账。
        signin_success, signin_msg = self.perform_checkin()

        after_success, after_msg = self.get_user_info(is_after=True)
        if not after_success:
            print(f"⚠️ 获取当前余额失败: {after_msg}")

        current_point = (self.point_after if self.point_after is not None
                         else self.point_before)
        current_coin = (self.coin_after if self.coin_after is not None
                        else self.coin_before)
        self.cache_verdict = judge_by_cache(
            self.cache_entry, _today_str(),
            _to_int(current_point), _to_int(current_coin),
            _to_int(self.contribution))
        print(f'🗂️ 积分缓存判定: {self.cache_verdict[1]}')
        if signin_success:
            verdict, verdict_msg = self.cache_verdict
            if verdict in ('confirmed', 'already'):
                signin_msg = verdict_msg
            elif verdict == 'presumed':
                signin_msg = f'{signin_msg}；{verdict_msg}'
        print(f"📝 签到结果: {signin_msg}")

        earned_text = ""
        # 增量与昨日缓存对比（今日已记录时不重复计算获得）。
        cache_is_old = bool(self.cache_entry) and \
            self.cache_entry.get('date', '') < _today_str()
        before_credits = normalize_credits(
            (self.cache_entry or {}).get('point'),
            (self.cache_entry or {}).get('coin'),
            (self.cache_entry or {}).get('contribution')) \
            if cache_is_old else normalize_credits()
        after_credits = normalize_credits(
            current_point, current_coin,
            self.contribution_after if self.contribution_after is not None
            else self.contribution)
        if after_success and before_credits['coin'] is not None \
                and after_credits['coin'] is not None:
            coin_gain = after_credits['coin'] - before_credits['coin']
            point_gain = None
            if before_credits['point'] is not None and after_credits['point'] is not None:
                point_gain = after_credits['point'] - before_credits['point']
            contribution_gain = None
            if before_credits['contribution'] is not None \
                    and after_credits['contribution'] is not None:
                contribution_gain = (after_credits['contribution']
                                     - before_credits['contribution'])
            print(f"📊 积分变化: 恩山币 {before_credits['coin']}→{after_credits['coin']} "
                  f"({coin_gain:+d}), 贡献 {before_credits['contribution']}→"
                  f"{after_credits['contribution']} ({contribution_gain:+d}), "
                  f"积分 {before_credits['point']}→{after_credits['point']} "
                  f"({point_gain:+d})"
                  if point_gain is not None and contribution_gain is not None else
                  f"📊 积分变化: 恩山币 {before_credits['coin']}→{after_credits['coin']} "
                  f"({coin_gain:+d})")
            # 只按恩山币增量确认奖励：贡献 +1 会让总积分 +300，
            # 不能把贡献变动误报为签到获得积分。
            if coin_gain > 0:
                signin_success = True
                signin_msg = f"签到成功，获得 {coin_gain} 恩山币"
                if point_gain:
                    signin_msg += f"，{point_gain} 积分"
                earned_text = f"本次+{coin_gain}币"
                if contribution_gain:
                    earned_text += f", 贡献{contribution_gain:+d}"
                print(f"✅ 通过恩山币变化确认签到成功: +{coin_gain} 恩山币")
            elif coin_gain == 0:
                print("📅 恩山币与昨日相同（今日奖励可能已在首次访问时领取或尚未入账）")
            else:
                print("⚠️ 恩山币减少（可能为消费），保留原始签到结果")

        # 最终余额：after 优先、before 兜底；均为网站直读值，不按公式补齐，
        # 只读到一项时其余维持未知，不用缓存或假设推测。
        old_credits = normalize_credits(
            (self.cache_entry or {}).get('point'),
            (self.cache_entry or {}).get('coin'),
            (self.cache_entry or {}).get('contribution'))
        final_credits = normalize_credits(
            self.point_after if self.point_after is not None else self.point_before,
            self.coin_after if self.coin_after is not None else self.coin_before,
            self.contribution_after if self.contribution_after is not None
            else self.contribution)
        if final_credits['coin'] is None or final_credits['contribution'] is None:
            print('⚠️ 恩山币/贡献未从页面读到，维持未知（不推测）')
        final_coin = '未知' if final_credits['coin'] is None else str(final_credits['coin'])
        final_point = '未知' if final_credits['point'] is None else str(final_credits['point'])
        final_contribution = ('未知' if final_credits['contribution'] is None
                              else str(final_credits['contribution']))

        # 更新积分缓存（供明日滑块时对比判定）；三项都存，数值未知时保留旧值。
        # 缓存只存网站直读值；今日未读到的项保留旧值并以 coin_date/contribution_date 标明日期，不换算生成。
        if self.cache_key:
            cache = load_cache()
            old_entry = cache.get(self.cache_key, {})
            today = _today_str()
            cache[self.cache_key] = {
                'date': today,
                'point': (final_credits['point'] if final_credits['point'] is not None
                          else old_credits['point']),
                'coin': (final_credits['coin'] if final_credits['coin'] is not None
                         else old_credits['coin']),
                'contribution': (final_credits['contribution']
                                 if final_credits['contribution'] is not None
                                 else old_credits['contribution']),
                'coin_date': (today if final_credits['coin'] is not None
                              else old_entry.get('coin_date')),
                'contribution_date': (today if final_credits['contribution'] is not None
                                      else old_entry.get('contribution_date')),
                'last_success_date': today if signin_success else old_entry.get('last_success_date'),
                'updated_at': datetime.now(_TZ).strftime('%Y-%m-%d %H:%M:%S'),
            }
            if save_cache(cache):
                entry = cache[self.cache_key]
                print(f"🗂️ 积分缓存已更新: 积分={entry['point']} "
                      f"恩山币={entry['coin']} 贡献={entry['contribution']}")

        print(f"{'✅ 任务完成' if signin_success else '❌ 任务失败'}")
        return {
            "success": signin_success,
            "msg": signin_msg,
            "coin": final_coin,
            "point": final_point,
            "contribution": final_contribution,
            "earned": earned_text,
        }


def main():
    """主程序入口"""
    print(f"==== 恩山论坛签到开始 - {datetime.now().strftime('%Y-%m-%d %H:%M:%S')} ====")
    print(f"🔒 隐私保护模式: {'已启用' if privacy_mode else '已禁用'}")

    if not enshan_cookie:
        error_msg = "未找到 ENSHAN_COOKIE 环境变量，请在青龙面板中添加。"
        print(f"❌ {error_msg}")
        push_notification(
            "恩山论坛每日签到: 成功0/共0",
            f"账号 [1]\n结果: 签到失败\n提示: {error_msg}\n余额: 恩山币 未知 | 贡献 未知 | 积分 未知\n----------------",
        )
        return False

    accounts = parse_accounts(enshan_cookie)
    if not accounts:
        error_msg = "Cookie 格式无效，未解析到有效账号！"
        print(f"❌ {error_msg}")
        push_notification(
            "恩山论坛每日签到: 成功0/共0",
            f"账号 [1]\n结果: 签到失败\n提示: {error_msg}\n余额: 恩山币 未知 | 贡献 未知 | 积分 未知\n----------------",
        )
        return False

    print(f"📝 共发现 {len(accounts)} 个账号")
    delay_max = float(os.getenv('ENSHAN_RANDOM_DELAY', '0') or 0)
    if delay_max > 0:
        delay = random.uniform(0, delay_max)
        print(f"⏳ 随机延迟 {delay:.0f} 秒后开始")
        time.sleep(delay)
    results = []

    for index, (cookie, ua) in enumerate(accounts):
        if index > 0:
            time.sleep(random.uniform(3, 6))  # 多账号间隔，避免同 IP 频率风控
        if '_auth=' not in cookie or '_saltkey=' not in cookie:
            print(f"⚠️ 账号{index + 1} Cookie 缺少 auth/saltkey，可能不是完整登录 Cookie")
        ua_tag = re.search(r'Chrome/([\d.]+)', ua or '')
        print(f"🧭 账号{index + 1} UA: {'Chrome/' + ua_tag.group(1) if ua_tag else ('自定义' if ua else '默认')}")
        try:
            saved = load_saved_cookie(index + 1, cookie)
            signer = EnShanSigner(saved or cookie, index + 1, user_agent=ua,
                                  env_cookie=cookie)
            if saved:
                print(f"💾 账号{index + 1} 使用上次保存的续期 Cookie")
            res = signer.main()
            if saved and not res.get("success") and "Cookie已失效" in res.get("msg", ""):
                print(f"↩️ 账号{index + 1} 存档 Cookie 已失效，回落环境变量 Cookie 重试")
                signer = EnShanSigner(cookie, index + 1, user_agent=ua,
                                      env_cookie=cookie)
                res = signer.main()
            if not res.get("success") and "Cookie已失效" in res.get("msg", ""):
                accounts_env = [a.strip() for a in
                                os.environ.get('ENSHAN_ACCOUNT', '').split('&&&') if a.strip()]
                if index < len(accounts_env) and '###' in accounts_env[index]:
                    username, password = accounts_env[index].split('###', 1)
                    print(f"🔑 账号{index + 1} Cookie 已失效，尝试账号密码自动登录")
                    signer = EnShanSigner(cookie, index + 1, user_agent=ua,
                                          env_cookie=cookie)
                    if signer.login_with_password(username.strip(), password.strip()):
                        res = signer.main()
            results.append(res)

        except Exception as e:
            error_msg = f"执行异常: {str(e)}"
            print(f"❌ 账号{index + 1}: {error_msg}")
            results.append({
                "success": False,
                "msg": error_msg,
                "coin": "未知",
                "point": "未知",
                "contribution": "未知",
                "earned": "",
            })

    title, content = format_notification(results)
    push_notification(title, content)
    return all(r.get("success") for r in results)


def handler(event, context):
    """云函数入口"""
    main()


if __name__ == "__main__":
    # 失败时非零退出，青龙任务列表能直接看到失败状态。
    sys.exit(0 if main() else 1)
