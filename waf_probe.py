#!/usr/bin/env python3
"""52pojie WAF 探针：curl_cffi TLS 模拟 Chrome + 同一 session 求解混淆版挑战。
只测首页 WAF 是否放行，不带账号 Cookie，不签到。
"""
import base64
import json
import re
import time

UA = ('Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 '
      '(KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36')
BASE = 'https://www.52pojie.cn'


def classify(html):
    if not html:
        return 'empty'
    if 'waf_text_captcha' in html:
        return 'text-captcha'
    if 'wzwsquestion' in html:
        return 'plain'
    if '/WZWSRE' in html:
        return 'obfuscated'
    if 'Please enable JavaScript' in html:
        return 'unknown-challenge'
    return 'real-page'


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


def make_session():
    try:
        from curl_cffi import requests as cffi_requests
        for target in ('chrome131', 'chrome124', 'chrome120', 'chrome'):
            try:
                s = cffi_requests.Session(impersonate=target)
                print(f'client=curl_cffi impersonate={target}')
                return s
            except Exception as e:
                print(f'impersonate {target} unavailable: {e}')
    except ImportError:
        print('client=requests (curl_cffi missing)')
    import requests
    return requests.Session()


def main():
    s = make_session()
    s.headers.update({'User-Agent': UA, 'Accept-Language': 'zh-CN,zh;q=0.9,en;q=0.8',
                      'Accept': 'text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8'})
    try:
        ip = s.get('https://api.ipify.org', timeout=15).text.strip()
        print('egress=' + '.'.join(ip.split('.')[:3]) + '.*')
    except Exception as e:
        print(f'egress check failed: {e}')
    url = BASE + '/'
    for round_no in range(1, 4):
        r = s.get(url, timeout=20)
        html = r.text
        kind = classify(html)
        print(f'round{round_no} GET {url} status={r.status_code} len={len(html)} type={kind} '
              f'cookies={list(s.cookies.keys())}')
        if kind == 'real-page':
            print('RESULT: WAF passed (real page)')
            return
        if kind != 'obfuscated':
            print(f'RESULT: stop, challenge type={kind}')
            return
        p = parse_obfuscated(html)
        if not p:
            print('RESULT: obfuscated parse failed')
            return
        answer = 'WZWS_CONFIRM_PREFIX_LABEL' + str(
            sum(ord(ch) for ch in p['f']) * p['c'] + 111111)
        challenge = base64.b64encode(answer.encode()).decode()
        infos = base64.b64encode(json.dumps(
            {'hostname': 'www.52pojie.cn', 'scheme': 'https', 'verify': p['verify']},
            separators=(',', ':')).encode()).decode()
        submit_url = f"{BASE}{p['ret']}?wzwschallenge={challenge}&wzwsinfos={infos}"
        print(f"round{round_no} parsed method={p['method']} Flen={len(p['f'])} C={p['c']} "
              f"Yprefix={p['verify'][:8]} answer={answer}")
        time.sleep(1)
        if p['method'] == 'post':
            fields = {}
            try:
                fields = json.loads(base64.b64decode(p['q']).decode('utf-8', 'replace'))
            except Exception:
                pass
            r = s.post(submit_url, data=fields, headers={'Referer': url}, timeout=20)
        else:
            r = s.get(submit_url, headers={'Referer': url}, timeout=20)
        html = r.text
        kind = classify(html)
        print(f'round{round_no} submit status={r.status_code} len={len(html)} type={kind} '
              f'cookies={list(s.cookies.keys())}')
        if kind == 'real-page':
            print('RESULT: WAF passed after obfuscated solve')
            return
        url = BASE + '/'
        time.sleep(1)
    print('RESULT: still challenged after 3 rounds')


if __name__ == '__main__':
    main()
