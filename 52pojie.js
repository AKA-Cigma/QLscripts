/*
功能：吾爱破解自动签到
网页端F12抓cookie填到环境变量'WUAI_COOKIE'里，多账号&、@@分隔或新建
Node.js 需安装: npm install got iconv-lite tough-cookie -g
Date: 2026/12/17
cron: 1 9 * * *
new Env('吾爱破解');
*/

const $ = new Env(`吾爱破解`);
$.isRequest = () => 'undefined' !== typeof $request;
const baseURL = `https://www.52pojie.cn`;
const URL_HOME = `${baseURL}/`;
const URL_APPLY = `${baseURL}/home.php?mod=task&do=apply&id=2&referer=%2F`;
const URL_DRAW = `${baseURL}/home.php?mod=task&do=draw&id=2`;
const URL_CREDIT = `${baseURL}/home.php?mod=spacecp&ac=credit&showcredit=1`;

let notify = '';
if ($.isNode()) {
    try {
        notify = require('./notify');
    } catch (e) {
        notify = '';
    }
}

$.logLevel = $.toObj($.isNode() ? process.env[`WUAI_DEBUG`] : $.getdata(`wuai_debug`)) ? 'debug' : 'info';

const rawCookieEnv = $.isNode()
    ? (process.env.WUAI_COOKIE || '')
    : ($.getdata('wuai_cookie') || '');

let cookie = '';

const DEFAULT_HEADERS = {
    Host: 'www.52pojie.cn',
    Connection: 'keep-alive',
    'sec-ch-ua': '"Chromium";v="128", "Not;A=Brand";v="24", "Google Chrome";v="128"',
    'sec-ch-ua-platform': '"Windows"',
    'sec-ch-ua-mobile': '?0',
    'User-Agent': 'Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/128.0.0.0 Safari/537.36',
    Accept: 'text/html,application/xhtml+xml,application/xml;q=0.9,image/avif,image/webp,image/apng,*/*;q=0.8,application/signed-exchange;v=b3;q=0.7',
    Origin: 'https://www.52pojie.cn',
    'Sec-Fetch-Site': 'same-origin',
    'Sec-Fetch-Mode': 'navigate',
    'Sec-Fetch-Dest': 'document',
    'Accept-Encoding': 'gzip, deflate, br',
    'Accept-Language': 'zh-CN,zh;q=0.9,en;q=0.8'
};

// WAF 的 wzws_sid 与出口 IP 绑定：全程复用同一条 keep-alive 连接，
// 避免代理负载均衡下每请求换出口 IP、验证 ok 后仍回挑战页（2026-12-23 本地复现）
let wafHttpsAgent = null;
try {
    const https = require('https');
    wafHttpsAgent = new https.Agent({ keepAlive: true, maxSockets: 1, keepAliveMsecs: 1000 });
} catch (_) {}

function sleep(ms) {
    return new Promise(resolve => setTimeout(resolve, ms));
}

function randDelay(minSec, maxSec) {
    const ms = Math.floor((minSec + Math.random() * (maxSec - minSec)) * 1000);
    return sleep(ms);
}

function parseCookies(cookieStr) {
    if (!cookieStr) return {};
    return cookieStr.split(';').reduce((acc, item) => {
        const idx = item.indexOf('=');
        if (idx > -1) {
            const k = item.slice(0, idx).trim();
            const v = item.slice(idx + 1).trim();
            if (k && v) acc[k] = v;
        }
        return acc;
    }, {});
}

function extractSetCookie(res) {
    if (!res || !res.headers) return '';
    const lowerHeaders = Object.fromEntries(
        Object.entries(res.headers).map(([k, v]) => [k.toLowerCase(), v])
    );
    const setCookie = lowerHeaders['set-cookie'];
    if (!setCookie) return '';
    if (Array.isArray(setCookie)) {
        return setCookie.map(item => item.split(';')[0]).join('; ');
    }
    return setCookie.split(',').map(item => item.split(';')[0]).join('; ');
}

function mergeCookies(oldCk, newCk) {
    const merged = Object.assign(parseCookies(oldCk), parseCookies(newCk));
    return Object.entries(merged).map(([k, v]) => `${k}=${v}`).join('; ');
}

function normalizeAuthCookie(rawCk) {
    if (!rawCk) return '';
    const ckObj = parseCookies(rawCk);
    const authKey = Object.keys(ckObj).find(k => k.endsWith('_auth'));
    const saltKey = Object.keys(ckObj).find(k => k.endsWith('_saltkey'));
    if (!authKey || !saltKey) return '';
    return `${authKey}=${ckObj[authKey]}; ${saltKey}=${ckObj[saltKey]}`;
}

function maskUsername(username) {
    if (!username || username === '未知' || username === '已登录用户') return username;
    if (username.startsWith('UID_') && username.length > 6) {
        return `UID_${username.slice(4, 6)}****${username.slice(-2)}`;
    }
    if (username.length <= 2) return username[0] + '*';
    if (username.length <= 4) return username[0] + '**' + username[username.length - 1];
    return `${username.slice(0, 3)}****${username.slice(-2)}`;
}

// 优先用 rawBody 按 GBK 解码（不修改全局 Env 编码，避免影响其他接口）
function decodeResponseHtml(res) {
    if (!res) return '';
    if (res.rawBody && $.isNode()) {
        try {
            const iconv = require('iconv-lite');
            const gbkText = iconv.decode(res.rawBody, 'gbk');
            if (gbkText && !gbkText.includes('\ufffd')) {
                return gbkText;
            }
        } catch (_) {}
    }
    return res.body || '';
}

function decodeGarbledGbk(str) {
    if (!str || !str.includes('\ufffd')) return str;
    try {
        const iconv = require('iconv-lite');
        const buf = Buffer.from(str, 'utf8');
        const decoded = iconv.decode(buf, 'gbk');
        if (decoded && !decoded.includes('\ufffd')) return decoded;
    } catch (_) {}
    return str;
}

// ---- 网宿 (WZWS) WAF 纯原生求解器 ----
function isWafPage(html) {
    if (!html) return false;
    return ((html.includes('wzwsquestion') || /LZ\s*=/.test(html)) && html.includes('waf_zw_verify'))
        || html.includes('Please enable JavaScript and refresh the page');
}

function extractWafParams(html) {
    const mQ = /wzwsquestion\s*=\s*['"]([0-9]+)['"]/.exec(html) || /LZ\s*=\s*['"]([0-9]+)['"]/.exec(html);
    const mF = /wzwsfactor\s*=\s*['"]([0-9]+)['"]/.exec(html) || /LJ\s*=\s*['"]([0-9]+)['"]/.exec(html);
    const mB = /base64_chars\s*=\s*['"]([^'"]+)['"]/.exec(html) || /LE\s*=\s*['"]([0-9a-zA-Z\/+]+={0,2})['"]/.exec(html);
    const mApi = /dynamicapi\s*=\s*['"]([^'"]+)['"]/.exec(html);
    if (!mQ || !mF || !mB) return null;
    return {
        question: mQ[1],
        factor: parseInt(mF[1], 10),
        base64Chars: mB[1],
        api: mApi ? mApi[1] : '/waf_zw_verify'
    };
}

function calcWafAnswer(question, factor) {
    let d = 0;
    let s = 1;
    for (let p = 0; p < question.length; p++) {
        d = 2 * (d + question.charCodeAt(p));
        s = 2 * (s + p + 1);
    }
    d = d * factor + s;
    return `WZWS_CONFIRM_PREFIX_LABEL${d}`;
}

function encodeCustomBase64(str, base64Chars) {
    const bytes = Buffer.from(str, 'utf8');
    let out = '';
    let i = 0;
    while (i < bytes.length) {
        const b1 = bytes[i++];
        if (i === bytes.length) {
            out += base64Chars[b1 >> 2];
            out += base64Chars[(b1 & 3) << 4];
            out += '==';
            break;
        }
        const b2 = bytes[i++];
        if (i === bytes.length) {
            out += base64Chars[b1 >> 2];
            out += base64Chars[((b1 & 3) << 4) | ((b2 & 0xf0) >> 4)];
            out += base64Chars[(b2 & 0x0f) << 2];
            out += '=';
            break;
        }
        const b3 = bytes[i++];
        out += base64Chars[b1 >> 2];
        out += base64Chars[((b1 & 3) << 4) | ((b2 & 0xf0) >> 4)];
        out += base64Chars[((b2 & 0x0f) << 2) | ((b3 & 0xc0) >> 6)];
        out += base64Chars[b3 & 0x3f];
    }
    return out;
}


function x64hash128(key,seed){
 seed=seed||0; const c1=[0x87c37b91,0x114253d5],c2=[0x4cf5ad43,0x2745937f];
 function fmix(h){h[0]^=h[1]>>>16;h[1]^=h[0]>>>16;h=mul64(h,[0x85ebca6b,0xc2b2ae35]);h[0]^=h[1]>>>16;h[1]^=h[0]>>>16;h=mul64(h,[0x27d4eb2f,0x165667b1]);h[0]^=h[1]>>>16;h[1]^=h[0]>>>16;return h;}
 function mul64(m,n){m=[m[0]>>>16,m[0]&0xffff,m[1]>>>16,m[1]&0xffff];n=[n[0]>>>16,n[0]&0xffff,n[1]>>>16,n[1]&0xffff];const r=[0,0,0,0];r[3]+=m[3]*n[3];r[2]+=r[3]>>>16;r[3]&=0xffff;r[2]+=m[2]*n[3];r[1]+=r[2]>>>16;r[2]&=0xffff;r[2]+=m[3]*n[2];r[1]+=r[2]>>>16;r[2]&=0xffff;r[1]+=m[1]*n[3];r[0]+=r[1]>>>16;r[1]&=0xffff;r[1]+=m[2]*n[2];r[0]+=r[1]>>>16;r[1]&=0xffff;r[1]+=m[3]*n[1];r[0]+=r[1]>>>16;r[1]&=0xffff;r[0]+=m[0]*n[3]+m[1]*n[2]+m[2]*n[1]+m[3]*n[0];r[0]&=0xffff;return[(r[0]<<16)|(r[1]&0xffff),(r[2]<<16)|(r[3]&0xffff)];}
 function rotl64(h,n){n%=64;if(n===32)return[h[1],h[0]];if(n<32)return[(h[0]<<n)|(h[1]>>>(32-n)),(h[1]<<n)|(h[0]>>>(32-n))];n-=32;return[(h[1]<<n)|(h[0]>>>(32-n)),(h[0]<<n)|(h[1]>>>(32-n))];}
 function xor64(h,k){return[h[0]^k[0],h[1]^k[1]];}
 function add64(h,k){let l=h[1]+k[1];return[(h[0]+k[0]+(l>0xffffffff?1:0))|0,l|0];}
 let h1=[0,seed],h2=[0,seed];const len=key.length;let i=0;
 for(;i+16<=len;i+=16){let k1=[key.charCodeAt(i+4)|(key.charCodeAt(i+5)<<8)|(key.charCodeAt(i+6)<<16)|(key.charCodeAt(i+7)<<24),key.charCodeAt(i)|(key.charCodeAt(i+1)<<8)|(key.charCodeAt(i+2)<<16)|(key.charCodeAt(i+3)<<24)];
 let k2=[key.charCodeAt(i+12)|(key.charCodeAt(i+13)<<8)|(key.charCodeAt(i+14)<<16)|(key.charCodeAt(i+15)<<24),key.charCodeAt(i+8)|(key.charCodeAt(i+9)<<8)|(key.charCodeAt(i+10)<<16)|(key.charCodeAt(i+11)<<24)];
 k1=mul64(k1,c1);k1=rotl64(k1,31);k1=mul64(k1,c2);h1=xor64(h1,k1);h1=rotl64(h1,27);h1=add64(h1,h2);h1=add64(mul64(h1,[0,5]),[0,0x52dce729]);
 k2=mul64(k2,c2);k2=rotl64(k2,33);k2=mul64(k2,c1);h2=xor64(h2,k2);h2=rotl64(h2,31);h2=add64(h2,h1);h2=add64(mul64(h2,[0,5]),[0,0x38495ab5]);}
 let k1=[0,0],k2=[0,0];const tail=key.slice(i);
 switch(tail.length){case 15:k2=xor64(k2,[tail.charCodeAt(14)<<16,0]);case 14:k2=xor64(k2,[tail.charCodeAt(13)<<8,0]);case 13:k2=xor64(k2,[tail.charCodeAt(12),0]);case 12:k2=xor64(k2,[0,tail.charCodeAt(11)<<24]);case 11:k2=xor64(k2,[0,tail.charCodeAt(10)<<16]);case 10:k2=xor64(k2,[0,tail.charCodeAt(9)<<8]);case 9:k2=xor64(k2,[0,tail.charCodeAt(8)]);k2=mul64(k2,c2);k2=rotl64(k2,33);k2=mul64(k2,c1);h2=xor64(h2,k2);
 case 8:k1=xor64(k1,[tail.charCodeAt(7)<<24,0]);case 7:k1=xor64(k1,[tail.charCodeAt(6)<<16,0]);case 6:k1=xor64(k1,[tail.charCodeAt(5)<<8,0]);case 5:k1=xor64(k1,[tail.charCodeAt(4),0]);case 4:k1=xor64(k1,[0,tail.charCodeAt(3)<<24]);case 3:k1=xor64(k1,[0,tail.charCodeAt(2)<<16]);case 2:k1=xor64(k1,[0,tail.charCodeAt(1)<<8]);case 1:k1=xor64(k1,[0,tail.charCodeAt(0)]);k1=mul64(k1,c1);k1=rotl64(k1,31);k1=mul64(k1,c2);h1=xor64(h1,k1);}
 h1=xor64(h1,[0,len]);h2=xor64(h2,[0,len]);h1=add64(h1,h2);h2=add64(h2,h1);h1=fmix(h1);h2=fmix(h2);h1=add64(h1,h2);h2=add64(h2,h1);
 const hex=n=>('00000000'+(n>>>0).toString(16)).slice(-8);
 return hex(h1[0])+hex(h1[1])+hex(h2[0])+hex(h2[1]);
}
function createFingerprint(d) {
    const p = [d.plugins && d.plugins.fp, d.fonts && d.fonts.fp, d.screenObject.colorDepth,
        JSON.stringify(d.intlObject), JSON.stringify(d.deviceInfos), d.touchSupport,
        d.navigatorObject.platform, d.navigatorObject.vendor, JSON.stringify(d.storageObject),
        d.functions.eval_tostring_length, d.audio,
        typeof d.webGL === 'object' ? d.webGL.fp : undefined,
        typeof d.canvas === 'object' ? d.canvas.fp : undefined];
    for (const q in p) if (p[q] === undefined) p[q] = '';
    return x64hash128(p.toString(), 31);
}

function buildWafPayload(timestamp, answer, userAgent) {
    const y = (timestamp % 10) || 10;
    const pluginsDetails = [
        { name: 'PDF Viewer', description: 'Portable Document Format', filename: 'internal-pdf-viewer', mimetypes: [{ type: 'application/pdf', suffixes: 'pdf' }, { type: 'text/pdf', suffixes: 'pdf' }] },
        { name: 'Chrome PDF Viewer', description: 'Portable Document Format', filename: 'internal-pdf-viewer', mimetypes: [{ type: 'application/pdf', suffixes: 'pdf' }, { type: 'text/pdf', suffixes: 'pdf' }] },
        { name: 'Chromium PDF Viewer', description: 'Portable Document Format', filename: 'internal-pdf-viewer', mimetypes: [{ type: 'application/pdf', suffixes: 'pdf' }, { type: 'text/pdf', suffixes: 'pdf' }] },
        { name: 'Microsoft Edge PDF Viewer', description: 'Portable Document Format', filename: 'internal-pdf-viewer', mimetypes: [{ type: 'application/pdf', suffixes: 'pdf' }, { type: 'text/pdf', suffixes: 'pdf' }] },
        { name: 'WebKit built-in PDF', description: 'Portable Document Format', filename: 'internal-pdf-viewer', mimetypes: [{ type: 'application/pdf', suffixes: 'pdf' }, { type: 'text/pdf', suffixes: 'pdf' }] }
    ];
    const fpInfos = {
        errors: {},
        plugins: {
            details: pluginsDetails,
            names: pluginsDetails.map(p => p.name),
            fp: '9772d5556d57fcc8177f76029bfd92ef'
        },
        fonts: {
            names: ['Arial', 'Arial Black', 'Calibri', 'Comic Sans MS', 'Courier New', 'Georgia', 'Helvetica', 'Impact', 'Segoe UI', 'Tahoma', 'Times New Roman', 'Verdana'],
            fp: '1b16b21419cf4eed8bdae341d01ae629'
        },
        screenObject: {
            screenResolution: [1920, 1080],
            availableScreenResolution: [1920, 1040],
            colorDepth: 24,
            availTop: 0,
            availLeft: 0,
            isExtended: false,
            pixelDepth: 24,
            orientation: { angle: 0, type: 'landscape-primary' }
        },
        intlObject: {
            locale: 'zh-CN',
            calendar: 'gregory',
            numberingSystem: 'latn',
            timeZone: 'Asia/Shanghai',
            year: 'numeric',
            month: 'numeric',
            day: 'numeric',
            timezoneOffset: -480
        },
        touchSupport: [0, false, false],
        audio: '124.04347527516074',
        webdriver: false,
        webGL: {
            webgl_version: 'WebGL 1.0 (OpenGL ES 2.0 Chromium)',
            webgl_vendor_and_renderer: 'Google Inc. (NVIDIA)~ANGLE (NVIDIA, NVIDIA GeForce RTX 4060 Laptop GPU Direct3D11 vs_5_0 ps_5_0, D3D11)',
            webgl_unmasked_renderer: 'ANGLE (NVIDIA, NVIDIA GeForce RTX 4060 Laptop GPU Direct3D11 vs_5_0 ps_5_0, D3D11)',
            webgl_unmasked_vendor: 'Google Inc. (NVIDIA)',
            webgl_aliased_point_size_range: [1, 1024],
            webgl_fragment_shader_medium_int_precision_rangeMax: 30,
            webgl_fragment_shader_medium_int_precision_rangeMin: 31,
            fp: 'ba6faa254e58a06a3de7ed87b7f1f4e5'
        },
        canvas: {
            canvas_winding: true,
            fp: '5f1789b44d2008b266b283ffa91bb040'
        },
        deviceInfos: {
            deviceMemory: 8,
            hardwareConcurrency: 16
        },
        storageObject: {
            localStorage: true,
            openDatabase: false,
            indexedDb: true,
            sessionStorage: true,
            addBehavior: false
        },
        navigatorObject: {
            userAgent: userAgent,
            platform: 'Win32',
            vendor: 'Google Inc.',
            language: 'zh-CN',
            languages: ['zh-CN', 'zh', 'en'],
            productSub: '20030107'
        },
        functions: {
            eval_tostring_length: 33
        },
        dateTime: {
            timestamp: timestamp
        },
        fp: '',
        protocol: 'https'
    };

    // fp 必须按页面算法现算，写死值会被服务端判指纹不一致、验证后仍回挑战页（2026-12-23 实测）
    fpInfos.fp = createFingerprint(fpInfos);
    for (const key of Object.keys(fpInfos)) {
        const sec = fpInfos[key];
        if (sec && typeof sec === 'object' && !Array.isArray(sec)) {
            let x = 0;
            for (const k of Object.keys(sec)) {
                const val = sec[k];
                if (typeof val === 'number') {
                    x += Math.trunc(val);
                } else if (typeof val === 'string') {
                    x += val.length;
                } else {
                    x += y;
                }
            }
            if (x) sec.verify = x * y;
        }
    }

    return {
        fp_infos: fpInfos,
        answer: answer,
        hostname: 'www.52pojie.cn',
        scheme: 'https'
    };
}

function httpGet(url, extraHeaders = {}) {
    return new Promise((resolve, reject) => {
        const req = {
            url,
            headers: Object.assign({}, DEFAULT_HEADERS, extraHeaders, { cookie }),
            ...(wafHttpsAgent ? { agent: { https: wafHttpsAgent } } : {})
        };
        $.get(req, (err, resp, body) => {
            if (err && !resp) return reject(new Error(err));
            if (resp) {
                const setCk = extractSetCookie(resp);
                if (setCk) cookie = mergeCookies(cookie, setCk);
            }
            const resObj = {
                statusCode: resp ? resp.statusCode : 0,
                headers: resp ? resp.headers : {},
                rawBody: resp ? resp.rawBody : null,
                body: body || (resp && resp.body) || ''
            };
            resObj.body = decodeResponseHtml(resObj);
            resolve(resObj);
        });
    });
}

function httpPost(url, body, extraHeaders = {}) {
    return new Promise((resolve, reject) => {
        const req = {
            url,
            headers: Object.assign({}, DEFAULT_HEADERS, extraHeaders, { cookie }),
            body,
            ...(wafHttpsAgent ? { agent: { https: wafHttpsAgent } } : {})
        };
        $.post(req, (err, resp, respBody) => {
            if (err && !resp) return reject(new Error(err));
            if (resp) {
                const setCk = extractSetCookie(resp);
                if (setCk) cookie = mergeCookies(cookie, setCk);
            }
            const resObj = {
                statusCode: resp ? resp.statusCode : 0,
                headers: resp ? resp.headers : {},
                rawBody: resp ? resp.rawBody : null,
                body: respBody || (resp && resp.body) || ''
            };
            resObj.body = decodeResponseHtml(resObj);
            resolve(resObj);
        });
    });
}


// 混淆版挑战（2026-12-23 对青龙样本 challenge.html 反混淆确认协议）：
// 顶层变量依次为 回跳路径(/WZWSRE+base64原路径) / F / C(数字) / 方法 / Q / 字符集 / Y(verify令牌)
// answer = WZWS_CONFIRM_PREFIX_LABEL + (sum(charCode(F)) * C + 111111)
// 浏览器动作：GET 跳转 回跳路径?wzwschallenge=base64(answer)&wzwsinfos=base64(JSON{hostname,scheme,verify:Y})
// 方法为 post 时改为向同一 URL 表单 POST（字段来自 base64 解码 Q 的 JSON）
function extractObfuscatedWafParams(html) {
    const mRet = /['"](\/WZWSRE[A-Za-z0-9+/=]+)['"]/.exec(html);
    const mFC = /(?:var\s+)?\w+\s*=\s*['"]([^'"]{4,32})['"]\s*[,;]\s*(?:var\s+)?\w+\s*=\s*['"](\d{2,6})['"]/.exec(html);
    const mTail = /(?:var\s+)?\w+\s*=\s*['"](GET|POST|get|post)['"]\s*[,;]\s*(?:var\s+)?\w+\s*=\s*['"]([^'"]*)['"]\s*[,;]\s*(?:var\s+)?\w+\s*=\s*['"]([^'"]*)['"]\s*[,;]\s*(?:var\s+)?\w+\s*=\s*['"]([0-9a-fA-F]{32,})['"]/.exec(html);
    if (!mRet || !mFC) return null;
    if (mTail) {
        return { ret: mRet[1], f: mFC[1], c: parseInt(mFC[2], 10), method: mTail[1].toLowerCase(), q: mTail[2], verify: mTail[4] };
    }
    // 布局变体：p/Q/M/Y 被其他代码隔开，分别找方法与 verify 令牌
    const mMethod = /(?:var\s+)?\w+\s*=\s*['"](GET|POST|get|post)['"]/.exec(html);
    const mVerify = /(?:var\s+)?\w+\s*=\s*['"]([0-9a-fA-F]{64,})['"]/.exec(html);
    if (!mMethod || !mVerify) return null;
    return { ret: mRet[1], f: mFC[1], c: parseInt(mFC[2], 10), method: mMethod[1].toLowerCase(), q: '', verify: mVerify[1] };
}

async function bypassObfuscatedWaf(currentUrl, htmlContent) {
    const params = extractObfuscatedWafParams(htmlContent);
    if (!params) return null;
    let sum = 0;
    for (let i = 0; i < params.f.length; i++) sum += params.f.charCodeAt(i);
    const answer = `WZWS_CONFIRM_PREFIX_LABEL${sum * params.c + 111111}`;
    const challenge = Buffer.from(answer, 'utf8').toString('base64');
    const infos = Buffer.from(JSON.stringify({
        hostname: 'www.52pojie.cn', scheme: 'https', verify: params.verify
    }), 'utf8').toString('base64');
    const url = `${baseURL}${params.ret}?wzwschallenge=${challenge}&wzwsinfos=${infos}`;
    $.info(`混淆版 WAF 挑战已解析: 方法=${params.method}, F长度=${params.f.length}, C=${params.c}, Y前缀=${params.verify.slice(0, 8)}, answer=${answer}, cookie字段=${Object.keys(parseCookies(cookie)).join(',')}, 正在提交求解...`);
    if (params.method === 'post') {
        let fields = {};
        try { fields = JSON.parse(Buffer.from(params.q, 'base64').toString('utf8')); } catch (_) {}
        const form = new URLSearchParams();
        for (const [k, v] of Object.entries(fields)) {
            if (v && typeof v === 'object') {
                for (const [k2, v2] of Object.entries(v)) form.append(k2, String(v2));
            } else {
                form.append(k, String(v));
            }
        }
        return httpPost(url, form.toString(), {
            'Content-Type': 'application/x-www-form-urlencoded',
            Referer: currentUrl
        });
    }
    return httpGet(url, { Referer: currentUrl });
}

function classifyWafPage(html) {
    if (!html) return 'empty';
    if (html.includes('waf_text_captcha')) return 'text-captcha';
    if (html.includes('wzwsquestion')) return 'plain';
    if (html.includes('/WZWSRE')) return 'obfuscated';
    if (html.includes('Please enable JavaScript')) return 'unknown-challenge';
    return 'real-page';
}

function logWafDiagnostics(tag, html) {
    const body = html || '';
    $.info(`${tag}: 类型=${classifyWafPage(body)}, len=${body.length}, cookie字段=${Object.keys(parseCookies(cookie)).join(',')}`);
    if ($.isNode() && typeof process !== 'undefined' && process.env.WUAI_SAVE_CHALLENGE === '1') {
        try {
            require('fs').writeFileSync('challenge.html', body);
            $.info('已保存挑战页到 challenge.html');
        } catch (e) { $.warn(`保存挑战页失败: ${e.message || e}`); }
    }
    // 提取失败时打印关键锚点附近片段，看变量布局与样本的差异（不含账号凭据）
    for (const anchorText of ['/WZWSRE', "'GET'", "'POST'", 'wzwsquestion']) {
        const idx = body.indexOf(anchorText);
        if (idx > -1) {
            $.info(`片段[${anchorText}]: ${body.slice(Math.max(0, idx - 40), idx + 160).replace(/\s+/g, ' ')}`);
            break;
        }
    }
}

async function bypassWaf(currentUrl, htmlContent) {
    const params = extractWafParams(htmlContent);
    if (!params) {
        const res = await bypassObfuscatedWaf(currentUrl, htmlContent);
        if (res) {
            const setCkNames = ((res.headers && res.headers['set-cookie']) || []).map(c => String(c).split('=')[0]);
            $.info(`混淆版 WAF 求解响应: status=${res.statusCode}, len=${(res.body || '').length}, 仍为挑战页=${isWafPage(res.body)}, set-cookie字段=${setCkNames.join(',') || '无'}, connection=${(res.headers && res.headers.connection) || '无'}`);
            if (isWafPage(res.body)) logWafDiagnostics('求解后页面', res.body);
            return { res };
        }
        $.warn('WAF 挑战页参数提取失败（明文与混淆版均未识别，出口 IP 可能被风控）');
        logWafDiagnostics('提取失败页面', htmlContent);
        return false;
    }
    $.info(`成功提取 WAF 参数: question=${params.question}, factor=${params.factor}, 码表长度=${params.base64Chars.length}`);
    const timestamp = Date.now();
    const answer = calcWafAnswer(params.question, params.factor);
    const payloadObj = buildWafPayload(timestamp, answer, DEFAULT_HEADERS['User-Agent']);
    const encodedData = encodeCustomBase64(JSON.stringify(payloadObj), params.base64Chars);
    const apiUrl = params.api.startsWith('/') ? `${baseURL}${params.api}` : params.api;

    for (let attempt = 1; attempt <= 3; attempt++) {
        try {
            const res = await httpPost(apiUrl, encodedData, {
                'Content-Type': 'application/x-www-form-urlencoded; charset=UTF-8',
                Referer: currentUrl,
                'Sec-Fetch-Dest': 'empty',
                'Sec-Fetch-Mode': 'cors',
                'Sec-Fetch-Site': 'same-origin',
                'X-Requested-With': 'XMLHttpRequest'
            });
            $.info(`WAF 验证响应 (${attempt}/3): status=${res.statusCode}, body=${String(res.body).slice(0, 80)}, cookie字段=${Object.keys(parseCookies(cookie)).join(',')}`);
            if (res.statusCode === 200 && (res.body.toLowerCase().includes('ok') || !isWafPage(res.body))) {
                return true;
            }
        } catch (e) {
            $.warn(`WAF 验证请求异常 (${attempt}/3): ${e.message || e}`);
        }
        await sleep(1500 * attempt);
    }
    $.error('WAF 验证重试 3 次后均失败！');
    return false;
}

function isTextCaptchaPage(html) {
    return !!html && html.includes('waf_text_captcha');
}

async function safeGet(url, extraHeaders = {}, maxRetries = 3) {
    let lastErr = null;
    for (let attempt = 1; attempt <= maxRetries; attempt++) {
        try {
            let res = await httpGet(url, extraHeaders);
            // WAF 放行不稳定（验证 ok 后仍可能回挑战页），循环求解最多 4 轮
            for (let round = 1; round <= 4 && isWafPage(res.body); round++) {
                $.info(`请求 ${url} 触发 WAF 挑战盾，正在求解穿透（第 ${round} 轮）...`);
                const ok = await bypassWaf(url, res.body);
                if (ok && ok.res && !isWafPage(ok.res.body)) {
                    res = ok.res;
                    break;
                }
                if (!ok) {
                    // 混淆版挑战求解不了：丢弃 wzws_sid 换新会话重试，可能拿到明文版
                    cookie = cookie.replace(/;?\s*wzws_sid=[^;]*/g, '');
                    await sleep(2000);
                    res = await httpGet(url, extraHeaders);
                    continue;
                }
                await sleep(1800);
                res = (ok && ok.res) ? ok.res : await httpGet(url, extraHeaders);
            }
            if (isTextCaptchaPage(res.body)) {
                const mIp = /IP:([0-9]+\.[0-9]+\.[0-9]+)\.[0-9]+/.exec(res.body);
                $.warn(`WAF 升级为文字验证码（出口 ${mIp ? mIp[1] + '.*' : '未知'}），脚本无法自动通过；若多次运行出口网段不同，说明代理在轮换出口 IP，需在 OpenClash 里把 52pojie.cn 固定直连或固定单一节点`);
                return res;
            }
            if ((res.statusCode === 403 || res.body.includes('403 Forbidden')) && attempt < maxRetries) {
                const waitMs = Math.floor((2.5 * attempt + 1 + Math.random() * 1.5) * 1000);
                $.warn(`请求 ${url} 遭遇 403 频控阻断，等待 ${(waitMs / 1000).toFixed(1)} 秒后重试 (${attempt}/${maxRetries})...`);
                await sleep(waitMs);
                continue;
            }
            return res;
        } catch (e) {
            lastErr = e;
            $.warn(`请求 ${url} 网络异常 (${attempt}/${maxRetries}): ${e.message || e}`);
            if (attempt < maxRetries) await sleep(2000 * attempt);
        }
    }
    if (lastErr) throw lastErr;
}

function parseAccountUsername(html) {
    if (!html || isWafPage(html) || html.includes('<title>403 Forbidden</title>')) return '';
    const m1 = /<strong[^>]*class=["']vwmy["'][^>]*>\s*<a[^>]*>([^<]+)<\/a>\s*<\/strong>/i.exec(html)
        || /<strong[^>]*><a[^>]*href="[^"]*uid=\d+"[^>]*>([^<]*)<\/a><\/strong>/i.exec(html)
        || /<a[^>]*title="访问我的空间"[^>]*>([^<]+)<\/a>/i.exec(html);
    if (m1 && m1[1]) return m1[1].trim();
    const mUid = /home\.php\?mod=space&amp;uid=(\d+)|home\.php\?mod=space&uid=(\d+)/i.exec(html);
    if (mUid) return `UID_${mUid[1] || mUid[2]}`;
    if (html.includes('吾爱破解') || html.includes('52pojie')) return '已登录用户';
    return '';
}

async function fetchUserAssets() {
    const assets = { cb: '未知', credit: '未知', group: '未知' };
    try {
        const res = await safeGet(URL_CREDIT, { Referer: URL_HOME, 'Sec-Fetch-Site': 'same-origin' });
        const html = res.body || '';
        if (isWafPage(html)) return assets;

        // 1. 解析 <ul class="creditl ..."> 列表项（GBK 正常解码后结构清晰）
        const ulMatch = /<ul[^>]*class=["'][^"']*creditl[^"']*["'][^>]*>([\s\S]*?)<\/ul>/i.exec(html);
        if (ulMatch) {
            const items = [...ulMatch[1].matchAll(/<li[^>]*>([\s\S]*?)<\/li>/gi)]
                .map(m => m[1].replace(/<[^>]+>/g, ' ').replace(/\s+/g, ' ').trim())
                .filter(Boolean);
            $.debug(`[资产列表明细]: ${items.join(' | ')}`);

            for (const item of items) {
                if (item.includes('吾爱币')) {
                    const m = /(\d+(?:\.\d+)?)\s*CB/i.exec(item);
                    if (m) assets.cb = `${m[1]} CB`;
                } else if (/^积分\s*[:：]/.test(item) || /总积分\s*[:：]/.test(item)) {
                    const m = /(\d+)/.exec(item);
                    if (m) assets.credit = m[1];
                }
            }
            // 若没有单独的“总积分/积分”项，可回退取“贡献”数值
            if (assets.credit === '未知') {
                const contribItem = items.find(it => /^贡献\s*[:：]/.test(it));
                if (contribItem) {
                    const m = /(\d+)/.exec(contribItem);
                    if (m) assets.credit = `${m[1]} (贡献)`;
                }
            }
        }

        // 2. 兜底匹配吾爱币与总积分
        if (assets.cb === '未知') {
            const mCb = /吾爱币[^0-9]*?(\d+(?:\.\d+)?)\s*CB/i.exec(html)
                || /(\d+(?:\.\d+)?)\s*CB/i.exec(html);
            if (mCb) assets.cb = `${mCb[1]} CB`;
        }
        if (assets.credit === '未知') {
            const mCredit = /(?:总积分|积分)\s*[:：]\s*(?:<[^>]+>|\s)*(\d+)/i.exec(html);
            if (mCredit) assets.credit = mCredit[1];
        }

        // 3. 匹配用户组（例如 <a id="g_upmine" ...>用户组: 会员</a> 或页面内用户组字段）
        const mGroup = /<a[^>]*id=["']g_upmine["'][^>]*>([\s\S]*?)<\/a>/i.exec(html)
            || /用户组\s*[:：]\s*(?:<[^>]+>|\s)*([^<\r\n|]+)/i.exec(html);
        if (mGroup) {
            const cleanGroup = mGroup[1]
                .replace(/<[^>]+>/g, '')
                .replace(/^用户组\s*[:：]\s*/i, '')
                .trim();
            if (cleanGroup && !cleanGroup.includes('\ufffd')) {
                assets.group = cleanGroup;
            }
        }
    } catch (e) {
        $.warn(`获取资产数据异常: ${e.message || e}`);
    }
    return assets;
}

async function saveCookieFromRequest() {
    const rawReqCk = ($request && $request.headers && ($request.headers.Cookie || $request.headers.cookie)) || '';
    const cleanCk = normalizeAuthCookie(rawReqCk);
    if (cleanCk && cleanCk.includes('_auth=')) {
        $.setdata(cleanCk, 'wuai_cookie');
        await sendNotification($.name, '', '写入Cookie成功 🎉');
    } else {
        $.error('写入Cookie失败, 关键值 (*_auth / *_saltkey) 缺失');
    }
}

async function checkInSingleAccount(index, rawCk) {
    const baseCk = normalizeAuthCookie(rawCk);
    if (!baseCk) {
        return { index, user: '未知', status: '失败', msg: 'Cookie 缺少 *_auth 或 *_saltkey', cb: '未知', credit: '未知', group: '未知' };
    }
    cookie = baseCk;
    $.info(`===> 开始处理第 ${index} 个账号...`);

    let username = '未知';
    try {
        // 1. 访问首页进行登录态与打卡状态预检
        $.info(`[${index}] 正在访问论坛首页进行预检...`);
        const homeRes = await safeGet(URL_HOME, { 'Sec-Fetch-Site': 'none' });
        const homeHtml = homeRes.body || '';

        if (isWafPage(homeHtml)) {
            return { index, user: '未知', status: '失败', msg: 'WAF 未通过（首页仍为挑战页）', cb: '未知', credit: '未知', group: '未知' };
        }

        if (homeRes.statusCode === 403 || homeHtml.includes('403 Forbidden')) {
            return { index, user: '未知', status: '失败', msg: '首页遭遇 403 访问限制 (WAF/CDN阻断)', cb: '未知', credit: '未知', group: '未知' };
        }

        if (
            homeHtml.match(/(您需要先登录|ÏÈµÇÂ¼|Ҫȵ¼)/) ||
            (homeHtml.includes('member.php?mod=logging&action=login') && !homeHtml.includes('action=logout'))
        ) {
            return { index, user: '未知', status: '失败', msg: 'Cookie 已失效，请重新获取', cb: '未知', credit: '未知', group: '未知' };
        }

        username = parseAccountUsername(homeHtml) || '已登录用户';
        $.info(`[${index}] 账号身份确认: ${maskUsername(username)}`);

        let status = '成功';
        let msg = '';

        // 首页已出现 wbs.png 表示今日已打卡
        if (homeHtml.includes('wbs.png')) {
            $.info(`[${index}] 首页状态显示：今日已打卡 (wbs.png)`);
            msg = '今日已签到 (首页状态确认)';
        } else {
            await randDelay(2.0, 3.5);

            // 2. 申请签到任务 (Apply)
            $.info(`[${index}] 正在申请签到任务 (id=2)...`);
            const applyRes = await safeGet(URL_APPLY, {
                Referer: URL_HOME,
                'Sec-Fetch-Site': 'same-origin'
            });
            const applyHtml = applyRes.body || '';
            const applyText = decodeGarbledGbk(
                applyHtml.replace(/<[^>]+>/g, ' ').replace(/\s+/g, ' ').trim()
            );
            $.info(`[${index}] apply 响应: status=${applyRes.statusCode}, len=${applyHtml.length}, 摘要: ${applyText.slice(0, 200)}`);

            if (applyHtml.match(/(恭喜您|任务已完成|ÒÑÍê³É)/)) {
                msg = '签到成功 🎉';
            } else if (applyHtml.match(/(不是进行中的任务|今日已签到|下期再来|ÄúÒÑ)/)) {
                msg = '今日已签到';
            } else if (isWafPage(applyHtml)) {
                status = '失败';
                msg = 'WAF 未通过（apply 仍为挑战页）';
            } else {
                // 3. 领取签到奖励 (Draw)
                await randDelay(2.5, 4.0);
                $.info(`[${index}] 正在领取签到任务奖励 (draw)...`);
                const drawRes = await safeGet(URL_DRAW, {
                    Referer: URL_APPLY,
                    'Sec-Fetch-Site': 'same-origin'
                });
                const drawHtml = drawRes.body || '';

                // ---- draw 请求详细 debug 日志 ----
                const drawHeaders = drawRes.headers || {};
                const locHeader = drawHeaders.location || drawHeaders.Location || '';
                const plainText = decodeGarbledGbk(
                    drawHtml.replace(/<[^>]+>/g, ' ').replace(/\s+/g, ' ').trim()
                );
                $.info(
                    `[${index}] draw 请求响应: status=${drawRes.statusCode}, len=${drawHtml.length}` +
                    (locHeader ? `, location=${locHeader}` : '')
                );
                $.info(`[${index}] draw 纯文本摘要: ${plainText.slice(0, 200)}`);
                $.debug(`[${index}] draw 纯文本摘要: ${plainText.slice(0, 300)}`);
                $.debug(`[${index}] draw 原始 HTML 片段: ${drawHtml.slice(0, 800)}`);

                const mAlert = /<div id="messagetext"[^>]*>.*?<p>([\s\S]*?)<\/p>/i.exec(drawHtml);
                const rawAlert = mAlert ? mAlert[1].replace(/<[^>]+>/g, ' ').replace(/\s+/g, ' ').trim() : '';
                const decodedAlert = decodeGarbledGbk(rawAlert);
                if (decodedAlert) $.info(`[${index}] 领奖反馈: ${decodedAlert}`);

                const looksLikeAlreadyDone =
                    decodedAlert.match(/(不是进行中的任务|已经完成|今日已签到|下期再来|已领取)/) ||
                    drawHtml.match(/(不是进行中的任务|今日已签到|下期再来|ÄúÒÑ|>Ǹ)/) ||
                    (rawAlert.includes('\ufffd') && rawAlert.length >= 6 && rawAlert.length <= 16 && !rawAlert.includes('登录') && !rawAlert.includes('403'));

                if (drawRes.statusCode === 403 || drawHtml.includes('403 Forbidden')) {
                    status = '失败';
                    msg = '领奖接口触发 403 限制';
                } else if (drawHtml.match(/(您需要先登录|ÏÈµÇÂ¼|Ҫȵ¼)/)) {
                    status = '失败';
                    msg = 'Cookie 已失效';
                } else if (
                    decodedAlert.match(/(恭喜|完成|奖励|成功)/) ||
                    drawHtml.match(/(恭喜您|任务已完成|ÒÑÍê³É)/)
                ) {
                    status = '成功';
                    msg = decodedAlert ? `签到成功 (${decodedAlert})` : '签到成功 🎉';
                } else if (looksLikeAlreadyDone) {
                    status = '成功';
                    msg = decodedAlert && !decodedAlert.includes('\ufffd') ? `今日已签到 (${decodedAlert})` : '今日已签到';
                } else {
                    status = '失败';
                    msg = decodedAlert || '未获取到明确签到结果，可能触发风控';
                }
            }
        }

        // 4. 查询资产信息（吾爱币 / 积分 / 用户组）
        const assets = await fetchUserAssets();
        $.info(`[${index}] 资产总览: 吾爱币=${assets.cb}, 积分=${assets.credit}, 用户组=${assets.group}`);

        return {
            index,
            user: username,
            status,
            msg,
            cb: assets.cb,
            credit: assets.credit,
            group: assets.group
        };
    } catch (e) {
        $.logErr(e);
        return {
            index,
            user: username,
            status: '失败',
            msg: `执行异常: ${e.message || e}`,
            cb: '未知',
            credit: '未知',
            group: '未知'
        };
    }
}

function buildReportText(results, mask = false) {
    const divider = '────────────';
    const lines = [
        '🔔【52Pojie 每日签到】',
        divider
    ];
    results.forEach((r, idx) => {
        if (idx > 0) lines.push(divider);
        const group = (!r.group || r.group === '未知') ? '会员' : r.group;
        let statusText = '';
        if (r.status === '成功') {
            statusText = (r.msg.includes('已签到') || r.msg.includes('已打卡')) ? '已签到 ✅' : `${r.msg} ✅`;
        } else {
            statusText = `签到失败 ❌ (${r.msg})`;
        }
        const displayUser = mask ? maskUsername(r.user) : r.user;
        lines.push(`👤 账号：${displayUser}【${group}】`);
        lines.push(`🎉 状态：${statusText}`);
        lines.push(`💰 吾爱币：${r.cb || '未知'}（积分：${r.credit || '未知'}）`);
    });
    lines.push(divider);
    lines.push(`⏰ ${$.time('yyyy-MM-dd HH:mm:ss')}`);
    return lines.join('\n');
}

async function sendNotification(title, subtitle, content) {
    if ($.isNode()) {
        const text = subtitle ? `${subtitle}\n${content}` : content;
        $.log('==============📣系统通知📣==============', title, text);
        try {
            if (notify && typeof notify.sendNotify === 'function') {
                await notify.sendNotify(title, text);
            } else if (notify && typeof notify.send === 'function') {
                await notify.send(title, text);
            } else {
                $.warn('未找到 sendNotify/notify 推送函数，跳过外部推送');
            }
        } catch (e) {
            $.warn(`消息推送失败: ${e.message || e}`);
        }
    } else {
        await $.msg(title, subtitle, content);
    }
}

(async () => {
    if ($.isRequest()) {
        await saveCookieFromRequest();
        return;
    }

    if (!rawCookieEnv || !rawCookieEnv.trim()) {
        await sendNotification($.name, '', '未填写/未获取 Cookie！请设置 WUAI_COOKIE');
        return;
    }

    const accountList = rawCookieEnv
        .split(/[\r\n]+|@@|&/)
        .map(s => s.trim())
        .filter(s => s && !s.startsWith('#'));

    if (!accountList.length) {
        await sendNotification($.name, '', 'Cookie 格式无效，未解析到有效账号！');
        return;
    }

    $.info(`共检测到 ${accountList.length} 个账号待处理。`);
    const results = [];
    for (let i = 0; i < accountList.length; i++) {
        const res = await checkInSingleAccount(i + 1, accountList[i]);
        results.push(res);
        if (i < accountList.length - 1) {
            await randDelay(2.0, 4.5);
        }
    }

    const okCount = results.filter(r => r.status === '成功').length;
    const title = `${$.name}签到: 成功${okCount}/共${results.length}`;
    const reportBody = buildReportText(results, false);

    await sendNotification(title, '', reportBody);
})().catch(e => {
    $.logErr(e);
}).finally(() => {
    $.done({});
});

function Env(t, e) {
  class s {
    constructor(t) {
      this.env = t;
    }
    send(t, e = "GET") {
      t = "string" == typeof t ? { url: t } : t;
      let s = this.get;
      "POST" === e && (s = this.post);
      const i = new Promise((e, i) => {
        s.call(this, t, (t, s, o) => {
          t ? i(t) : e(s);
        });
      });
      return t.timeout ? ((t, e = 1000) => Promise.race([t, new Promise((t, s) => {
        setTimeout(() => { s(new Error("请求超时")); }, e);
      })]))(i, t.timeout) : i;
    }
    get(t) { return this.send.call(this.env, t); }
    post(t) { return this.send.call(this.env, t, "POST"); }
  }
  return new class {
    constructor(t, e) {
      this.logLevels = { debug: 0, info: 1, warn: 2, error: 3 };
      this.logLevelPrefixs = { debug: "[DEBUG] ", info: "[INFO] ", warn: "[WARN] ", error: "[ERROR] " };
      this.logLevel = "info";
      this.name = t;
      this.http = new s(this);
      this.data = null;
      this.dataFile = "box.dat";
      this.logs = [];
      this.isMute = !1;
      this.isNeedRewrite = !1;
      this.logSeparator = "\n";
      this.encoding = "utf-8";
      this.startTime = new Date().getTime();
      Object.assign(this, e);
      this.log("", `🔔${this.name}, 开始!`);
    }
    getEnv() {
      return "undefined" != typeof $environment && $environment["surge-version"] ? "Surge" : "undefined" != typeof $environment && $environment["stash-version"] ? "Stash" : "undefined" != typeof module && module.exports ? "Node.js" : "undefined" != typeof $task ? "Quantumult X" : "undefined" != typeof $loon ? "Loon" : "undefined" != typeof $rocket ? "Shadowrocket" : void 0;
    }
    isNode() { return "Node.js" === this.getEnv(); }
    isQuanX() { return "Quantumult X" === this.getEnv(); }
    isSurge() { return "Surge" === this.getEnv(); }
    isLoon() { return "Loon" === this.getEnv(); }
    isShadowrocket() { return "Shadowrocket" === this.getEnv(); }
    isStash() { return "Stash" === this.getEnv(); }
    toObj(t, e = null) { try { return JSON.parse(t); } catch { return e; } }
    toStr(t, e = null, ...s) { try { return JSON.stringify(t, ...s); } catch { return e; } }
    getjson(t, e) {
      let s = e;
      if (this.getdata(t)) try { s = JSON.parse(this.getdata(t)); } catch {}
      return s;
    }
    setjson(t, e) { try { return this.setdata(JSON.stringify(t), e); } catch { return !1; } }
    lodash_get(t, e, s) {
      const i = e.replace(/\[(\d+)\]/g, ".$1").split(".");
      let o = t;
      for (const t of i) if (o = Object(o)[t], void 0 === o) return s;
      return o;
    }
    lodash_set(t, e, s) {
      return Object(t) !== t || (Array.isArray(e) || (e = e.toString().match(/[^.[\]]+/g) || []), e.slice(0, -1).reduce((t, s, i) => Object(t[s]) === t[s] ? t[s] : t[s] = Math.abs(e[i + 1]) >> 0 == +e[i + 1] ? [] : {}, t)[e[e.length - 1]] = s), t;
    }
    getdata(t) {
      let e = this.getval(t);
      if (/^@/.test(t)) {
        const [, s, i] = /^@(.*?)\.(.*?)$/.exec(t), o = s ? this.getval(s) : "";
        if (o) try { const t = JSON.parse(o); e = t ? this.lodash_get(t, i, "") : e; } catch (t) { e = ""; }
      }
      return e;
    }
    setdata(t, e) {
      let s = false;
      if (/^@/.test(e)) {
        const [, i, o] = /^@(.*?)\.(.*?)$/.exec(e), r = this.getval(i), a = i ? "null" === r ? null : r || "{}" : "{}";
        try {
          const e = JSON.parse(a);
          this.lodash_set(e, o, t);
          s = this.setval(JSON.stringify(e), i);
        } catch (e) {
          const r = {};
          this.lodash_set(r, o, t);
          s = this.setval(JSON.stringify(r), i);
        }
      } else s = this.setval(t, e);
      return s;
    }
    loaddata() {
      if (!this.isNode()) return {};
      this.fs = this.fs ? this.fs : require("fs");
      this.path = this.path ? this.path : require("path");
      const t = this.path.resolve(this.dataFile), e = this.path.resolve(process.cwd(), this.dataFile);
      const s = this.fs.existsSync(t), i = !s && this.fs.existsSync(e);
      if (!s && !i) return {};
      try { return JSON.parse(this.fs.readFileSync(s ? t : e)); } catch (t) { return {}; }
    }
    writedata() {
      if (this.isNode()) {
        this.fs = this.fs ? this.fs : require("fs");
        this.path = this.path ? this.path : require("path");
        const t = this.path.resolve(this.dataFile), e = this.path.resolve(process.cwd(), this.dataFile);
        const s = this.fs.existsSync(t), o = JSON.stringify(this.data);
        this.fs.writeFileSync(s ? t : e, o);
      }
    }
    getval(t) {
      switch (this.getEnv()) {
        case "Surge": case "Loon": case "Stash": case "Shadowrocket": return $persistentStore.read(t);
        case "Quantumult X": return $prefs.valueForKey(t);
        case "Node.js": return this.data = this.loaddata(), this.data[t];
        default: return this.data && this.data[t] || null;
      }
    }
    setval(t, e) {
      switch (this.getEnv()) {
        case "Surge": case "Loon": case "Stash": case "Shadowrocket": return $persistentStore.write(t, e);
        case "Quantumult X": return $prefs.setValueForKey(t, e);
        case "Node.js": return this.data = this.loaddata(), this.data[e] = t, this.writedata(), !0;
        default: return this.data && this.data[e] || null;
      }
    }
    initGotEnv(t) {
      this.got = this.got ? this.got : require("got");
      this.cktough = this.cktough ? this.cktough : require("tough-cookie");
      this.ckjar = this.ckjar ? this.ckjar : new this.cktough.CookieJar();
      t && (t.headers = t.headers ? t.headers : {}, void 0 === t.headers.cookie && void 0 === t.headers.Cookie && void 0 === t.cookieJar && (t.cookieJar = this.ckjar));
    }
    get(t, e = () => {}) {
      switch (t.headers && (delete t.headers["Content-Type"], delete t.headers["Content-Length"], delete t.headers["content-type"], delete t.headers["content-length"]), t.params && (t.url += "?" + this.queryStr(t.params)), void 0 === t.followRedirect || t.followRedirect || ((this.isSurge() || this.isLoon()) && (t["auto-redirect"] = !1), this.isQuanX() && (t.opts ? t.opts.redirection = !1 : t.opts = { redirection: !1 })), this.getEnv()) {
        case "Surge": case "Loon": case "Stash": case "Shadowrocket": default:
          this.isSurge() && this.isNeedRewrite && (t.headers = t.headers || {}, Object.assign(t.headers, { "X-Surge-Skip-Scripting": !1 })), $httpClient.get(t, (t, s, i) => {
            !t && s && (s.body = i, s.statusCode = s.status ? s.status : s.statusCode, s.status = s.statusCode);
            e(t, s, i);
          });
          break;
        case "Quantumult X":
          this.isNeedRewrite && (t.opts = t.opts || {}, Object.assign(t.opts, { hints: !1 })), $task.fetch(t).then(t => {
            const { statusCode: s, statusCode: i, headers: o, body: r, bodyBytes: a } = t;
            e(null, { status: s, statusCode: i, headers: o, body: r, bodyBytes: a }, r, a);
          }, t => e(t && t.error || "UndefinedError"));
          break;
        case "Node.js":
          let s = require("iconv-lite");
          this.initGotEnv(t), this.got(t).on("redirect", (t, e) => {
            try {
              if (t.headers["set-cookie"]) {
                const s = t.headers["set-cookie"].map(this.cktough.Cookie.parse).toString();
                s && this.ckjar.setCookieSync(s, null);
                e.cookieJar = this.ckjar;
              }
            } catch (t) { this.logErr(t); }
          }).then(t => {
            const { statusCode: i, statusCode: o, headers: r, rawBody: a } = t, n = s.decode(a, this.encoding);
            e(null, { status: i, statusCode: o, headers: r, rawBody: a, body: n }, n);
          }, t => {
            const { message: i, response: o } = t;
            e(i, o, o && s.decode(o.rawBody, this.encoding));
          });
          break;
      }
    }
    post(t, e = () => {}) {
      const s = t.method ? t.method.toLocaleLowerCase() : "post";
      switch (t.body && t.headers && !t.headers["Content-Type"] && !t.headers["content-type"] && (t.headers["content-type"] = "application/x-www-form-urlencoded"), t.headers && (delete t.headers["Content-Length"], delete t.headers["content-length"]), void 0 === t.followRedirect || t.followRedirect || ((this.isSurge() || this.isLoon()) && (t["auto-redirect"] = !1), this.isQuanX() && (t.opts ? t.opts.redirection = !1 : t.opts = { redirection: !1 })), this.getEnv()) {
        case "Surge": case "Loon": case "Stash": case "Shadowrocket": default:
          this.isSurge() && this.isNeedRewrite && (t.headers = t.headers || {}, Object.assign(t.headers, { "X-Surge-Skip-Scripting": !1 })), $httpClient[s](t, (t, s, i) => {
            !t && s && (s.body = i, s.statusCode = s.status ? s.status : s.statusCode, s.status = s.statusCode);
            e(t, s, i);
          });
          break;
        case "Quantumult X":
          t.method = s, this.isNeedRewrite && (t.opts = t.opts || {}, Object.assign(t.opts, { hints: !1 })), $task.fetch(t).then(t => {
            const { statusCode: s, statusCode: i, headers: o, body: r, bodyBytes: a } = t;
            e(null, { status: s, statusCode: i, headers: o, body: r, bodyBytes: a }, r, a);
          }, t => e(t && t.error || "UndefinedError"));
          break;
        case "Node.js":
          let i = require("iconv-lite");
          this.initGotEnv(t);
          const { url: o, ...r } = t;
          this.got[s](o, r).then(t => {
            const { statusCode: s, statusCode: o, headers: r, rawBody: a } = t, n = i.decode(a, this.encoding);
            e(null, { status: s, statusCode: o, headers: r, rawBody: a, body: n }, n);
          }, t => {
            const { message: s, response: o } = t;
            e(s, o, o && i.decode(o.rawBody, this.encoding));
          });
          break;
      }
    }
    time(t, e = null) {
      const s = e ? new Date(e) : new Date();
      let i = { "M+": s.getMonth() + 1, "d+": s.getDate(), "H+": s.getHours(), "m+": s.getMinutes(), "s+": s.getSeconds(), "q+": Math.floor((s.getMonth() + 3) / 3), S: s.getMilliseconds() };
      /(y+)/.test(t) && (t = t.replace(RegExp.$1, (s.getFullYear() + "").substr(4 - RegExp.$1.length)));
      for (let e in i) new RegExp("(" + e + ")").test(t) && (t = t.replace(RegExp.$1, 1 == RegExp.$1.length ? i[e] : ("00" + i[e]).substr(("" + i[e]).length)));
      return t;
    }
    queryStr(t) {
      let e = "";
      for (const s in t) {
        let i = t[s];
        null != i && "" !== i && ("object" == typeof i && (i = JSON.stringify(i)), e += `${s}=${i}&`);
      }
      return e = e.substring(0, e.length - 1), e;
    }
    msg(e = t, s = "", i = "", o = {}) {
      if (!this.isMute) switch (this.getEnv()) {
        case "Surge": case "Loon": case "Stash": case "Shadowrocket": default: $notification.post(e, s, i, o); break;
        case "Quantumult X": $notify(e, s, i, o); break;
        case "Node.js": break;
      }
      if (!this.isMuteLog) {
        let t = ["", "==============📣系统通知📣==============", e];
        s && t.push(s);
        i && t.push(i);
        console.log(t.join("\n"));
        this.logs = this.logs.concat(t);
      }
    }
    debug(...t) { this.logLevels[this.logLevel] <= this.logLevels.debug && (t.length > 0 && (this.logs = [...this.logs, ...t]), console.log(`${this.logLevelPrefixs.debug}${t.map(t => t ?? String(t)).join(this.logSeparator)}`)); }
    info(...t) { this.logLevels[this.logLevel] <= this.logLevels.info && (t.length > 0 && (this.logs = [...this.logs, ...t]), console.log(`${this.logLevelPrefixs.info}${t.map(t => t ?? String(t)).join(this.logSeparator)}`)); }
    warn(...t) { this.logLevels[this.logLevel] <= this.logLevels.warn && (t.length > 0 && (this.logs = [...this.logs, ...t]), console.log(`${this.logLevelPrefixs.warn}${t.map(t => t ?? String(t)).join(this.logSeparator)}`)); }
    error(...t) { this.logLevels[this.logLevel] <= this.logLevels.error && (t.length > 0 && (this.logs = [...this.logs, ...t]), console.log(`${this.logLevelPrefixs.error}${t.map(t => t ?? String(t)).join(this.logSeparator)}`)); }
    log(...t) { t.length > 0 && (this.logs = [...this.logs, ...t]); console.log(t.map(t => t ?? String(t)).join(this.logSeparator)); }
    logErr(t, e) {
      this.log("", `❗️${this.name}, 错误!`, e, void 0 !== t.message ? t.message : t, t.stack);
    }
    wait(t) { return new Promise(e => setTimeout(e, t)); }
    done(t = {}) {
      const e = (new Date().getTime() - this.startTime) / 1000;
      switch (this.log("", `🔔${this.name}, 结束! 🕛 ${e} 秒`), this.log(), this.getEnv()) {
        case "Surge": case "Loon": case "Stash": case "Shadowrocket": case "Quantumult X": default: $done(t); break;
        case "Node.js": process.exit(0);
      }
    }
  }(t, e);
}
