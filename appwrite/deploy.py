#!/usr/bin/env python3
"""把 core-so-paas 的 Appwrite 适配版打包并部署到一个 Appwrite Function。

它只做四件事：
  1. 在临时目录里拼出一个可直接部署的函数包：
        main.py             ← ./main.py
        requirements.txt    ← ./requirements.txt
        index.html          ← ../web/index.html（Search Hub 首页）
        libxray-linux-<arch>.so  ← ../dist/ 里已还原的直接复制，否则从 ../dist/parts 分片拼接
  2. tar.gz 打包
  3. 分块上传（Appwrite 的 Content-Range + X-Appwrite-ID 协议）
  4. 轮询部署状态到 ready / failed，打印函数域名

所有账号信息都从环境变量读，脚本里没有任何 Key：

    export AW_ENDPOINT="https://<region>.cloud.appwrite.io/v1"
    export AW_PROJECT="<project id>"
    export AW_KEY="<API key，勾选 functions 读写>"
    export AW_FUNCTION="core-so-paas"      # 可选，默认 core-so-paas
    export AW_ARCH="amd64"                # 可选，amd64 / arm64，默认 amd64
    python3 appwrite/deploy.py

函数环境变量（在 Appwrite 后台 Function → Settings → Environment variables 里填）：
    UUID         VLESS 用户 UUID（不填则用 main.py 的默认样例 UUID）
    XHTTP_PATH   XHTTP 路径，默认 /xhttp
    XHTTP_MODE   默认 packet-up
"""

import json
import os
import shutil
import subprocess
import sys
import tarfile
import tempfile
import time
import urllib.error
import urllib.request
import uuid

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
CHUNK = 5 * 1024 * 1024


def env(name, fallback=None, required=False):
    value = os.environ.get(name, fallback)
    if required and not value:
        sys.exit("缺少环境变量 %s（见本文件顶部的说明）" % name)
    return value


ENDPOINT = env("AW_ENDPOINT", required=True).rstrip("/")
PROJECT = env("AW_PROJECT", required=True)
KEY = env("AW_KEY", required=True).strip()
FUNCTION = env("AW_FUNCTION", "core-so-paas")
ARCH = env("AW_ARCH", "amd64")
ENTRYPOINT = env("AW_ENTRYPOINT", "main.py")
SO_NAME = "libxray-linux-%s.so" % ARCH


# ---------------------------------------------------------------- 打包

def assemble_so(dest):
    """优先复制已还原的 .so；没有就从 dist/parts 的分片拼。"""
    source = os.path.join(ROOT, "dist", SO_NAME)
    if os.path.exists(source):
        shutil.copy2(source, dest)
        return os.path.getsize(dest)
    parts = sorted(
        os.path.join(ROOT, "dist", "parts", name)
        for name in os.listdir(os.path.join(ROOT, "dist", "parts"))
        if name.startswith(SO_NAME + ".")
    )
    if not parts:
        sys.exit("找不到 %s，也没有 dist/parts/%s.* 分片" % (source, SO_NAME))
    with open(dest, "wb") as out:
        for part in parts:
            with open(part, "rb") as handle:
                shutil.copyfileobj(handle, out)
    return os.path.getsize(dest)


def build_package():
    stage = tempfile.mkdtemp(prefix="core-so-paas-appwrite-")
    for name in ("main.py", "requirements.txt"):
        shutil.copy2(os.path.join(HERE, name), os.path.join(stage, name))
    index = os.path.join(ROOT, "web", "index.html")
    if os.path.exists(index):
        shutil.copy2(index, os.path.join(stage, "index.html"))
    else:
        print("警告：缺少 %s，函数将返回内置的占位首页" % index)
    so_size = assemble_so(os.path.join(stage, SO_NAME))

    tar_path = os.path.join(stage, "..", os.path.basename(stage) + ".tar.gz")
    with tarfile.open(tar_path, "w:gz") as tar:
        for name in sorted(os.listdir(stage)):
            tar.add(os.path.join(stage, name), arcname=name)
    total = os.path.getsize(tar_path)
    print("函数包：%s（.so %.1f MB，tar.gz %.1f MB）" % (
        tar_path, so_size / 1e6, total / 1e6))
    return stage, tar_path


# ---------------------------------------------------------------- Appwrite API

def multipart(fields, file_bytes):
    boundary = "----aw" + uuid.uuid4().hex
    parts = []
    for name, value in fields.items():
        parts.append(
            ("--%s\r\nContent-Disposition: form-data; name=\"%s\"\r\n\r\n%s\r\n"
             % (boundary, name, value)).encode())
    parts.append(
        ("--%s\r\nContent-Disposition: form-data; name=\"code\"; filename=\"code.tar.gz\"\r\n"
         "Content-Type: application/gzip\r\n\r\n" % boundary).encode())
    parts.append(file_bytes)
    parts.append(("\r\n--%s--\r\n" % boundary).encode())
    return b"".join(parts), "multipart/form-data; boundary=%s" % boundary


def api(method, path, body=None, headers=None):
    req = urllib.request.Request(
        ENDPOINT + path,
        data=body,
        method=method,
        headers=dict({"X-Appwrite-Project": PROJECT, "X-Appwrite-Key": KEY},
                     **(headers or {})),
    )
    try:
        with urllib.request.urlopen(req, timeout=300) as resp:
            text = resp.read().decode() or "{}"
            return resp.status, json.loads(text)
    except urllib.error.HTTPError as exc:
        return exc.code, exc.read().decode(errors="replace")[:800]


def upload(tar_path):
    size = os.path.getsize(tar_path)
    deployment_id = None
    with open(tar_path, "rb") as handle:
        start = 0
        while start < size:
            end = min(start + CHUNK, size) - 1
            handle.seek(start)
            data = handle.read(end - start + 1)
            fields = {"entrypoint": ENTRYPOINT, "activate": "true", "commands": ""}
            headers = {"Content-Range": "bytes %d-%d/%d" % (start, end, size)}
            if deployment_id:
                fields["deploymentId"] = deployment_id
                headers["X-Appwrite-ID"] = deployment_id
            body, content_type = multipart(fields, data)
            status, reply = api("POST", "/functions/%s/deployments" % FUNCTION, body,
                                dict(headers, **{"Content-Type": content_type}))
            print("  分块 %d-%d/%d -> HTTP %s" % (start, end, size, status), flush=True)
            if status not in (200, 201, 202):
                print(reply, flush=True)
                sys.exit("上传失败")
            if isinstance(reply, dict):
                deployment_id = reply.get("$id") or deployment_id
            start = end + 1
    if not deployment_id:
        sys.exit("没有拿到 deployment id")
    return deployment_id


def wait_ready(deployment_id, attempts=60):
    for _ in range(attempts):
        status, body = api("GET", "/functions/%s/deployments/%s" % (FUNCTION, deployment_id))
        state = body.get("status") if isinstance(body, dict) else body
        print("  部署状态：%s" % state, flush=True)
        if state in ("ready", "failed"):
            return state, body
        time.sleep(8)
    return "timeout", {}


def main():
    stage, tar_path = build_package()
    try:
        deployment_id = upload(tar_path)
        print("deployment: %s" % deployment_id)
        state, body = wait_ready(deployment_id)
        if state != "ready":
            sys.exit("部署未成功：%s %s" % (state, json.dumps(body)[:400]))
        _, fn = api("GET", "/functions/%s" % FUNCTION)
        domain = fn.get("domain") if isinstance(fn, dict) else None
        print("\n部署完成：%s" % FUNCTION)
        if domain:
            print("函数域名：https://%s" % domain)
            print("首页：     https://%s/" % domain)
            print("健康检查： https://%s/health" % domain)
            print("XHTTP：    /xhttp（客户端配置见 ../README.md）")
    finally:
        shutil.rmtree(stage, ignore_errors=True)
        try:
            os.remove(tar_path)
        except OSError:
            pass


if __name__ == "__main__":
    main()
