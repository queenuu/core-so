#!/usr/bin/env python3
"""core-so-paas 端到端测试：3 种语言 × 2 个内核。

每种组合都会真实启动一个入口进程，检查：
  0. GET / -> 200，Content-Type: text/html，内容与 web/index.html 逐字节一致；HEAD / 只回头部
  1. GET /health -> 200，app_lang / core / protocols / Status() 正确
  2. GET /sub?key=<正确> -> 200，VLESS+WS / Trojan+WS（xray 还有 VLESS+XHTTP）三条链接；错误 key -> 401
  3. 用真实 xray 客户端（tests/xray_client.py 加载 libxray .so）经 SOCKS5 走
     /vless（VLESS+WS）与 /trojan（Trojan+WS）转发到本地 echo 服务，收到原样回显
  4. ENGINE=x 时同上再走 /xhttp（VLESS+XHTTP，packet-up）；
     ENGINE=s 时 /xhttp 必须返回 501
  5. SIGTERM -> 进程优雅退出（code 0/143），Stop() 成功，端口释放

用法：
    python3 tests/e2e_test.py                 # 6 种组合
    python3 tests/e2e_test.py python          # 只测 Python 版
    python3 tests/e2e_test.py java xray       # 只测 java × xray
"""
import json
import os
import re
import signal
import socket
import subprocess
import sys
import tempfile
import threading
import time

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
INDEX = os.path.join(ROOT, "web", "index.html")
CLIENT = os.path.join(ROOT, "tests", "xray_client.py")
UUID = "11111111-2222-3333-4444-555555555555"
KEY = "e2e-test-key"
VLESS_PATH = "/vless"
TROJAN_PATH = "/trojan"
XHTTP_PATH = "/xhttp"
TAG_BASE = "core-so-paas-%s"

CASES = [
    ("python", "s"),
    ("python", "x"),
    ("node", "s"),
    ("node", "x"),
    ("java", "s"),
    ("java", "x"),
]


# ---------------------------------------------------------------- 工具

def free_port():
    sock = socket.socket()
    sock.bind(("127.0.0.1", 0))
    port = sock.getsockname()[1]
    sock.close()
    return port


def http_get(port, path, method="GET", timeout=5):
    conn = socket.create_connection(("127.0.0.1", port), timeout)
    conn.sendall(("%s %s HTTP/1.1\r\nHost: 127.0.0.1:%d\r\nConnection: close\r\n\r\n"
                  % (method, path, port)).encode())
    data = b""
    while True:
        chunk = conn.recv(65536)
        if not chunk:
            break
        data += chunk
    conn.close()
    head, _, body = data.partition(b"\r\n\r\n")
    lines = head.split(b"\r\n")
    status = int(lines[0].split(b" ")[1])
    headers = {}
    for line in lines[1:]:
        name, sep, value = line.partition(b":")
        if sep:
            headers[name.strip().lower().decode("latin-1")] = value.strip().decode("latin-1")
    return status, headers, body


def wait_health(port, timeout=60):
    deadline = time.time() + timeout
    last_error = None
    while time.time() < deadline:
        try:
            status, _, body = http_get(port, "/health", timeout=1)
            if status in (200, 503):
                return status, body
        except OSError as exc:
            last_error = exc
        time.sleep(0.2)
    raise RuntimeError("健康检查超时（最后错误: %s）" % last_error)


def wait_port(port, timeout=30):
    deadline = time.time() + timeout
    while time.time() < deadline:
        try:
            socket.create_connection(("127.0.0.1", port), 0.2).close()
            return True
        except OSError:
            time.sleep(0.1)
    return False


class EchoServer:
    """本地 TCP echo 服务：代理链路真正的目标。"""

    def __init__(self):
        self.port = free_port()
        self.sock = socket.socket()
        self.sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        self.sock.bind(("127.0.0.1", self.port))
        self.sock.listen(16)
        self.closed = False
        self.thread = threading.Thread(target=self._serve, daemon=True)
        self.thread.start()

    def _serve(self):
        while not self.closed:
            try:
                conn, _ = self.sock.accept()
            except OSError:
                return
            threading.Thread(target=self._echo, args=(conn,), daemon=True).start()

    @staticmethod
    def _echo(conn):
        try:
            while True:
                chunk = conn.recv(65536)
                if not chunk:
                    break
                conn.sendall(chunk)
        except OSError:
            pass
        finally:
            conn.close()

    def close(self):
        self.closed = True
        try:
            self.sock.close()
        except OSError:
            pass


# ---------------------------------------------------------------- 真实客户端

def client_config(proto, entry_port, socks_port, path):
    """按协议拼一份真实的 xray 客户端配置（socks 入站 + 隧道出站）。"""
    if proto == "vless-ws":
        outbound = {
            "tag": "proxy",
            "protocol": "vless",
            "settings": {"vnext": [{"address": "127.0.0.1", "port": entry_port,
                                    "users": [{"id": UUID, "encryption": "none"}]}]},
            "streamSettings": {"network": "ws", "security": "none",
                               "wsSettings": {"path": path, "host": "127.0.0.1"}},
        }
    elif proto == "trojan-ws":
        outbound = {
            "tag": "proxy",
            "protocol": "trojan",
            "settings": {"servers": [{"address": "127.0.0.1", "port": entry_port,
                                      "password": UUID}]},
            "streamSettings": {"network": "ws", "security": "none",
                               "wsSettings": {"path": path, "host": "127.0.0.1"}},
        }
    else:
        outbound = {
            "tag": "proxy",
            "protocol": "vless",
            "settings": {"vnext": [{"address": "127.0.0.1", "port": entry_port,
                                    "users": [{"id": UUID, "encryption": "none"}]}]},
            "streamSettings": {"network": "xhttp", "security": "none",
                               "xhttpSettings": {"host": "127.0.0.1", "path": path,
                                                 "mode": "packet-up"}},
        }
    return {
        "log": {"loglevel": "warning", "timestamp": True},
        "inbounds": [{"tag": "socks-in", "listen": "127.0.0.1", "port": socks_port,
                      "protocol": "socks", "settings": {"auth": "noauth", "udp": False}}],
        "outbounds": [outbound],
    }


def socks_echo(socks_port, echo_port, payload, timeout=15):
    """经 socks5 连到 echo 服务，发一段数据并等待原样回显。"""
    sock = socket.create_connection(("127.0.0.1", socks_port), timeout)
    sock.settimeout(timeout)
    try:
        sock.sendall(b"\x05\x01\x00")
        if sock.recv(2) != b"\x05\x00":
            raise RuntimeError("SOCKS5 握手失败")
        sock.sendall(b"\x05\x01\x00\x01" + socket.inet_aton("127.0.0.1")
                     + echo_port.to_bytes(2, "big"))
        reply = sock.recv(10)
        if len(reply) < 2 or reply[1] != 0:
            raise RuntimeError("SOCKS5 CONNECT 被拒绝: %r" % reply)
        sock.sendall(payload)
        buf = b""
        deadline = time.time() + timeout
        while len(buf) < len(payload) and time.time() < deadline:
            chunk = sock.recv(65536)
            if not chunk:
                break
            buf += chunk
        if buf != payload:
            raise RuntimeError("回显不匹配: %r" % buf)
        return buf
    finally:
        sock.close()


def probe_through_client(proto, path, entry_port, echo_port, workdir):
    """起一个真实 xray 客户端进程，用它把请求经入口转发到 echo 服务。"""
    socks_port = free_port()
    cfg_path = os.path.join(workdir, "client-%s.json" % proto)
    log_path = os.path.join(workdir, "client-%s.log" % proto)
    with open(cfg_path, "w", encoding="utf-8") as handle:
        json.dump(client_config(proto, entry_port, socks_port, path), handle, indent=1)

    payload = ("core-so-paas-%s-%s" % (proto, os.urandom(3).hex())).encode()
    with open(log_path, "wb") as log:
        proc = subprocess.Popen([sys.executable, CLIENT, cfg_path], cwd=ROOT,
                                stdout=log, stderr=subprocess.STDOUT)
        try:
            if not wait_port(socks_port, 25):
                raise RuntimeError("客户端 socks 端口没起来")
            return socks_echo(socks_port, echo_port, payload)
        finally:
            proc.send_signal(signal.SIGTERM)
            try:
                proc.wait(timeout=10)
            except subprocess.TimeoutExpired:
                proc.kill()
                proc.wait(timeout=5)


# ---------------------------------------------------------------- 单个组合

def run_case(lang, engine, workdir):
    # engine 是环境变量值（s/x），internal 是内核内部名（singbox/xray）
    internal = "singbox" if engine == "s" else "xray"
    port = free_port()
    echo = EchoServer()
    log_path = os.path.join(workdir, "entry-%s-%s.log" % (lang, engine))
    env = dict(os.environ)
    env.update({
        "APP_LANG": lang,
        "ENGINE": engine,
        "PORT": str(port),
        "UUID": UUID,
        "KEY": KEY,
        "VLESS_PATH": VLESS_PATH,
        "TROJAN_PATH": TROJAN_PATH,
        "XHTTP_PATH": XHTTP_PATH,
    })
    env.pop("WS_PATH", None)
    env.pop("CORE_ENGINE", None)
    env.pop("CORE", None)

    results = []
    if not os.path.exists(INDEX):
        raise RuntimeError("缺少 %s" % INDEX)
    with open(INDEX, "rb") as handle:
        expected_page = handle.read()

    with open(log_path, "wb") as log:
        proc = subprocess.Popen([os.path.join(ROOT, "start.sh")], cwd=ROOT, env=env,
                                stdout=log, stderr=subprocess.STDOUT)
        try:
            # 1. /health
            status, body = wait_health(port)
            health = json.loads(body)
            assert status == 200, "health 返回 %d" % status
            assert health["ok"] is True, "health.ok 不是 true"
            assert health["app_lang"] == lang, "app_lang=%r" % health["app_lang"]
            assert health["core"] == internal, "core=%r" % health["core"]
            assert health["status"].get("running") is True, "内核未运行"
            expected_engine = "sing-box" if internal == "singbox" else "xray"
            assert health["engine"].get("engine") == expected_engine, \
                "Version() 内核不符: %r" % health["engine"]
            expected_protocols = ["vless-ws", "trojan-ws"] + (
                ["vless-xhttp"] if internal == "xray" else [])
            assert health["protocols"] == expected_protocols, \
                "protocols=%r" % (health["protocols"],)
            results.append("health 200 / %s / %s" % (
                health["engine"]["version"], "+".join(expected_protocols)))

            # 2. 首页
            status, headers, body = http_get(port, "/")
            content_type = headers.get("content-type", "")
            assert status == 200, "首页返回 %d" % status
            assert "text/html" in content_type, "首页 Content-Type=%r" % content_type
            assert body == expected_page, "首页内容与 web/index.html 不一致（%d vs %d 字节）" % (
                len(body), len(expected_page))
            assert b"Search Hub" in body, "首页不是 Search Hub 页面"
            status, headers, body = http_get(port, "/", method="HEAD")
            assert status == 200, "HEAD / 返回 %d" % status
            assert body == b"", "HEAD / 不应有响应体"
            assert int(headers.get("content-length", "0")) == len(expected_page), \
                "HEAD / Content-Length=%r" % headers.get("content-length")
            results.append("首页 200 / text/html / %d 字节一致（HEAD 无 body）" % len(expected_page))

            # 3. /sub
            status, headers, body = http_get(port, "/sub?key=" + KEY)
            text = body.decode().strip()
            links = [line for line in text.splitlines() if line.strip()]
            assert status == 200, "sub 返回 %d" % status
            assert "text/plain" in headers.get("content-type", ""), \
                "sub Content-Type=%r" % headers.get("content-type")
            tag = TAG_BASE % internal
            assert links[0].startswith("vless://" + UUID + "@"), "第一条不是 VLESS: %s" % links[0]
            assert "#%s-vless-ws" % tag in links[0] and "path=%2Fvless" in links[0], \
                "VLESS+WS 链接异常: %s" % links[0]
            assert links[1].startswith("trojan://"), "第二条不是 Trojan: %s" % links[1]
            assert "#%s-trojan-ws" % tag in links[1] and "path=%2Ftrojan" in links[1], \
                "Trojan+WS 链接异常: %s" % links[1]
            if internal == "xray":
                assert len(links) == 3, "xray 应输出 3 条链接，got %d" % len(links)
                assert "type=xhttp" in links[2] and "mode=packet-up" in links[2] \
                    and "path=%2Fxhttp" in links[2], "XHTTP 链接异常: %s" % links[2]
            else:
                assert len(links) == 2, "singbox 应输出 2 条链接，got %d" % len(links)
                assert not any("xhttp" in line for line in links), "singbox 不应输出 XHTTP"
            status, _, _ = http_get(port, "/sub?key=wrong-key")
            assert status == 401, "错误 key 返回 %d" % status
            results.append("sub 200 / %d 条链接 / 错误 key 401" % len(links))

            # 4. 真实 xray 客户端走三条路径
            echoed = probe_through_client("vless-ws", VLESS_PATH, port, echo.port, workdir)
            results.append("VLESS+WS 回显 %r" % echoed.decode())
            echoed = probe_through_client("trojan-ws", TROJAN_PATH, port, echo.port, workdir)
            results.append("Trojan+WS 回显 %r" % echoed.decode())

            if internal == "xray":
                echoed = probe_through_client("xhttp", XHTTP_PATH, port, echo.port, workdir)
                results.append("VLESS+XHTTP 回显 %r" % echoed.decode())
            else:
                status, _, body = http_get(port, XHTTP_PATH)
                assert status == 501, "singbox 下 /xhttp 返回 %d（应为 501）" % status
                assert b"xray" in body, "/xhttp 501 未说明原因: %r" % body
                results.append("/xhttp 501（singbox 不支持）")

            # 5. SIGTERM
            proc.send_signal(signal.SIGTERM)
            try:
                code = proc.wait(timeout=20)
            except subprocess.TimeoutExpired:
                raise RuntimeError("SIGTERM 后 20 秒未退出")
            # JVM 收到 SIGTERM 正常退出时返回码是 143（128+15），Python/Node 显式 exit(0)
            assert code in (0, 143), "退出码 %d" % code
            with open(log_path, "r", errors="replace") as handle:
                log_text = handle.read()
            assert re.search(r'"stopped":\s*true', log_text), "日志里没有看到 Stop() 成功"
            results.append("SIGTERM 优雅退出 code=%d，Stop() stopped=true" % code)

            deadline = time.time() + 8
            while time.time() < deadline:
                try:
                    socket.create_connection(("127.0.0.1", port), 0.3).close()
                    time.sleep(0.2)
                except OSError:
                    break
            else:
                raise RuntimeError("退出后端口 %d 仍可连接" % port)
            results.append("端口已释放")
        finally:
            if proc.poll() is None:
                proc.kill()
                proc.wait(timeout=10)
            echo.close()
    return results, log_path


def run_alias_case(workdir):
    """WS_PATH 旧变量名仍然生效（VLESS 路径回退）。"""
    port = free_port()
    log_path = os.path.join(workdir, "entry-alias.log")
    env = dict(os.environ)
    env.update({
        "APP_LANG": "python", "PORT": str(port), "UUID": UUID, "KEY": KEY,
        "WS_PATH": "/custom-ws",
    })
    env.pop("VLESS_PATH", None)
    env.pop("ENGINE", None)
    env.pop("CORE_ENGINE", None)
    env.pop("CORE", None)
    with open(log_path, "wb") as log:
        proc = subprocess.Popen([os.path.join(ROOT, "start.sh")], cwd=ROOT, env=env,
                                stdout=log, stderr=subprocess.STDOUT)
        try:
            status, body = wait_health(port)
            health = json.loads(body)
            assert status == 200, "health 返回 %d" % status
            assert health["core"] == "singbox", "默认内核不是 singbox: %r" % health["core"]
            assert health["vless_path"] == "/custom-ws", "WS_PATH 未生效: %r" % health["vless_path"]
            _, _, body = http_get(port, "/sub?key=" + KEY)
            assert "path=%2Fcustom-ws" in body.decode(), "订阅链接未使用 WS_PATH"
        finally:
            proc.send_signal(signal.SIGTERM)
            try:
                proc.wait(timeout=15)
            except subprocess.TimeoutExpired:
                proc.kill()
                proc.wait(timeout=5)


def main():
    args = sys.argv[1:]
    languages = [a for a in args if a in ("python", "node", "java")]
    engines = [({"singbox": "s", "xray": "x"}.get(a, a)) for a in args
               if a in ("s", "x", "singbox", "xray")]
    cases = [c for c in CASES
             if (not languages or c[0] in languages) and (not engines or c[1] in engines)]
    workdir = tempfile.mkdtemp(prefix="core-so-paas-e2e-")
    failures = 0

    for lang, engine in cases:
        label = "%s × %s" % (lang, engine)
        started = time.time()
        try:
            results, log_path = run_case(lang, engine, workdir)
            elapsed = time.time() - started
            print("PASS  %-18s %5.1fs  %s" % (label, elapsed, " | ".join(results)))
        except Exception as exc:  # noqa: BLE001 - 测试脚本需要打印全部失败
            failures += 1
            print("FAIL  %-18s %s" % (label, exc))
            log_path = os.path.join(workdir, "entry-%s-%s.log" % (lang, engine))
            if os.path.exists(log_path):
                with open(log_path, "r", errors="replace") as handle:
                    print("----- 入口日志尾部 -----")
                    print("".join(handle.readlines()[-25:]))

    if not languages or "python" in languages:
        try:
            run_alias_case(workdir)
            print("PASS  %-18s WS_PATH 旧变量名回退到 VLESS 路径" % "python × alias")
        except Exception as exc:  # noqa: BLE001
            failures += 1
            print("FAIL  %-18s %s" % ("python × alias", exc))

    total = len(cases) + (1 if (not languages or "python" in languages) else 0)
    print("\n%d/%d 通过（日志目录 %s）" % (total - failures, total, workdir))
    return 1 if failures else 0


if __name__ == "__main__":
    sys.exit(main())
