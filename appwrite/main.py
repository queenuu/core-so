"""Appwrite Function 适配：在 Appwrite Functions（python-ml-3.11）里跑 libxray，
对外只暴露一个函数域名 —— 首页是 Search Hub，其余请求原样转发给本机 XHTTP 入站，
客户端用 VLESS + XHTTP（packet-up）就能通过 Appwrite 的域名上网。

路由：
  GET|HEAD /             Search Hub 静态首页（index.html，与本文件同目录，由 deploy.py 拷入）
  GET|HEAD /health       健康检查（JSON：容器、内核版本、入站路径、运行状态）
  其它所有请求           原样转发到 127.0.0.1:<XHTTP_PORT> 的 VLESS+XHTTP 入站

不包含任何 API Key：函数域、项目 ID、密钥全部由部署时的环境变量提供（见 README.md）。
"""

import ctypes
import json
import os
import platform
import select
import socket
import threading
import time
import uuid

HERE = os.path.dirname(os.path.abspath(__file__))
LISTEN_HOST = "127.0.0.1"
LISTEN_PORT = int(os.environ.get("XHTTP_PORT", "18080"))
XHTTP_PATH = os.environ.get("XHTTP_PATH", "/xhttp")
XHTTP_MODE = os.environ.get("XHTTP_MODE", "packet-up")
XHTTP_UUID = os.environ.get("UUID") or os.environ.get(
    "XHTTP_UUID", "8f1a2c3d-4e5b-4c7d-8e9f-0a1b2c3d4e5f")
# 一次下行 GET 最多占用多久（Appwrite 执行时间上限内留点余量）
DOWNLINK_SECS = float(os.environ.get("XHTTP_DOWNLINK_SECS", "45"))
INDEX_FILE = os.environ.get("INDEX_FILE", os.path.join(HERE, "index.html"))

CONTAINER_ID = uuid.uuid4().hex

_state = {
    "lib": None,
    "call": None,
    "started": False,
    "error": None,
    "load_ms": None,
    "start_ms": None,
    "starts": 0,
    "start_result": None,
}
_lock = threading.Lock()


def libc_version():
    try:
        return os.confstr("CS_GNU_LIBC_VERSION")
    except (ValueError, OSError):
        pass
    try:
        libc = ctypes.CDLL("libc.so.6")
        libc.gnu_get_libc_version.restype = ctypes.c_char_p
        return libc.gnu_get_libc_version().decode()
    except OSError as exc:
        return "no glibc: %s" % exc


def arch_suffix():
    m = platform.machine().lower()
    if m in ("x86_64", "amd64"):
        return "amd64"
    if m in ("aarch64", "arm64"):
        return "arm64"
    return m


def load_lib(path):
    lib = ctypes.CDLL(path)
    for name in ("Version", "Stop", "Status"):
        getattr(lib, name).restype = ctypes.c_void_p
        getattr(lib, name).argtypes = []
    lib.Start.restype = ctypes.c_void_p
    lib.Start.argtypes = [ctypes.c_char_p]
    lib.FreeString.restype = None
    lib.FreeString.argtypes = [ctypes.c_void_p]

    def call(name, *args):
        ptr = getattr(lib, name)(*args)
        if not ptr:
            return {"ok": False, "error": "null pointer returned"}
        try:
            return json.loads(ctypes.string_at(ptr).decode("utf-8", "replace"))
        finally:
            lib.FreeString(ptr)

    return lib, call


def xray_config():
    return {
        "log": {"loglevel": os.environ.get("XHTTP_LOG", "info"), "timestamp": True},
        "inbounds": [
            {
                "tag": "xhttp-in",
                "listen": LISTEN_HOST,
                "port": LISTEN_PORT,
                "protocol": "vless",
                "settings": {
                    "clients": [{"id": XHTTP_UUID, "flow": ""}],
                    "decryption": "none",
                },
                "streamSettings": {
                    "network": "xhttp",
                    "security": "none",
                    "xhttpSettings": {
                        "host": "",
                        "path": XHTTP_PATH,
                        "mode": XHTTP_MODE,
                    },
                },
                "sniffing": {"enabled": False},
            }
        ],
        "outbounds": [{"tag": "direct", "protocol": "freedom", "settings": {}}],
    }


def port_open(port, timeout=0.3):
    try:
        with socket.create_connection((LISTEN_HOST, port), timeout=timeout):
            return True
    except OSError:
        return False


def ensure_engine():
    """每个容器只启动一次内核。"""
    with _lock:
        if _state["started"] and port_open(LISTEN_PORT):
            return True
        if _state["started"] and not port_open(LISTEN_PORT):
            _state["started"] = False
            _state["error"] = "listener disappeared"
        if _state["lib"] is None:
            so_name = "libxray-linux-%s.so" % arch_suffix()
            path = os.path.join(HERE, so_name)
            if not os.path.exists(path):
                _state["error"] = (
                    "missing %s — 用 deploy.py 打包（会从 ../dist/parts 组装），"
                    "或手动把 dist/libxray-linux-<arch>.so 放到函数目录" % so_name)
                return False
            t0 = time.time()
            try:
                _state["lib"], _state["call"] = load_lib(path)
            except OSError as exc:
                _state["error"] = "CDLL failed: %s" % exc
                return False
            _state["load_ms"] = round((time.time() - t0) * 1000, 1)
        t0 = time.time()
        try:
            res = _state["call"]("Start", json.dumps(xray_config()).encode())
        except Exception as exc:  # noqa: BLE001
            _state["error"] = "Start raised: %s" % exc
            return False
        _state["start_result"] = res
        _state["start_ms"] = round((time.time() - t0) * 1000, 1)
        _state["starts"] += 1
        for _ in range(30):
            if port_open(LISTEN_PORT):
                _state["started"] = True
                _state["error"] = None
                return True
            time.sleep(0.1)
        _state["error"] = "listener never came up: %s" % (res,)
        return False


# ---------------------------------------------------------------- HTTP plumbing

def _attr(obj, names, default=None):
    for n in names:
        try:
            v = getattr(obj, n)
        except AttributeError:
            continue
        if v is not None:
            return v
    return default


HOP_BY_HOP = {
    "host",
    "connection",
    "keep-alive",
    "proxy-authenticate",
    "proxy-authorization",
    "te",
    "trailer",
    "transfer-encoding",
    "upgrade",
    "content-length",
    "expect",
}


def build_target(req):
    path = _attr(req, ["path", "pathname"], "/") or "/"
    if not path.startswith("/"):
        path = "/" + path
    qs = _attr(req, ["queryString", "query_string"], "") or ""
    if qs:
        path += ("&" if "?" in path else "?") + qs
    return path


def build_headers(req, body_len, method):
    src = _attr(req, ["headers"], {}) or {}
    out = []
    for key, value in src.items():
        lk = str(key).lower()
        if lk in HOP_BY_HOP:
            continue
        if isinstance(value, (list, tuple)):
            value = ", ".join(str(v) for v in value)
        out.append((str(key), str(value)))
    out.append(("Host", "%s:%d" % (LISTEN_HOST, LISTEN_PORT)))
    if body_len is not None or method not in ("GET", "HEAD", "OPTIONS"):
        out.append(("Content-Length", str(body_len or 0)))
    return out


def connect():
    sock = socket.create_connection((LISTEN_HOST, LISTEN_PORT), timeout=5.0)
    sock.setblocking(False)
    return sock


def send_all(sock, data, deadline):
    view = memoryview(data)
    while view:
        left = deadline - time.time()
        if left <= 0:
            raise TimeoutError("send timed out")
        _, w, _ = select.select([], [sock], [], min(left, 1.0))
        if not w:
            continue
        n = sock.send(view)
        view = view[n:]


def parse_head(buf):
    idx = buf.find(b"\r\n\r\n")
    if idx < 0:
        return None
    head = buf[:idx].decode("iso-8859-1")
    rest = buf[idx + 4:]
    lines = head.split("\r\n")
    status_line = lines[0]
    parts = status_line.split(" ", 2)
    status = int(parts[1]) if len(parts) > 1 and parts[1].isdigit() else 0
    headers = {}
    for line in lines[1:]:
        if ":" in line:
            k, v = line.split(":", 1)
            headers[k.strip()] = v.strip()
    return status, headers, rest


def decode_chunked(buf):
    out = []
    done = False
    while True:
        idx = buf.find(b"\r\n")
        if idx < 0:
            break
        try:
            size = int(buf[:idx].split(b";")[0], 16)
        except ValueError:
            done = True
            buf = buf[idx + 2:]
            break
        if len(buf) < idx + 2 + size + 2:
            break
        chunk = buf[idx + 2: idx + 2 + size]
        buf = buf[idx + 2 + size + 2:]
        if size == 0:
            done = True
            break
        out.append(chunk)
    return b"".join(out), buf, done


def read_head(sock, deadline):
    """只读状态行 + 响应头；返回 (status, headers, 剩余字节)。"""
    buf = b""
    head = None
    while head is None:
        left = deadline - time.time()
        if left <= 0:
            raise TimeoutError("header read timed out")
        r, _, _ = select.select([sock], [], [], min(left, 1.0))
        if not r:
            continue
        data = sock.recv(65536)
        if not data:
            raise ConnectionError("closed before headers")
        buf += data
        head = parse_head(buf)
    return head


def read_body_all(sock, rest, headers, deadline):
    """读完整个（通常很小的）非流式响应体。"""
    if "chunked" in headers.get("Transfer-Encoding", "").lower():
        body = b""
        out, rest, done = decode_chunked(rest)
        body += out
        while not done:
            left = deadline - time.time()
            if left <= 0:
                break
            r, _, _ = select.select([sock], [], [], min(left, 1.0))
            if not r:
                continue
            data = sock.recv(65536)
            if not data:
                break
            rest += data
            out, rest, done = decode_chunked(rest)
            body += out
        return body
    length = int(headers.get("Content-Length", "0") or 0)
    body = rest
    while len(body) < length:
        left = deadline - time.time()
        if left <= 0:
            break
        r, _, _ = select.select([sock], [], [], min(left, 1.0))
        if not r:
            continue
        data = sock.recv(65536)
        if not data:
            break
        body += data
    return body[:length]


def clean_response_headers(headers):
    out = {}
    for k, v in headers.items():
        lk = k.lower()
        if lk in ("content-length", "transfer-encoding", "connection", "keep-alive"):
            continue
        out[k] = v
    return out


def stream_body(sock, buf, headers, deadline):
    """下行 GET 的响应体生成器（自动拆 chunked 分帧）。"""
    chunked = "chunked" in headers.get("Transfer-Encoding", "").lower()
    length = None
    if not chunked:
        length = int(headers.get("Content-Length", "0") or 0)
    sent = 0
    pending = buf
    while True:
        if pending:
            if chunked:
                out, pending, done = decode_chunked(pending)
                if out:
                    sent += len(out)
                    yield out
                if done:
                    return
            else:
                if length is not None and sent >= length:
                    return
                take = pending if length is None else pending[: length - sent]
                if take:
                    sent += len(take)
                    pending = b"" if length is None else pending[len(take):]
                    yield take
                if length is not None and sent >= length:
                    return
        left = deadline - time.time()
        if left <= 0:
            return
        r, _, _ = select.select([sock], [], [], min(left, 0.5))
        if not r:
            continue
        data = sock.recv(65536)
        if not data:
            return
        pending += data


def forward(req, method, body, want_stream):
    deadline = time.time() + (DOWNLINK_SECS if want_stream else 20.0)
    sock = connect()
    try:
        head = "%s %s HTTP/1.1\r\n" % (method, build_target(req))
        for k, v in build_headers(req, len(body) if body is not None else None, method):
            head += "%s: %s\r\n" % (k, v)
        head += "\r\n"
        send_all(sock, head.encode("iso-8859-1") + (body or b""), deadline + 5)
        status, headers, rest = read_head(sock, deadline)
        if not want_stream:
            rest = read_body_all(sock, rest, headers, deadline)
        return status, headers, rest, sock
    except Exception:
        sock.close()
        raise


# ---------------------------------------------------------------- 首页 / 健康检查

FALLBACK_PAGE = """<!doctype html>
<html lang="zh-CN"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>Search Hub</title></head>
<body style="font:16px/1.6 system-ui,sans-serif;padding:28px">
<h1>Search Hub</h1>
<p>index.html 没有打包进函数。用 deploy.py 重新部署即可带上真正的首页。</p>
</body></html>
"""


def load_page():
    try:
        with open(INDEX_FILE, "rb") as handle:
            return handle.read()
    except OSError:
        return FALLBACK_PAGE.encode("utf-8")


def landing(context, method):
    body = load_page()
    headers = {
        # Appwrite 的 Python 运行时只认小写的 content-type 键
        "content-type": "text/html; charset=utf-8",
        "content-length": str(len(body)),
        "cache-control": "public, max-age=60",
        "x-content-type-options": "nosniff",
    }
    return context.res.binary(body, 200, headers)


def health(context):
    """健康检查：顺带把内核拉起来，这样部署完直接探 /health 就能看到真实状态。"""
    engine_up = ensure_engine()
    running = engine_up and port_open(LISTEN_PORT)
    payload = {
        "ok": bool(running),
        "container_id": CONTAINER_ID,
        "engine": _state["call"]("Version") if _state["call"] else None,
        "started": _state["started"],
        "starts": _state["starts"],
        "start_ms": _state["start_ms"],
        "load_ms": _state["load_ms"],
        "xhttp_path": XHTTP_PATH,
        "xhttp_mode": XHTTP_MODE,
        "xhttp_port": LISTEN_PORT,
        "error": _state["error"],
        "libc": libc_version(),
    }
    return context.res.json(payload, 200 if running else 503)


# ---------------------------------------------------------------- entrypoint

def main(context):
    t0 = time.time()
    req = context.req
    method = (_attr(req, ["method"], "GET") or "GET").upper()
    path = _attr(req, ["path"], "/") or "/"
    body = _attr(req, ["bodyBinary", "body_binary"], None)
    if body is None:
        text = _attr(req, ["bodyText", "body"], "") or ""
        body = text.encode() if isinstance(text, str) else bytes(text or b"")
    if isinstance(body, str):
        body = body.encode()
    body = body or b""

    if path in ("/", "/index.html"):
        return landing(context, method)

    if path == "/health":
        return health(context)

    healthy = ensure_engine()
    if not healthy and method != "OPTIONS":
        return context.res.json(
            {
                "ok": False,
                "error": "engine not running",
                "detail": _state.get("error"),
                "container_id": CONTAINER_ID,
            },
            502,
        )

    want_stream = method == "GET" and path.startswith(XHTTP_PATH)
    try:
        status, resp_headers, rest, sock = forward(req, method, body, want_stream)
    except Exception as exc:  # noqa: BLE001
        print(
            "REQ %s %s %s FAILED %s: %s"
            % (CONTAINER_ID[:8], method, build_target(req)[:90], type(exc).__name__, exc),
            flush=True,
        )
        return context.res.json(
            {
                "ok": False,
                "error": "forward failed: %s: %s" % (type(exc).__name__, exc),
                "stage_ms": round((time.time() - t0) * 1000, 1),
            },
            502,
        )

    clean = clean_response_headers(resp_headers)
    if want_stream:
        clean.setdefault("Cache-Control", "no-store")
        deadline = time.time() + DOWNLINK_SECS

        def gen():
            sent = 0
            try:
                for chunk in stream_body(sock, rest, resp_headers, deadline):
                    sent += len(chunk)
                    yield chunk
            finally:
                try:
                    sock.close()
                except OSError:
                    pass
                print(
                    "DOWN %s %s status=%s bytes=%d ms=%d"
                    % (
                        CONTAINER_ID[:8],
                        build_target(req)[:90],
                        status,
                        sent,
                        round((time.time() - t0) * 1000, 1),
                    ),
                    flush=True,
                )

        return context.res.sendStream(gen(), status or 200, clean)

    sock.close()
    print(
        "UP   %s %s status=%s out=%d ms=%d"
        % (
            CONTAINER_ID[:8],
            build_target(req)[:90],
            status,
            len(rest),
            round((time.time() - t0) * 1000, 1),
        ),
        flush=True,
    )
    return context.res.binary(rest, status or 200, clean)
