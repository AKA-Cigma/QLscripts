#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
功能：吾爱破解自动签到（Python 版，curl_cffi TLS 模拟 Chrome 过网宿 WAF）
网页端 F12 抓 cookie 填到环境变量 'WUAI_COOKIE'，多账号 &、@@ 或换行分隔
依赖：curl_cffi（缺失时回退 requests，WAF 可能不过）
cron: 1 9 * * *
new Env('吾爱破解');
"""
import base64
import json
import os
import random
import re
import sys
import time
from datetime import datetime

BASE = 'https://www.52pojie.cn'
URL_HOME = BASE + '/'
URL_APPLY = BASE + '/home.php?mod=task&do=apply&id=2&referer=%2F'
URL_DRAW = BASE + '/home.php?mod=task&do=draw&id=2'
URL_CREDIT = BASE + '/home.php?mod=spacecp&ac=credit&showcredit=1'
UA = ('Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 '
      '(KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36')


def log(msg):
    print(f'[INFO] {msg}', flush=True)


def warn(msg):
    print(f'[WARN] {msg}', flush=True)


def make_session():
    try:
        from curl_cffi import requests as cffi_requests
        for target in ('chrome131', 'chrome124', 'chrome120', 'chrome'):
            try:
                s = cffi_requests.Session(impersonate=target)
                log(f'client=curl_cffi impersonate={target}')
                return s
            except Exception as e:
                warn(f'impersonate {target} unavailable: {e}')
    except ImportError:
        warn('curl_cffi missing, fallback to requests (WAF may fail)')
    import requests
    return requests.Session()


def decode_body(resp):
    raw = resp.content or b''
    if b'Please enable JavaScript' in raw or b'wzwsquestion' in raw:
        return raw.decode('utf-8', 'replace')
    return raw.decode('gbk', 'replace')


def is_waf_page(html):
    if not html:
        return False
    return (('wzwsquestion' in html or re.search(r'LZ\s*=', html)) and 'waf_zw_verify' in html) \
        or 'Please enable JavaScript and refresh the page' in html


def is_text_captcha(html):
    return bool(html) and 'waf_text_captcha' in html


# ---- 明文版 WAF 求解 ----
def extract_plain_params(html):
    mq = re.search(r"wzwsquestion\s*=\s*['\"]([0-9]+)['\"]", html) or re.search(r"LZ\s*=\s*['\"]([0-9]+)['\"]", html)
    mf = re.search(r"wzwsfactor\s*=\s*['\"]([0-9]+)['\"]", html) or re.search(r"LJ\s*=\s*['\"]([0-9]+)['\"]", html)
    mb = re.search(r"base64_chars\s*=\s*['\"]([^'\"]+)['\"]", html) or re.search(r"LE\s*=\s*['\"]([0-9a-zA-Z/+]+={0,2})['\"]", html)
    ma = re.search(r"dynamicapi\s*=\s*['\"]([^'\"]+)['\"]", html)
    if not (mq and mf and mb):
        return None
    return {'question': mq.group(1), 'factor': int(mf.group(1)),
            'chars': mb.group(1), 'api': ma.group(1) if ma else '/waf_zw_verify'}


def calc_plain_answer(question, factor):
    d, s = 0, 1
    for p, ch in enumerate(question):
        d = 2 * (d + ord(ch))
        s = 2 * (s + p + 1)
    return f'WZWS_CONFIRM_PREFIX_LABEL{d * factor + s}'


def encode_custom_base64(text, chars):
    raw = text.encode('utf-8')
    out = []
    i = 0
    while i < len(raw):
        b1 = raw[i]; i += 1
        if i == len(raw):
            out += [chars[b1 >> 2], chars[(b1 & 3) << 4], '==']
            break
        b2 = raw[i]; i += 1
        if i == len(raw):
            out += [chars[b1 >> 2], chars[((b1 & 3) << 4) | ((b2 & 0xf0) >> 4)],
                    chars[(b2 & 0x0f) << 2], '=']
            break
        b3 = raw[i]; i += 1
        out += [chars[b1 >> 2], chars[((b1 & 3) << 4) | ((b2 & 0xf0) >> 4)],
                chars[((b2 & 0x0f) << 2) | ((b3 & 0xc0) >> 6)], chars[b3 & 0x3f]]
    return ''.join(out)


def _s32(x):
    x&=0xffffffff
    return x-0x100000000 if x>=0x80000000 else x
def _u32(x): return x&0xffffffff
def _mul64(m,n):
    m=[_u32(m[0])>>16,m[0]&0xffff,_u32(m[1])>>16,m[1]&0xffff]
    n=[_u32(n[0])>>16,n[0]&0xffff,_u32(n[1])>>16,n[1]&0xffff]
    r=[0,0,0,0]
    r[3]+=m[3]*n[3]; r[2]+=r[3]>>16; r[3]&=0xffff
    r[2]+=m[2]*n[3]; r[1]+=r[2]>>16; r[2]&=0xffff
    r[2]+=m[3]*n[2]; r[1]+=r[2]>>16; r[2]&=0xffff
    r[1]+=m[1]*n[3]; r[0]+=r[1]>>16; r[1]&=0xffff
    r[1]+=m[2]*n[2]; r[0]+=r[1]>>16; r[1]&=0xffff
    r[1]+=m[3]*n[1]; r[0]+=r[1]>>16; r[1]&=0xffff
    r[0]+=m[0]*n[3]+m[1]*n[2]+m[2]*n[1]+m[3]*n[0]; r[0]&=0xffff
    return [_s32((r[0]<<16)|(r[1]&0xffff)), _s32((r[2]<<16)|(r[3]&0xffff))]
def _rotl64(h,n):
    n%=64
    if n==32: return [h[1],h[0]]
    if n<32:
        return [_s32((h[0]<<n)|(_u32(h[1])>>(32-n))), _s32((h[1]<<n)|(_u32(h[0])>>(32-n)))]
    n-=32
    return [_s32((h[1]<<n)|(_u32(h[0])>>(32-n))), _s32((h[0]<<n)|(_u32(h[1])>>(32-n)))]
def _xor64(h,k): return [_s32(h[0]^k[0]),_s32(h[1]^k[1])]
def _add64(h,k):
    l=h[1]+k[1]
    return [_s32(h[0]+k[0]+(1 if l>0xffffffff else 0)), _s32(l)]
def x64hash128(key,seed=0):
    c1=[_s32(0x87c37b91),0x114253d5]; c2=[0x4cf5ad43,0x2745937f]
    def fmix(h):
        h=[_s32(h[0]^(_u32(h[1])>>16)),h[1]]
        h=[h[0],_s32(h[1]^(_u32(h[0])>>16))]
        h=_mul64(h,[_s32(0x85ebca6b),_s32(0xc2b2ae35)])
        h=[_s32(h[0]^(_u32(h[1])>>16)),h[1]]
        h=[h[0],_s32(h[1]^(_u32(h[0])>>16))]
        h=_mul64(h,[0x27d4eb2f,0x165667b1])
        h=[_s32(h[0]^(_u32(h[1])>>16)),h[1]]
        h=[h[0],_s32(h[1]^(_u32(h[0])>>16))]
        return h
    h1=[0,seed]; h2=[0,seed]; length=len(key); i=0
    while i+16<=length:
        k1=[_s32(ord(key[i+4])|(ord(key[i+5])<<8)|(ord(key[i+6])<<16)|(ord(key[i+7])<<24)),
            _s32(ord(key[i])|(ord(key[i+1])<<8)|(ord(key[i+2])<<16)|(ord(key[i+3])<<24))]
        k2=[_s32(ord(key[i+12])|(ord(key[i+13])<<8)|(ord(key[i+14])<<16)|(ord(key[i+15])<<24)),
            _s32(ord(key[i+8])|(ord(key[i+9])<<8)|(ord(key[i+10])<<16)|(ord(key[i+11])<<24))]
        k1=_mul64(_rotl64(_mul64(k1,c1),31),c2); h1=_xor64(h1,k1); h1=_rotl64(h1,27); h1=_add64(h1,h2); h1=_add64(_mul64(h1,[0,5]),[0,0x52dce729])
        k2=_mul64(_rotl64(_mul64(k2,c2),33),c1); h2=_xor64(h2,k2); h2=_rotl64(h2,31); h2=_add64(h2,h1); h2=_add64(_mul64(h2,[0,5]),[0,0x38495ab5])
        i+=16
    tail=key[i:]; k1=[0,0]; k2=[0,0]; tl=len(tail)
    if tl>=15: k2=_xor64(k2,[ord(tail[14])<<16,0])
    if tl>=14: k2=_xor64(k2,[ord(tail[13])<<8,0])
    if tl>=13: k2=_xor64(k2,[ord(tail[12]),0])
    if tl>=12: k2=_xor64(k2,[0,_s32(ord(tail[11])<<24)])
    if tl>=11: k2=_xor64(k2,[0,ord(tail[10])<<16])
    if tl>=10: k2=_xor64(k2,[0,ord(tail[9])<<8])
    if tl>=9:
        k2=_xor64(k2,[0,ord(tail[8])]); k2=_mul64(_rotl64(_mul64(k2,c2),33),c1); h2=_xor64(h2,k2)
    if tl>=8: k1=_xor64(k1,[_s32(ord(tail[7])<<24),0])
    if tl>=7: k1=_xor64(k1,[ord(tail[6])<<16,0])
    if tl>=6: k1=_xor64(k1,[ord(tail[5])<<8,0])
    if tl>=5: k1=_xor64(k1,[ord(tail[4]),0])
    if tl>=4: k1=_xor64(k1,[0,_s32(ord(tail[3])<<24)])
    if tl>=3: k1=_xor64(k1,[0,ord(tail[2])<<16])
    if tl>=2: k1=_xor64(k1,[0,ord(tail[1])<<8])
    if tl>=1:
        k1=_xor64(k1,[0,ord(tail[0])]); k1=_mul64(_rotl64(_mul64(k1,c1),31),c2); h1=_xor64(h1,k1)
    h1=_xor64(h1,[0,length]); h2=_xor64(h2,[0,length])
    h1=_add64(h1,h2); h2=_add64(h2,h1); h1=fmix(h1); h2=fmix(h2); h1=_add64(h1,h2); h2=_add64(h2,h1)
    return ''.join(f'{_u32(n):08x}' for n in (h1[0],h1[1],h2[0],h2[1]))


def create_fingerprint(d):
    def js(v):
        return json.dumps(v, separators=(',', ':'), ensure_ascii=False)
    parts = [d['plugins']['fp'], d['fonts']['fp'], d['screenObject']['colorDepth'],
             js(d['intlObject']), js(d['deviceInfos']), d['touchSupport'],
             d['navigatorObject']['platform'], d['navigatorObject']['vendor'],
             js(d['storageObject']), d['functions']['eval_tostring_length'], d['audio'],
             d['webGL']['fp'], d['canvas']['fp']]
    # JS Array.toString: 逗号连接，嵌套数组展开
    flat = []
    for p in parts:
        if isinstance(p, list):
            flat.extend(str(x).lower() if isinstance(x, bool) else str(x) for x in p)
        elif isinstance(p, bool):
            flat.append(str(p).lower())
        else:
            flat.append(str(p))
    return x64hash128(','.join(flat), 31)


def build_waf_payload(timestamp, answer):
    y = (timestamp % 10) or 10
    plugins = [{'name': n, 'description': 'Portable Document Format',
                'filename': 'internal-pdf-viewer',
                'mimetypes': [{'type': 'application/pdf', 'suffixes': 'pdf'},
                              {'type': 'text/pdf', 'suffixes': 'pdf'}]}
               for n in ('PDF Viewer', 'Chrome PDF Viewer', 'Chromium PDF Viewer',
                         'Microsoft Edge PDF Viewer', 'WebKit built-in PDF')]
    fp = {
        'errors': {},
        'plugins': {'details': plugins, 'names': [p['name'] for p in plugins],
                    'fp': '9772d5556d57fcc8177f76029bfd92ef'},
        'fonts': {'names': ['Arial', 'Arial Black', 'Calibri', 'Comic Sans MS', 'Courier New',
                            'Georgia', 'Helvetica', 'Impact', 'Segoe UI', 'Tahoma',
                            'Times New Roman', 'Verdana'],
                  'fp': '1b16b21419cf4eed8bdae341d01ae629'},
        'screenObject': {'screenResolution': [1920, 1080], 'availableScreenResolution': [1920, 1040],
                         'colorDepth': 24, 'availTop': 0, 'availLeft': 0, 'isExtended': False,
                         'pixelDepth': 24, 'orientation': {'angle': 0, 'type': 'landscape-primary'}},
        'intlObject': {'locale': 'zh-CN', 'calendar': 'gregory', 'numberingSystem': 'latn',
                       'timeZone': 'Asia/Shanghai', 'year': 'numeric', 'month': 'numeric',
                       'day': 'numeric', 'timezoneOffset': -480},
        'touchSupport': [0, False, False],
        'audio': '124.04347527516074',
        'webdriver': False,
        'webGL': {'webgl_version': 'WebGL 1.0 (OpenGL ES 2.0 Chromium)',
                  'webgl_vendor_and_renderer': 'Google Inc. (NVIDIA)~ANGLE (NVIDIA, NVIDIA GeForce RTX 4060 Laptop GPU Direct3D11 vs_5_0 ps_5_0, D3D11)',
                  'webgl_unmasked_renderer': 'ANGLE (NVIDIA, NVIDIA GeForce RTX 4060 Laptop GPU Direct3D11 vs_5_0 ps_5_0, D3D11)',
                  'webgl_unmasked_vendor': 'Google Inc. (NVIDIA)',
                  'webgl_aliased_point_size_range': [1, 1024],
                  'webgl_fragment_shader_medium_int_precision_rangeMax': 30,
                  'webgl_fragment_shader_medium_int_precision_rangeMin': 31,
                  'fp': 'ba6faa254e58a06a3de7ed87b7f1f4e5'},
        'canvas': {'canvas_winding': True, 'fp': '5f1789b44d2008b266b283ffa91bb040'},
        'deviceInfos': {'deviceMemory': 8, 'hardwareConcurrency': 16},
        'storageObject': {'localStorage': True, 'openDatabase': False, 'indexedDb': True,
                          'sessionStorage': True, 'addBehavior': False},
        'navigatorObject': {'userAgent': UA, 'platform': 'Win32', 'vendor': 'Google Inc.',
                            'language': 'zh-CN', 'languages': ['zh-CN', 'zh', 'en'],
                            'productSub': '20030107'},
        'functions': {'eval_tostring_length': 33},
        'dateTime': {'timestamp': timestamp},
        'fp': '',
        'protocol': 'https',
    }
    fp['fp'] = create_fingerprint(fp)
    for sec in fp.values():
        if isinstance(sec, dict) and sec:
            x = 0
            for v in sec.values():
                if isinstance(v, bool):
                    x += y
                elif isinstance(v, (int, float)):
                    x += int(v)
                elif isinstance(v, str):
                    x += len(v)
                else:
                    x += y
            if x:
                sec['verify'] = x * y
    return {'fp_infos': fp, 'answer': answer, 'hostname': 'www.52pojie.cn', 'scheme': 'https'}


# ---- 混淆版 WAF 求解（协议见 waf_probe.py / 反混淆结论） ----
def parse_obfuscated(html):
    m_ret = re.search(r"['\"](/WZWSRE[A-Za-z0-9+/=]+)['\"]", html)
    m_fc = re.search(r"(?:var\s+)?\w+\s*=\s*['\"]([^'\"]{4,32})['\"]\s*[,;]\s*(?:var\s+)?\w+\s*=\s*['\"](\d{2,6})['\"]", html)
    m_tail = re.search(r"(?:var\s+)?\w+\s*=\s*['\"](GET|POST|get|post)['\"]\s*[,;]\s*(?:var\s+)?\w+\s*=\s*['\"]([^'\"]*)['\"]\s*[,;]\s*(?:var\s+)?\w+\s*=\s*['\"]([^'\"]*)['\"]\s*[,;]\s*(?:var\s+)?\w+\s*=\s*['\"]([0-9a-fA-F]{32,})['\"]", html)
    if not m_ret or not m_fc:
        return None
    if m_tail:
        return {'ret': m_ret.group(1), 'f': m_fc.group(1), 'c': int(m_fc.group(2)),
                'method': m_tail.group(1).lower(), 'q': m_tail.group(2), 'verify': m_tail.group(4)}
    m_method = re.search(r"(?:var\s+)?\w+\s*=\s*['\"](GET|POST|get|post)['\"]", html)
    m_verify = re.search(r"(?:var\s+)?\w+\s*=\s*['\"]([0-9a-fA-F]{64,})['\"]", html)
    if not m_method or not m_verify:
        return None
    return {'ret': m_ret.group(1), 'f': m_fc.group(1), 'c': int(m_fc.group(2)),
            'method': m_method.group(1).lower(), 'q': '', 'verify': m_verify.group(1)}


class Client:
    def __init__(self, raw_cookie):
        self.session = make_session()
        self.session.headers.update({
            'User-Agent': UA,
            'Accept-Language': 'zh-CN,zh;q=0.9,en;q=0.8',
            'Accept': 'text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8',
        })
        for part in raw_cookie.split(';'):
            if '=' in part:
                k, v = part.split('=', 1)
                k, v = k.strip(), v.strip()
                if k and v:
                    try:
                        self.session.cookies.set(k, v, domain='www.52pojie.cn')
                    except Exception:
                        self.session.cookies.set(k, v)

    def get(self, url, referer=None):
        headers = {'Referer': referer} if referer else {}
        last_exc = None
        for attempt in range(1, 4):
            try:
                resp = self.session.get(url, headers=headers, timeout=25)
                return resp.status_code, decode_body(resp), resp
            except Exception as e:
                last_exc = e
                warn(f'请求 {url} 连接异常 ({attempt}/3): {e}')
                if attempt < 3:
                    time.sleep(3 * attempt)
        raise last_exc

    def bypass_plain(self, url, html):
        params = extract_plain_params(html)
        if not params:
            return False
        log(f"成功提取 WAF 参数: question={params['question']}, factor={params['factor']}, 码表长度={len(params['chars'])}")
        timestamp = int(time.time() * 1000)
        answer = calc_plain_answer(params['question'], params['factor'])
        payload = build_waf_payload(timestamp, answer)
        encoded = encode_custom_base64(
            json.dumps(payload, separators=(',', ':'), ensure_ascii=False), params['chars'])
        api = BASE + params['api'] if params['api'].startswith('/') else params['api']
        for attempt in range(1, 4):
            resp = self.session.post(api, data=encoded.encode(), headers={
                'Content-Type': 'application/x-www-form-urlencoded; charset=UTF-8',
                'Referer': url, 'X-Requested-With': 'XMLHttpRequest', 'Origin': BASE,
            }, timeout=25)
            body = decode_body(resp)
            log(f'WAF 验证响应 ({attempt}/3): status={resp.status_code}, body={body[:80]}')
            if resp.status_code == 200 and ('ok' in body.lower() or not is_waf_page(body)):
                return True
            time.sleep(1.5 * attempt)
        return False

    def bypass_obfuscated(self, url, html):
        p = parse_obfuscated(html)
        if not p:
            return None
        answer = 'WZWS_CONFIRM_PREFIX_LABEL' + str(
            sum(ord(ch) for ch in p['f']) * p['c'] + 111111)
        challenge = base64.b64encode(answer.encode()).decode()
        infos = base64.b64encode(json.dumps(
            {'hostname': 'www.52pojie.cn', 'scheme': 'https', 'verify': p['verify']},
            separators=(',', ':')).encode()).decode()
        submit_url = f"{BASE}{p['ret']}?wzwschallenge={challenge}&wzwsinfos={infos}"
        log(f"混淆版 WAF 挑战已解析: 方法={p['method']}, F长度={len(p['f'])}, C={p['c']}, "
            f"Y前缀={p['verify'][:8]}, answer={answer}, 正在提交求解...")
        if p['method'] == 'post':
            fields = {}
            try:
                fields = json.loads(base64.b64decode(p['q']).decode('utf-8', 'replace'))
            except Exception:
                pass
            resp = self.session.post(submit_url, data=fields,
                                     headers={'Referer': url}, timeout=25)
        else:
            resp = self.session.get(submit_url, headers={'Referer': url}, timeout=25)
        body = decode_body(resp)
        log(f'混淆版 WAF 求解响应: status={resp.status_code}, len={len(body)}, 仍为挑战页={is_waf_page(body)}')
        return resp.status_code, body

    def safe_get(self, url, referer=None):
        status, html, _ = self.get(url, referer)
        for round_no in range(1, 5):
            if not is_waf_page(html):
                break
            log(f'请求 {url} 触发 WAF 挑战盾，正在求解穿透（第 {round_no} 轮）...')
            if extract_plain_params(html):
                if self.bypass_plain(url, html):
                    time.sleep(1.8)
                    status, html, _ = self.get(url, referer)
                    continue
                break
            result = self.bypass_obfuscated(url, html)
            if result is None:
                warn('WAF 挑战页参数提取失败（明文与混淆版均未识别）')
                try:
                    path = os.path.join(os.path.dirname(os.path.abspath(__file__)), 'challenge.html')
                    with open(path, 'w', encoding='utf-8') as f:
                        f.write(html)
                    warn(f'挑战页样本已保存: {path}（len={len(html)}），请发回分析')
                except Exception as e:
                    warn(f'挑战页样本保存失败: {e}')
                break
            status, html = result
            if not is_waf_page(html):
                break
            time.sleep(1)
        if is_text_captcha(html):
            m = re.search(r'IP:([0-9]+\.[0-9]+\.[0-9]+)\.[0-9]+', html)
            warn(f"WAF 升级为文字验证码（出口 {m.group(1) + '.*' if m else '未知'}），脚本无法自动通过")
        return status, html


def normalize_auth_cookie(raw):
    parts = {}
    for part in raw.split(';'):
        if '=' in part:
            k, v = part.split('=', 1)
            parts[k.strip()] = v.strip()
    auth = next((k for k in parts if k.endswith('_auth')), None)
    salt = next((k for k in parts if k.endswith('_saltkey')), None)
    if not auth or not salt:
        return ''
    return f'{auth}={parts[auth]}; {salt}={parts[salt]}'


def mask_username(name):
    if not name or name in ('未知', '已登录用户'):
        return name
    if name.startswith('UID_') and len(name) > 6:
        return f'UID_{name[4:6]}****{name[-2:]}'
    if len(name) <= 2:
        return name[0] + '*'
    if len(name) <= 4:
        return name[0] + '**' + name[-1]
    return f'{name[:3]}****{name[-2:]}'


def parse_username(html):
    if not html or is_waf_page(html):
        return ''
    m = re.search(r'<strong[^>]*class=["\']vwmy["\'][^>]*>\s*<a[^>]*>([^<]+)</a>', html, re.I) \
        or re.search(r'<a[^>]*title="访问我的空间"[^>]*>([^<]+)</a>', html, re.I)
    if m:
        return m.group(1).strip()
    m = re.search(r'home\.php\?mod=space(?:&amp;|&)uid=(\d+)', html)
    if m:
        return f'UID_{m.group(1)}'
    if '吾爱破解' in html or '52pojie' in html:
        return '已登录用户'
    return ''


def fetch_assets(client):
    assets = {'cb': '未知', 'credit': '未知', 'group': '未知'}
    try:
        _, html = client.safe_get(URL_CREDIT, URL_HOME)
        if is_waf_page(html):
            return assets
        ul = re.search(r'<ul[^>]*class=["\'][^"\']*creditl[^"\']*["\'][^>]*>(.*?)</ul>', html, re.I | re.S)
        if ul:
            items = [re.sub(r'\s+', ' ', re.sub(r'<[^>]+>', ' ', x)).strip()
                     for x in re.findall(r'<li[^>]*>(.*?)</li>', ul.group(1), re.I | re.S)]
            for item in items:
                if '吾爱币' in item:
                    m = re.search(r'(\d+(?:\.\d+)?)\s*CB', item, re.I)
                    if m:
                        assets['cb'] = f'{m.group(1)} CB'
                elif re.match(r'积分\s*[:：]', item) or '总积分' in item:
                    m = re.search(r'(\d+)', item)
                    if m:
                        assets['credit'] = m.group(1)
            if assets['credit'] == '未知':
                for item in items:
                    if re.match(r'贡献\s*[:：]', item):
                        m = re.search(r'(\d+)', item)
                        if m:
                            assets['credit'] = f"{m.group(1)} (贡献)"
                        break
        if assets['cb'] == '未知':
            m = re.search(r'吾爱币[^0-9]*?(\d+(?:\.\d+)?)\s*CB', html, re.I)
            if m:
                assets['cb'] = f'{m.group(1)} CB'
        if assets['credit'] == '未知':
            m = re.search(r'(?:总积分|积分)\s*[:：]\s*(?:<[^>]+>|\s)*(\d+)', html)
            if m:
                assets['credit'] = m.group(1)
        m = re.search(r'<a[^>]*id=["\']g_upmine["\'][^>]*>(.*?)</a>', html, re.I | re.S) \
            or re.search(r'用户组\s*[:：]\s*(?:<[^>]+>|\s)*([^<\r\n|]+)', html)
        if m:
            group = re.sub(r'\s+', ' ', re.sub(r'<[^>]+>', '', m.group(1))).strip()
            group = re.sub(r'^用户组\s*[:：]\s*', '', group)
            if group and '\ufffd' not in group:
                assets['group'] = group
    except Exception as e:
        warn(f'获取资产数据异常: {e}')
    return assets


def strip_text(html):
    return re.sub(r'\s+', ' ', re.sub(r'<[^>]+>', ' ', html)).strip()


def check_in(index, raw_cookie):
    result = {'index': index, 'user': '未知', 'status': '失败', 'msg': '',
              'cb': '未知', 'credit': '未知', 'group': '未知'}
    base_cookie = normalize_auth_cookie(raw_cookie)
    if not base_cookie:
        result['msg'] = 'Cookie 缺少 *_auth 或 *_saltkey'
        return result
    log(f'===> 开始处理第 {index} 个账号...')
    client = Client(base_cookie)
    try:
        log(f'[{index}] 正在访问论坛首页进行预检...')
        status, home = client.safe_get(URL_HOME)
        if is_waf_page(home):
            result['msg'] = 'WAF 未通过（首页仍为挑战页）'
            return result
        if status == 403 or '403 Forbidden' in home:
            result['msg'] = '首页遭遇 403 访问限制 (WAF/CDN阻断)'
            return result
        if '您需要先登录' in home or ('member.php?mod=logging&action=login' in home
                                      and 'action=logout' not in home):
            result['msg'] = 'Cookie 已失效，请重新获取'
            return result
        username = parse_username(home) or '已登录用户'
        result['user'] = username
        log(f'[{index}] 账号身份确认: {mask_username(username)}')
        status_text, msg = '成功', ''
        if 'wbs.png' in home:
            log(f'[{index}] 首页状态显示：今日已打卡 (wbs.png)')
            msg = '今日已签到 (首页状态确认)'
        else:
            time.sleep(random.uniform(2.0, 3.5))
            log(f'[{index}] 正在申请签到任务 (id=2)...')
            a_status, apply_html = client.safe_get(URL_APPLY, URL_HOME)
            log(f'[{index}] apply 响应: status={a_status}, len={len(apply_html)}, '
                f'摘要: {strip_text(apply_html)[:200]}')
            if re.search(r'恭喜您|任务已完成', apply_html):
                msg = '签到成功 🎉'
            elif re.search(r'不是进行中的任务|今日已签到|下期再来', apply_html):
                msg = '今日已签到'
            elif is_waf_page(apply_html):
                status_text, msg = '失败', 'WAF 未通过（apply 仍为挑战页）'
            else:
                time.sleep(random.uniform(2.5, 4.0))
                log(f'[{index}] 正在领取签到任务奖励 (draw)...')
                d_status, draw_html = client.safe_get(URL_DRAW, URL_APPLY)
                log(f'[{index}] draw 请求响应: status={d_status}, len={len(draw_html)}')
                log(f'[{index}] draw 纯文本摘要: {strip_text(draw_html)[:200]}')
                m = re.search(r'<div id="messagetext"[^>]*>.*?<p>(.*?)</p>', draw_html, re.S)
                alert = strip_text(m.group(1)) if m else ''
                if alert:
                    log(f'[{index}] 领奖反馈: {alert}')
                if d_status == 403 or '403 Forbidden' in draw_html:
                    status_text, msg = '失败', '领奖接口触发 403 限制'
                elif '您需要先登录' in draw_html:
                    status_text, msg = '失败', 'Cookie 已失效'
                elif re.search(r'恭喜|完成|奖励|成功', alert) or re.search(r'恭喜您|任务已完成', draw_html):
                    msg = f'签到成功 ({alert})' if alert else '签到成功 🎉'
                elif re.search(r'不是进行中的任务|已经完成|今日已签到|下期再来|已领取', alert + draw_html):
                    msg = f'今日已签到 ({alert})' if alert else '今日已签到'
                else:
                    status_text = '失败'
                    msg = alert or '未获取到明确签到结果，可能触发风控'
        assets = fetch_assets(client)
        log(f"[{index}] 资产总览: 吾爱币={assets['cb']}, 积分={assets['credit']}, 用户组={assets['group']}")
        result.update(status=status_text, msg=msg, **assets)
        return result
    except Exception as e:
        warn(f'执行异常: {e}')
        result['msg'] = f'执行异常: {e}'
        return result


def send_notification(title, content):
    print('==============📣系统通知📣==============')
    print(title)
    print(content, flush=True)
    try:
        here = os.path.dirname(os.path.abspath(__file__))
        for path in (here, os.path.dirname(here), '/ql/data/scripts', '/ql/data/deps'):
            if path and path not in sys.path:
                sys.path.insert(0, path)
        try:
            from sendNotify import send as notify_send
        except ImportError:
            from notify import send as notify_send
        notify_send(title, content)
    except Exception as e:
        warn(f'未找到 sendNotify 推送函数或推送失败: {e}')


def main():
    raw = os.environ.get('WUAI_COOKIE', '')
    if not raw.strip():
        send_notification('吾爱破解', '未填写/未获取 Cookie！请设置 WUAI_COOKIE')
        return
    accounts = [s.strip() for s in re.split(r'[\r\n]+|@@|&', raw)
                if s.strip() and not s.strip().startswith('#')]
    if not accounts:
        send_notification('吾爱破解', 'Cookie 格式无效，未解析到有效账号！')
        return
    log(f'共检测到 {len(accounts)} 个账号待处理。')
    results = []
    for i, account in enumerate(accounts, 1):
        results.append(check_in(i, account))
        if i < len(accounts):
            time.sleep(random.uniform(2.0, 4.5))
    ok = sum(1 for r in results if r['status'] == '成功')
    divider = '────────────'
    lines = ['🔔【52Pojie 每日签到】', divider]
    for idx, r in enumerate(results):
        if idx:
            lines.append(divider)
        group = r['group'] if r['group'] != '未知' else '会员'
        if r['status'] == '成功':
            state = '已签到 ✅' if ('已签到' in r['msg'] or '已打卡' in r['msg']) else f"{r['msg']} ✅"
        else:
            state = f"签到失败 ❌ ({r['msg']})"
        lines.append(f"👤 账号：{r['user']}【{group}】")
        lines.append(f'🎉 状态：{state}')
        lines.append(f"💰 吾爱币：{r['cb']}（积分：{r['credit']}）")
    lines.append(divider)
    lines.append(f"⏰ {datetime.now().strftime('%Y-%m-%d %H:%M:%S')}")
    send_notification(f'吾爱破解签到: 成功{ok}/共{len(results)}', '\n'.join(lines))


if __name__ == '__main__':
    main()
