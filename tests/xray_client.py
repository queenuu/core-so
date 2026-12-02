#!/usr/bin/env python3
"""用 libxray .so 起一个真实的 xray 客户端（测试用，不是入口服务）。

读取一个完整的 xray 客户端 JSON 配置（一般含 socks 入站 + 某个出站），
启动后打印 `READY <version>`，收到 SIGTERM / SIGINT 时调 Stop() 退出。

用法：
    python3 tests/xray_client.py /path/to/client.json
"""
import ctypes
import json
import os
import signal
import sys
import time

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def main():
    if len(sys.argv) < 2:
        sys.exit("usage: xray_client.py <config.json>")
    with open(sys.argv[1], "r", encoding="utf-8") as handle:
        config = json.load(handle)

    so = os.path.join(ROOT, "dist", "libxray-linux-amd64.so")
    lib = ctypes.CDLL(so)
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

    result = call("Start", json.dumps(config).encode("utf-8"))
    if not result.get("ok"):
        print("START_FAILED %s" % json.dumps(result), flush=True)
        sys.exit(1)

    stopping = {"done": False}

    def stop(signame):
        if stopping["done"]:
            return
        stopping["done"] = True
        print("STOP %s" % json.dumps(call("Stop")), flush=True)
        sys.exit(0)

    for sig in (signal.SIGTERM, signal.SIGINT):
        signal.signal(sig, lambda s, f: stop(signal.Signals(s).name))

    print("READY %s" % json.dumps(call("Version")), flush=True)
    while True:
        time.sleep(1)


if __name__ == "__main__":
    main()
