#!/usr/bin/env python3
# coding: utf-8
'''
项目名称: AKA-Cigma / QLscripts
Author: AKA-Cigma
功能：唐久便利自动签到
抓手机端小程序签到请求头里面的authorization#accept-serial#User-Agent填到环境变量'tjblck'里，多账号&连接
Date: 2024/09/06
cron: 4 0 * * *
new Env('唐久便利');
'''
import requests
import os
import json
try:
    from notify import send
except:
    pass

accounts = os.getenv('tjblck')

if accounts is None:
    print('未检测到tjblck')
    exit(1)

accounts_list = accounts.split('&')
print(f"获取到 {len(accounts_list)} 个账号\n")

urls = ["https://api.xiantjbl.com/prod-api/user/score/userSignDay",
    "https://api.xiantjbl.com/prod-api/user/score/queryUserSignList?signMonth\u003d",
    "https://api.xiantjbl.com/prod-api/user/score/queryUserScoreItem",
]

headers = {
    "Host": "api.xiantjbl.com",
    "Connection": "keep-alive",
    "authorization": "",
    "charset": "utf-8",
    "accept-language": "zh",
    "User-Agent": "",
    "content-type": "application/json",
    "Accept-Encoding": "gzip,compress,br,deflate",
    "accept-serial": ""
  }

result = []

def request_json(url, headers):
    response = requests.get(url, headers=headers)

    try:
        raw_response = response.content.decode('utf-8')
        data = json.loads(raw_response)
        return data
    except json.JSONDecodeError:
        print("无法解析为JSON格式：\n")
        print(raw_response)
        return None
    except Exception as e:
        print("请求出错：\n")
        print(e)
        return None


success_count = 0
for i, account in enumerate(accounts_list, start=1):
    print(f"=======开始执行账号{i}=======\n")
    params_list = account.split('#')
    if len(params_list) != 3:
        result.append(f"账号 [{i}]\n结果: 参数数量错误，已跳过\n----------------")
        continue

    headers['authorization'] = params_list[0]
    headers['accept-serial'] = params_list[1]
    headers['User-Agent'] = params_list[2]

    status = "签到失败"
    msg = ""
    detail = "未知"
    score = "未知"
    nick = "未知"

    data = request_json(urls[0], headers=headers)
    if data and data.get('msg') == "操作成功":
        status = "签到成功"
        success_count += 1
    else:
        msg = f"签到接口返回: {data}"

    data = request_json(urls[1], headers=headers)
    if data and data.get('msg') == "操作成功":
        detail = f"本月签到 {data['data']['numCount']} 次，共获得积分 {data['data']['scoreCount']}"
    else:
        detail = f"查询签到详情失败: {data}"

    data = request_json(urls[2], headers=headers)
    if data and data.get('msg') == "操作成功":
        score = data['data']['totalScore']
        nick = data['data']['nickName']
    else:
        score = f"查询失败: {data}"

    lines = [f"账号 [{i}]", f"结果: {status}"]
    if msg:
        lines.append(f"提示: {msg}")
    lines.append(f"详情: {detail}")
    lines.append(f"余额: 总积分 {score} | 昵称: {nick}")
    lines.append("----------------")
    result.append("\n".join(lines))

try:
    send(f"唐久便利签到: 成功{success_count}/共{len(accounts_list)}", "\n".join(result))
except Exception as e:
    print(f"消息推送失败：{e}！\n{result}\n")
