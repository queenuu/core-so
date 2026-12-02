#!/usr/bin/env python3
"""core-so-paas — Python 版通用 PaaS 入口（纯标准库）。

一个 $PORT 同时提供：
  GET /            静态首页（返回 web/index.html）
  GET /health      健康检查：200 + 当前语言、ENGINE、.so Status()
  GET /sub?key=    订阅链接：VLESS+WS / Trojan+WS / VLESS+XHTTP（适配 PaaS 自动 HTTPS）

  路径                    协议              转发到
  /vless（WS_PATH 可改）  VLESS + WS        127.0.0.1:18080
  /trojan                 Trojan + WS       127.0.0.1:18081
  /xhttp（仅 xray）       VLESS + XHTTP     127.0.0.1:18082（HTTP/流式原样转发）

环境变量见 README.md。
"""
import asyncio
import ctypes
import hmac
import json
import os
import platform
import secrets
import signal
import sys
import time
import urllib.parse
import uuid as uuidlib

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
DIST = os.path.join(ROOT, "dist")
INDEX = os.path.join(ROOT, "web", "index.html")

BACKEND_HOST = "127.0.0.1"
VLESS_PORT = 18080
TROJAN_PORT = 18081
XHTTP_PORT = 18082
MAX_HEADER = 64 * 1024
STARTED_AT = time.time()


# ---------------------------------------------------------------- 环境变量

def env(name, default=None):
    value = os.environ.get(name)
    if value is None or value.strip() == "":
        return default
    return value.strip()


def normalize_path(value, fallback):
    value = env(value) or fallback
    if not value.startswith("/"):
        value = "/" + value
    return value.rstrip("/") or "/"


def load_settings():
    # ENGINE 优先，CORE_ENGINE / CORE 作为旧名继续兼容；值 s=singbox、x=xray
    engine = (env("ENGINE") or env("CORE_ENGINE") or env("CORE", "s") or "s").lower()
    if engine in ("s", "sing-box", "sing_box", "sb"):
        engine = "singbox"
    elif engine == "x":
        engine = "xray"
    if engine not in ("singbox", "xray"):
        sys.exit("[core-so-paas] ENGINE 只能是 s 或 x，收到: %r" % engine)

    port_text = env("PORT", "8080")
    try:
        port = int(port_text)
    except ValueError:
        sys.exit("[core-so-paas] PORT 不是数字: %r" % port_text)

    # VLESS 路径：VLESS_PATH 优先，WS_PATH 为旧名
    vless_path = normalize_path("VLESS_PATH", env("WS_PATH", "/vless"))
    trojan_path = normalize_path("TROJAN_PATH", "/trojan")
    xhttp_path = normalize_path("XHTTP_PATH", "/xhttp")

    uuid = env("UUID")
    generated_uuid = False
    if not uuid:
        uuid = str(uuidlib.uuid4())
        generated_uuid = True
    else:
        try:
            uuidlib.UUID(uuid)
        except ValueError:
            sys.exit("[core-so-paas] UUID 不是合法 UUID: %r" % uuid)

    trojan_password = env("TROJAN_PASSWORD") or uuid

    sub_key = env("KEY") or env("SUB_KEY")
    generated_key = False
    if not sub_key:
        sub_key = secrets.token_urlsafe(24)
        generated_key = True

    return {
        "engine": engine,
        "port": port,
        "vless_path": vless_path,
        "trojan_path": trojan_path,
        "xhttp_path": xhttp_path,
        "uuid": uuid,
        "trojan_password": trojan_password,
        "sub_key": sub_key,
        "generated_uuid": generated_uuid,
        "generated_key": generated_key,
        "xhttp_enabled": engine == "xray",
    }


# ---------------------------------------------------------------- 动态库

def arch_suffix():
    machine = platform.machine().lower()
    if machine in ("x86_64", "amd64"):
        return "amd64"
    if machine in ("aarch64", "arm64"):
        return "arm64"
    sys.exit("[core-so-paas] 不支持的架构: %s" % machine)


class Core:
    """libsingbox / libxray 的 ctypes 封装，接口与 libcore.h 一致。"""

    def __init__(self, engine):
        path = os.path.join(DIST, "lib%s-linux-%s.so" % (engine, arch_suffix()))
        if not os.path.exists(path):
            sys.exit("[core-so-paas] 找不到动态库: %s" % path)
        self.engine = engine
        self.path = path
        self.lib = ctypes.CDLL(path)
        for name in ("Version", "Stop", "Status"):
            getattr(self.lib, name).restype = ctypes.c_void_p
            getattr(self.lib, name).argtypes = []
        self.lib.Start.restype = ctypes.c_void_p
        self.lib.Start.argtypes = [ctypes.c_char_p]
        self.lib.FreeString.restype = None
        self.lib.FreeString.argtypes = [ctypes.c_void_p]

    def _call(self, name, *args):
        ptr = getattr(self.lib, name)(*args)
        if not ptr:
            return {"ok": False, "error": "null pointer returned"}
        try:
            return json.loads(ctypes.string_at(ptr).decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError) as exc:
            return {"ok": False, "error": "bad response: %s" % exc}
        finally:
            self.lib.FreeString(ptr)

    def version(self):
        return self._call("Version")

    def start(self, config):
        return self._call("Start", json.dumps(config).encode("utf-8"))

    def status(self):
        return self._call("Status")

    def stop(self):
        return self._call("Stop")


# ---------------------------------------------------------------- 内核配置

def singbox_config(settings):
    """sing-box：VLESS+WS 与 Trojan+WS 两个入站（TLS 由 PaaS 终止）。"""
    return {
        "log": {"level": "info", "timestamp": True},
        "inbounds": [
            {
                "type": "vless",
                "tag": "vless-in",
                "listen": BACKEND_HOST,
                "listen_port": VLESS_PORT,
                "users": [{"uuid": settings["uuid"]}],
                "transport": {"type": "ws", "path": settings["vless_path"]},
            },
            {
                "type": "trojan",
                "tag": "trojan-in",
                "listen": BACKEND_HOST,
                "listen_port": TROJAN_PORT,
                "users": [{"password": settings["trojan_password"]}],
                "transport": {"type": "ws", "path": settings["trojan_path"]},
                "tls": {"enabled": False},
            },
        ],
        "outbounds": [{"type": "direct", "tag": "direct"}],
    }


def xray_config(settings):
    """xray：VLESS+WS、Trojan+WS、VLESS+XHTTP（packet-up）三个入站。"""
    return {
        "log": {"loglevel": "warning"},
        "inbounds": [
            {
                "tag": "vless-ws",
                "listen": BACKEND_HOST,
                "port": VLESS_PORT,
                "protocol": "vless",
                "settings": {"clients": [{"id": settings["uuid"]}], "decryption": "none"},
                "streamSettings": {
                    "network": "ws",
                    "wsSettings": {"path": settings["vless_path"]},
                },
            },
            {
                "tag": "trojan-ws",
                "listen": BACKEND_HOST,
                "port": TROJAN_PORT,
                "protocol": "trojan",
                "settings": {"clients": [{"password": settings["trojan_password"]}]},
                "streamSettings": {
                    "network": "ws",
                    "wsSettings": {"path": settings["trojan_path"]},
                },
            },
            {
                "tag": "vless-xhttp",
                "listen": BACKEND_HOST,
                "port": XHTTP_PORT,
                "protocol": "vless",
                "settings": {"clients": [{"id": settings["uuid"], "flow": ""}],
                             "decryption": "none"},
                "streamSettings": {
                    "network": "xhttp",
                    "security": "none",
                    "xhttpSettings": {"host": "", "path": settings["xhttp_path"],
                                      "mode": "packet-up"},
                },
                "sniffing": {"enabled": False},
            },
        ],
        "outbounds": [{"protocol": "freedom", "tag": "direct"}],
    }


def build_config(settings):
    if settings["engine"] == "xray":
        return xray_config(settings)
    return singbox_config(settings)


# ---------------------------------------------------------------- 订阅链接

LOOPBACK = ("localhost", "127.0.0.1", "::1", "[::1]")


def split_host(value):
    """把 Host 头拆成 (hostname, port_text)。"""
    value = (value or "").strip()
    if value.startswith("["):
        end = value.find("]")
        if end != -1:
            host = value[1:end]
            rest = value[end + 1:]
            port = rest[1:] if rest.startswith(":") else ""
            return host, port
    if value.count(":") == 1:
        host, port = value.split(":", 1)
        return host, port
    return value, ""


def sub_links(settings, headers):
    """返回订阅内容：每行一条节点链接。nonlocal 的 host 决定 TLS/端口。"""
    host_header = headers.get("host", "")
    host, port_text = split_host(host_header)
    if not host:
        host = "127.0.0.1"
        port_text = str(settings["port"])
    local = host.lower() in LOOPBACK or host.lower().startswith("127.")
    port = port_text or str(settings["port"])
    qhost = urllib.parse.quote(host, safe="")
    tag = "core-so-paas-%s" % settings["engine"]

    def endpoint():
        if local:
            return "%s:%s" % (host, port), "security=none"
        return "%s:443" % host, "security=tls&sni=%s&alpn=http%%2F1.1&fp=chrome" % qhost

    links = []

    addr, sec = endpoint()
    links.append("vless://%s@%s?encryption=none&%s&type=ws&host=%s&path=%s#%s" % (
        settings["uuid"], addr, sec, qhost,
        urllib.parse.quote(settings["vless_path"], safe=""),
        urllib.parse.quote("%s-vless-ws" % tag, safe="")))

    addr, sec = endpoint()
    links.append("trojan://%s@%s?%s&type=ws&host=%s&path=%s#%s" % (
        urllib.parse.quote(settings["trojan_password"], safe=""), addr, sec, qhost,
        urllib.parse.quote(settings["trojan_path"], safe=""),
        urllib.parse.quote("%s-trojan-ws" % tag, safe="")))

    if settings["xhttp_enabled"]:
        addr, sec = endpoint()
        links.append(
            "vless://%s@%s?encryption=none&%s&type=xhttp&host=%s&path=%s&mode=packet-up#%s"
            % (settings["uuid"], addr, sec, qhost,
               urllib.parse.quote(settings["xhttp_path"], safe=""),
               urllib.parse.quote("%s-vless-xhttp" % tag, safe="")))

    return links


# ---------------------------------------------------------------- HTTP

REASONS = {
    200: "OK",
    400: "Bad Request",
    401: "Unauthorized",
    404: "Not Found",
    405: "Method Not Allowed",
    501: "Not Implemented",
    502: "Bad Gateway",
    503: "Service Unavailable",
}


def response_bytes(status, body, content_type="application/json; charset=utf-8",
                   head_only=False):
    if isinstance(body, str):
        body = body.encode("utf-8")
    head = [
        "HTTP/1.1 %d %s" % (status, REASONS.get(status, "OK")),
        "Content-Type: %s" % content_type,
        "Content-Length: %d" % len(body),
        "Connection: close",
        "Server: core-so-paas",
        "",
        "",
    ]
    head_bytes = "\r\n".join(head).encode("latin-1")
    return head_bytes if head_only else head_bytes + body


def parse_head(raw):
    text = raw.decode("latin-1")
    lines = text.split("\r\n")
    parts = lines[0].split(" ")
    if len(parts) < 3:
        return None
    method, target, version = parts[0], parts[1], parts[2]
    headers = {}
    for line in lines[1:]:
        if not line or ":" not in line:
            continue
        key, value = line.split(":", 1)
        headers[key.strip().lower()] = value.strip()
    path, _, query = target.partition("?")
    return method.upper(), path, query, headers


def load_index():
    """读取静态首页；文件缺失时返回 None，/ 回退到健康检查 JSON。"""
    try:
        with open(INDEX, "rb") as handle:
            return handle.read()
    except OSError as exc:
        print("[core-so-paas] 警告：读取 %s 失败（%s），/ 将返回健康检查 JSON" % (
            INDEX, exc), flush=True)
        return None


async def read_head(reader):
    try:
        return await reader.readuntil(b"\r\n\r\n")
    except (asyncio.IncompleteReadError, asyncio.LimitOverrunError, ConnectionError):
        return None


async def pump(src, dst):
    try:
        while True:
            chunk = await src.read(65536)
            if not chunk:
                break
            dst.write(chunk)
            await dst.drain()
    except (ConnectionError, asyncio.IncompleteReadError, OSError):
        pass
    finally:
        try:
            dst.close()
        except OSError:
            pass


async def pipe_to_backend(reader, writer, head, backend_port):
    """把已读到的请求头 + 后续字节原样送进内核端口，再把响应原样送回客户端。

    WebSocket 升级和 XHTTP 的 GET/POST 流都走这条通道：入口只看第一段请求头
    决定去哪个内核端口，之后是纯字节转发，所以分块上传、长轮询下行都不会被截断。
    """
    try:
        back_reader, back_writer = await asyncio.open_connection(BACKEND_HOST, backend_port)
    except OSError as exc:
        writer.write(response_bytes(502, json.dumps(
            {"ok": False, "error": "core not reachable: %s" % exc})))
        await writer.drain()
        writer.close()
        return
    back_writer.write(head)
    try:
        await back_writer.drain()
    except OSError:
        writer.close()
        return
    await asyncio.gather(
        pump(reader, back_writer),
        pump(back_reader, writer),
    )
    try:
        writer.close()
        await writer.wait_closed()
    except (OSError, ConnectionError):
        pass


class App:
    def __init__(self, settings, core):
        self.settings = settings
        self.core = core
        self.index = load_index()

    def health(self):
        status = self.core.status()
        running = bool(status.get("running"))
        protocols = ["vless-ws", "trojan-ws"]
        if self.settings["xhttp_enabled"]:
            protocols.append("vless-xhttp")
        body = {
            "ok": running,
            "app_lang": "python",
            "core": self.settings["engine"],
            "protocols": protocols,
            "vless_path": self.settings["vless_path"],
            "trojan_path": self.settings["trojan_path"],
            "xhttp_path": self.settings["xhttp_path"] if self.settings["xhttp_enabled"] else None,
            "ws_path": self.settings["vless_path"],
            "uptime_seconds": int(time.time() - STARTED_AT),
            "engine": self.core.version(),
            "status": status,
        }
        code = 200 if running else 503
        return code, body

    def is_xhttp(self, path):
        prefix = self.settings["xhttp_path"]
        return path == prefix or path.startswith(prefix + "/") or path.startswith(prefix + "?")

    async def handle(self, reader, writer):
        try:
            head = await read_head(reader)
            if not head:
                writer.close()
                return
            parsed = parse_head(head)
            if parsed is None:
                writer.write(response_bytes(400, '{"ok":false,"error":"bad request"}'))
                await writer.drain()
                writer.close()
                return
            method, path, query, headers = parsed

            if headers.get("upgrade", "").lower() == "websocket":
                if path == self.settings["vless_path"]:
                    await pipe_to_backend(reader, writer, head, VLESS_PORT)
                    return
                if path == self.settings["trojan_path"]:
                    await pipe_to_backend(reader, writer, head, TROJAN_PORT)
                    return
                writer.write(response_bytes(404, '{"ok":false,"error":"unknown ws path"}'))
                await writer.drain()
                writer.close()
                return

            if self.is_xhttp(path):
                if not self.settings["xhttp_enabled"]:
                    writer.write(response_bytes(501, json.dumps({
                        "ok": False,
                        "error": "xhttp is only available with ENGINE=x"})))
                    await writer.drain()
                    writer.close()
                    return
                await pipe_to_backend(reader, writer, head, XHTTP_PORT)
                return

            if method in ("GET", "HEAD") and path == "/" and self.index is not None:
                writer.write(response_bytes(
                    200, self.index, "text/html; charset=utf-8",
                    head_only=method == "HEAD"))
                await writer.drain()
                writer.close()
                return

            if method in ("GET", "HEAD") and path in ("/", "/health"):
                code, body = self.health()
                writer.write(response_bytes(code, json.dumps(body, ensure_ascii=False)))
                await writer.drain()
                writer.close()
                return

            if method == "GET" and path == "/sub":
                params = urllib.parse.parse_qs(query)
                key = (params.get("key") or [""])[0]
                if not hmac.compare_digest(key, self.settings["sub_key"]):
                    writer.write(response_bytes(401, '{"ok":false,"error":"bad key"}'))
                    await writer.drain()
                    writer.close()
                    return
                links = sub_links(self.settings, headers)
                writer.write(response_bytes(
                    200, "\n".join(links) + "\n", "text/plain; charset=utf-8"))
                await writer.drain()
                writer.close()
                return

            writer.write(response_bytes(404, '{"ok":false,"error":"not found"}'))
            await writer.drain()
            writer.close()
        except (ConnectionError, OSError):
            try:
                writer.close()
            except OSError:
                pass


async def main_async(settings, core):
    app = App(settings, core)
    server = await asyncio.start_server(
        app.handle, "0.0.0.0", settings["port"], limit=MAX_HEADER, backlog=128)
    stop_event = asyncio.Event()

    def request_stop(signame):
        print("[core-so-paas] 收到 %s，正在停止内核…" % signame, flush=True)
        stop_event.set()

    loop = asyncio.get_running_loop()
    for sig in (signal.SIGINT, signal.SIGTERM):
        try:
            loop.add_signal_handler(sig, request_stop, sig.name)
        except NotImplementedError:
            pass

    print("[core-so-paas] 监听 0.0.0.0:%d | vless-ws %s -> %d | trojan-ws %s -> %d | "
          "xhttp %s | 首页=%s" % (
              settings["port"], settings["vless_path"], VLESS_PORT,
              settings["trojan_path"], TROJAN_PORT,
              (settings["xhttp_path"] + " -> %d" % XHTTP_PORT)
              if settings["xhttp_enabled"] else "关闭（需要 ENGINE=x）",
              "web/index.html" if app.index is not None else "无（回退 JSON）"), flush=True)

    async with server:
        await stop_event.wait()

    print("[core-so-paas] Stop(): %s" % json.dumps(core.stop(), ensure_ascii=False),
          flush=True)


def main():
    settings = load_settings()
    core = Core(settings["engine"])

    version = core.version()
    print("[core-so-paas] Python %s | core=%s | %s" % (
        platform.python_version(), settings["engine"], core.path), flush=True)
    print("[core-so-paas] Version(): %s" % json.dumps(version, ensure_ascii=False),
          flush=True)

    started = core.start(build_config(settings))
    print("[core-so-paas] Start(): %s" % json.dumps(started, ensure_ascii=False),
          flush=True)
    if not started.get("ok"):
        sys.exit("[core-so-paas] 内核启动失败，退出")

    if settings["generated_uuid"]:
        print("[core-so-paas] UUID（自动生成，未设置 UUID 环境变量）= %s" % settings["uuid"],
              flush=True)
    else:
        print("[core-so-paas] UUID = %s" % settings["uuid"], flush=True)
    if settings["generated_key"]:
        print("[core-so-paas] KEY（自动生成，请保管好）= %s" % settings["sub_key"],
              flush=True)
    else:
        print("[core-so-paas] KEY = %s" % settings["sub_key"], flush=True)
    print("[core-so-paas] 订阅路径 = /sub?key=<KEY>", flush=True)

    try:
        asyncio.run(main_async(settings, core))
    except KeyboardInterrupt:
        print("[core-so-paas] 收到 SIGINT，正在停止内核…", flush=True)
        print("[core-so-paas] Stop(): %s" % json.dumps(core.stop(), ensure_ascii=False),
              flush=True)


if __name__ == "__main__":
    main()
