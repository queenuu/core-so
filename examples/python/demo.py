#!/usr/bin/env python3
"""通过 ctypes 调用 libsingbox / libxray 动态库的示例。

用法:
    python3 demo.py singbox            # 加载 libsingbox-linux-<arch>.so 并启动 sing-box
    python3 demo.py xray               # 加载 libxray-linux-<arch>.so 并启动 xray
    python3 demo.py singbox 11080      # 指定本地 SOCKS5 端口
    python3 demo.py --lib /path/to/lib.so singbox

上层调用代码完全相同，区别只在于加载哪个 .so。
"""
import ctypes
import json
import os
import platform
import socket
import sys
import time

HERE = os.path.dirname(os.path.abspath(__file__))
DIST = os.path.abspath(os.path.join(HERE, "..", "..", "dist"))


def arch_suffix() -> str:
    machine = platform.machine().lower()
    if machine in ("x86_64", "amd64"):
        return "amd64"
    if machine in ("aarch64", "arm64"):
        return "arm64"
    raise SystemExit(f"不支持的架构: {machine}")


def lib_path_for(engine: str) -> str:
    path = os.path.join(DIST, f"lib{engine}-linux-{arch_suffix()}.so")
    if not os.path.exists(path):
        raise SystemExit(f"找不到动态库: {path}")
    return path


def load(path: str):
    """加载 .so，声明函数签名，返回 (lib, call)。"""
    lib = ctypes.CDLL(path)

    for name in ("Version", "Stop", "Status"):
        getattr(lib, name).restype = ctypes.c_void_p
        getattr(lib, name).argtypes = []
    lib.Start.restype = ctypes.c_void_p
    lib.Start.argtypes = [ctypes.c_char_p]
    lib.FreeString.restype = None
    lib.FreeString.argtypes = [ctypes.c_void_p]

    def call(fn_name, *args):
        """调用库函数，把返回的 char* 解析成 dict 后立刻释放内存。"""
        ptr = getattr(lib, fn_name)(*args)
        if not ptr:
            return {"ok": False, "error": "null pointer returned"}
        try:
            return json.loads(ctypes.string_at(ptr).decode("utf-8"))
        finally:
            lib.FreeString(ptr)  # 必须释放，否则每次调用泄漏一块 C 字符串
    return lib, call


def singbox_config(port: int) -> dict:
    return {
        "log": {"level": "info", "timestamp": True},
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


def port_open(port: int, host: str = "127.0.0.1", timeout: float = 1.0) -> bool:
    try:
        with socket.create_connection((host, port), timeout=timeout):
            return True
    except OSError:
        return False


def main() -> None:
    args = sys.argv[1:]
    explicit_lib = None
    if "--lib" in args:
        i = args.index("--lib")
        try:
            explicit_lib = args[i + 1]
        except IndexError:
            raise SystemExit("--lib 后面需要跟 .so 路径")
        del args[i:i + 2]

    engine = args[0] if args else "singbox"
    port = int(args[1]) if len(args) > 1 else 11080
    if engine not in ("singbox", "xray"):
        raise SystemExit("第一个参数必须是 singbox 或 xray")

    path = explicit_lib or lib_path_for(engine)
    print(f"== 加载 {path}")
    _, call = load(path)

    print("== Version()")
    print(json.dumps(call("Version"), ensure_ascii=False))

    config = singbox_config(port) if engine == "singbox" else xray_config(port)
    print(f"== Start() 本地 SOCKS5 端口 {port}")
    print(json.dumps(call("Start", json.dumps(config).encode("utf-8")), ensure_ascii=False))

    print("== Status()")
    print(json.dumps(call("Status"), ensure_ascii=False))

    time.sleep(0.3)
    print(f"== 端口 {port} 可连接: {port_open(port)}")

    print("== Stop()")
    print(json.dumps(call("Stop"), ensure_ascii=False))

    print("== Status() 停止后")
    print(json.dumps(call("Status"), ensure_ascii=False))

    print(f"== 端口 {port} 可连接: {port_open(port, timeout=0.5)}")


if __name__ == "__main__":
    main()
