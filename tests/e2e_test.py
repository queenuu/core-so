#!/usr/bin/env python3
"""端到端自测：真正加载 .so、真正开端口、真正关端口，全部用断言检查。

用法:
    python3 tests/e2e_test.py                       # 测 dist/ 下当前架构的两个库
    python3 tests/e2e_test.py --only xray
    python3 tests/e2e_test.py --lib /path/x.so --engine singbox

检查项（对每个内核）:
  1. Version() 返回 ok:true 且 engine/version 正确
  2. Start(最小 SOCKS5 配置) 返回 ok:true, running:true
  3. 端口确实在监听，并且能用 SOCKS5 握手（不只是 TCP 连上）
  4. 运行中再次 Start() 被拒绝，并提示先 Stop()
  5. Start(空配置) / Start(非法 JSON) 返回 ok:false 而不是崩溃
  6. Stop() 后 Status() 为 running:false，端口已关闭
  7. 同一个进程内 Stop 后能再次 Start 成功（可反复启停）
"""
import argparse
import ctypes
import json
import os
import platform
import socket
import struct
import sys
import time

HERE = os.path.dirname(os.path.abspath(__file__))
DIST = os.path.abspath(os.path.join(HERE, "..", "dist"))


def arch_suffix() -> str:
    machine = platform.machine().lower()
    if machine in ("x86_64", "amd64"):
        return "amd64"
    if machine in ("aarch64", "arm64"):
        return "arm64"
    raise SystemExit(f"不支持的架构: {machine}")


class Core:
    def __init__(self, path: str):
        self.path = path
        self.lib = ctypes.CDLL(path)
        for name in ("Version", "Stop", "Status"):
            getattr(self.lib, name).restype = ctypes.c_void_p
            getattr(self.lib, name).argtypes = []
        self.lib.Start.restype = ctypes.c_void_p
        self.lib.Start.argtypes = [ctypes.c_char_p]
        self.lib.FreeString.restype = None
        self.lib.FreeString.argtypes = [ctypes.c_void_p]

    def call(self, name: str, *args) -> dict:
        ptr = getattr(self.lib, name)(*args)
        assert ptr, f"{name}() 返回空指针"
        try:
            raw = ctypes.string_at(ptr).decode("utf-8")
        finally:
            self.lib.FreeString(ptr)
        try:
            return json.loads(raw)
        except json.JSONDecodeError as exc:
            raise AssertionError(f"{name}() 返回的不是合法 JSON: {raw!r}") from exc


def singbox_config(port: int) -> dict:
    return {
        "log": {"level": "warn"},
        "inbounds": [{
            "type": "socks",
            "tag": "socks-in",
            "listen": "127.0.0.1",
            "listen_port": port,
        }],
        "outbounds": [{"type": "direct", "tag": "direct"}],
    }


def xray_config(port: int) -> dict:
    return {
        "log": {"loglevel": "warning"},
        "inbounds": [{
            "tag": "socks-in",
            "listen": "127.0.0.1",
            "port": port,
            "protocol": "socks",
            "settings": {"auth": "noauth", "udp": False},
        }],
        "outbounds": [{"protocol": "freedom", "tag": "direct"}],
    }


def tcp_open(port: int, host: str = "127.0.0.1", timeout: float = 1.0) -> bool:
    try:
        with socket.create_connection((host, port), timeout=timeout):
            return True
    except OSError:
        return False


def socks5_ok(port: int, host: str = "127.0.0.1", timeout: float = 3.0) -> bool:
    """做一次真正的 SOCKS5 无认证握手，确认监听的是 SOCKS5 而不是随便一个端口。"""
    try:
        with socket.create_connection((host, port), timeout=timeout) as s:
            s.sendall(b"\x05\x01\x00")            # VER=5, NMETHODS=1, METHOD=no-auth
            reply = s.recv(2)
            return reply == b"\x05\x00"
    except OSError:
        return False


def wait_port(port: int, want_open: bool, deadline: float = 3.0) -> bool:
    end = time.time() + deadline
    while time.time() < end:
        if tcp_open(port, timeout=0.3) == want_open:
            return True
        time.sleep(0.05)
    return False


def check(engine: str, lib_path: str, port: int) -> None:
    print(f"\n=== {engine}  ({lib_path})")
    core = Core(lib_path)
    ok_count = 0

    def step(msg):
        nonlocal ok_count
        ok_count += 1
        print(f"  [{ok_count}] {msg}")

    # 1. Version
    v = core.call("Version")
    assert v.get("ok") is True, v
    assert v.get("engine") == ("sing-box" if engine == "singbox" else "xray"), v
    assert v.get("version") and v["version"] != "unknown", v
    step(f"Version() -> engine={v['engine']} version={v['version']} platform={v.get('platform')}")

    # 2. 非法配置不能崩
    bad = core.call("Start", b"this is not json")
    assert bad.get("ok") is False and bad.get("error"), bad
    step(f"非法 JSON 被拒绝: {bad['error'][:60]}")

    empty = core.call("Start", b"   ")
    assert empty.get("ok") is False, empty
    step("空配置被拒绝")

    # 3. 正常启动
    cfg = singbox_config(port) if engine == "singbox" else xray_config(port)
    started = core.call("Start", json.dumps(cfg).encode())
    assert started.get("ok") is True and started.get("running") is True, started
    step(f"Start() -> running (端口 {port})")

    assert wait_port(port, True), f"{port} 没有进入监听状态"
    step("端口已监听")

    assert socks5_ok(port), "SOCKS5 握手失败"
    step("SOCKS5 握手成功（真的是代理入站，不只是端口占位）")

    # 4. 运行中重复 Start 必须被拒绝
    again = core.call("Start", json.dumps(cfg).encode())
    assert again.get("ok") is False and "Stop" in again.get("error", ""), again
    step(f"重复 Start 被拒绝: {again['error']}")

    st = core.call("Status")
    assert st.get("running") is True, st
    step(f"Status() -> running, uptime={st.get('uptime_seconds')}s")

    # 5. 停止
    stopped = core.call("Stop")
    assert stopped.get("ok") is True and stopped.get("stopped") is True, stopped
    step("Stop() -> stopped")

    assert wait_port(port, False), f"{port} 停止后仍在监听"
    step("端口已释放")

    st2 = core.call("Status")
    assert st2.get("running") is False, st2
    step("Status() -> not running")

    # 6. 重复 Stop 安全
    stopped2 = core.call("Stop")
    assert stopped2.get("ok") is True and stopped2.get("stopped") is False, stopped2
    step("重复 Stop() 安全（stopped=false，不报错）")

    # 7. 再次启动同一端口，验证资源真的释放干净了
    restarted = core.call("Start", json.dumps(cfg).encode())
    assert restarted.get("ok") is True, restarted
    assert wait_port(port, True), "重新启动后端口没有监听"
    step("Stop 后可再次 Start 同一端口")
    core.call("Stop")

    print(f"  ✔ {engine} 全部 {ok_count} 项通过")


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--only", choices=["singbox", "xray"])
    ap.add_argument("--lib")
    ap.add_argument("--engine", choices=["singbox", "xray"], default="singbox")
    ap.add_argument("--port", type=int, default=0)
    args = ap.parse_args()

    engines = ["singbox", "xray"] if not args.only else [args.only]
    base_port = args.port or 11500
    failures = 0

    for i, engine in enumerate(engines):
        if args.lib and args.only:
            path = args.lib
        else:
            path = os.path.join(DIST, f"lib{engine}-linux-{arch_suffix()}.so")
        if not os.path.exists(path):
            print(f"\n!! {path} 不存在，跳过 {engine}")
            failures += 1
            continue
        try:
            check(engine, path, base_port + i * 10)
        except AssertionError as exc:
            print(f"  ✘ {engine} 失败: {exc}")
            failures += 1

    print()
    if failures:
        print(f"结果: {failures} 个内核未通过")
        return 1
    print("结果: 全部通过")
    return 0


if __name__ == "__main__":
    sys.exit(main())
