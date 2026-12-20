#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
NasDSH UPK 免 UI 安装/升级（在 UGOS Pro NAS 本机运行）。

逆向自 UGOS Pro appmgr 前端（com.ugreen.appmgr www/assets/*.js），
2026-12-20 在 DXP4800 全流程实测通过：
  0. 鉴权: 新版 UGOS 弃用 ?token= 查询参数，改 **header 三件套**
     X-Ugreen-Token / Client-Id / X-Ugreen-Security-Key（浏览器登录后从
     页面 XHR 抓取；token 为轮换令牌，窗口期内可复用，几分钟内有效）。
     写成 JSON 文件用 --auth-json 传入。
  1. 分片上传:  POST /ugreen/v1/app/info/upload   multipart: file/chunks/chunk
     - 最后一片响应 data.appId 确认包已解析登记（登记仅存内存，app_serv
       重启即失效——上传与安装须同一服务生命周期内完成）
  2. 手动安装:  POST /ugreen/v1/app/inst/manual
     {"id": <appId>, "as_default": false,
      "parameters": [{"key": "PATH", "value": "/volume1"}], "version": 1}
     ⚠️ 不要带 installPath：服务端按上传缓存定位包，传了文件路径任务会
     被静默吞掉（200 但无任何动作）。
  3. 其他可用端点: GET /app/states（安装任务状态，含历史失败记录）、
     POST /app/install/cancel {"ids":[...]}、POST /app/install {"ids":[...]}。

用法（NAS 上）:
  python3 ugos_install.py <upk绝对路径> --auth-json auth.json [--param KEY=VALUE]...

auth.json 获取：Playwright 无头登录 UGOS 网页（https://<NAS_IP>）→
  页面挂 setRequestHeader 钩子 → 点应用中心触发带 token 请求 → 抓三件套。
"""
import argparse
import json
import os
import sys
import time
import urllib.parse
import urllib.request

BASE = "http://127.0.0.1:9999/ugreen/v1"
CHUNK = 8 * 1024 * 1024
APP_ID = "com.personal.firewell.nasdsh"

# ── 鉴权（2026-12-20 实测：新版 UGOS 弃用 ?token= 查询参数，改 header 三件套；
#    token 为轮换令牌，浏览器登录会话内有效、窗口期内可复用于多个请求）──
AUTH = {"X-Ugreen-Token": "", "Client-Id": "", "X-Ugreen-Security-Key": ""}


def load_auth(path):
    global AUTH
    with open(path) as f:
        a = json.load(f)
    for k in AUTH:
        AUTH[k] = a.get(k, "")


def req(path, data=None, headers=None, token="", timeout=300, method="POST"):
    url = BASE + path
    h = dict(AUTH)
    h.update(headers or {})
    r = urllib.request.Request(url, data=data, method=method, headers=h)
    with urllib.request.urlopen(r, timeout=timeout) as resp:
        return json.loads(resp.read().decode())


def upload(upk, token=""):
    size = os.path.getsize(upk)
    chunks = (size + CHUNK - 1) // CHUNK
    name = os.path.basename(upk)
    print("上传 %s（%d 分片）" % (name, chunks))
    boundary = uuid_hex()
    last = None
    with open(upk, "rb") as f:
        for i in range(chunks):
            data = f.read(CHUNK)
            body = ("--%s\r\n" % boundary).encode()
            body += ('Content-Disposition: form-data; name="file"; filename="%s"\r\n'
                     % name).encode()
            body += b"Content-Type: application/octet-stream\r\n\r\n" + data + b"\r\n"
            for k, v in (("chunks", str(chunks)), ("chunk", str(i))):
                body += ("--%s\r\n" % boundary).encode()
                body += ('Content-Disposition: form-data; name="%s"\r\n\r\n%s\r\n'
                         % (k, v)).encode()
            body += ("--%s--\r\n" % boundary).encode()
            last = req("/app/info/upload", body,
                       {"Content-Type": "multipart/form-data; boundary=%s" % boundary})
            if last.get("code") not in (0, 200, None):
                sys.exit("上传失败: " + json.dumps(last, ensure_ascii=False))
    info = (last or {}).get("data", {})
    print("上传完成: appId=%s version=%s" % (info.get("appId"), info.get("version", {}).get("version")))
    return info


def uuid_hex():
    import uuid
    return uuid.uuid4().hex


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("upk")
    ap.add_argument("--auth-json", default=os.environ.get("UGNAS_AUTH", ""),
                    help="header 三件套 JSON（X-Ugreen-Token/Client-Id/X-Ugreen-Security-Key，"
                         "浏览器登录抓取，见 grab_ugos_token 流程）")
    ap.add_argument("--param", action="append", default=[],
                    help="安装参数 KEY=VALUE，可多次")
    args = ap.parse_args()
    if not args.auth_json:
        sys.exit("需要 --auth-json 或 UGNAS_AUTH（header 三件套 JSON，见文件头注释）")
    load_auth(args.auth_json)

    info = upload(args.upk)

    parameters = []
    keys = set()
    for kv in args.param:
        k, _, v = kv.partition("=")
        parameters.append({"key": k, "value": v})
        keys.add(k)
    # 默认参数：数据目录（SSD 优先；可用 --param DATA_PATH=... 覆盖）
    if "DATA_PATH" not in keys:
        parameters.append({"key": "DATA_PATH", "value": "/volume2/docker/nasdsh"})
    if "PATH" not in keys:
        parameters.append({"key": "PATH", "value": "/volume1"})

    # ⚠️ 不要传 installPath：服务端按上传缓存定位包，带了反而任务静默死亡
    payload = {
        "id": info.get("appId", APP_ID),
        "as_default": False,
        "parameters": parameters,
        "version": 1,
    }
    r = req("/app/inst/manual", json.dumps(payload).encode(),
            {"Content-Type": "application/json"})
    print("安装请求:", json.dumps(r, ensure_ascii=False)[:200])
    if r.get("code") not in (0, 200, None):
        sys.exit(1)
    print("已受理。容器就绪后访问 http://<NAS>:12704（约 1-3 分钟）")


if __name__ == "__main__":
    main()
