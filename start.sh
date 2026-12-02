#!/usr/bin/env bash
# core-so-paas 统一启动入口：按 APP_LANG 选择 Python / Node.js / Java 版。
set -euo pipefail
cd "$(dirname "$0")"

APP_LANG="${APP_LANG:-python}"
export PORT="${PORT:-8080}"
export CORE="${CORE:-singbox}"
export WS_PATH="${WS_PATH:-/ws}"

# 首次运行时从 dist/parts/ 还原 .so（分片只是为了适配 GitHub API 的上传大小限制）
bash dist/assemble.sh

case "$APP_LANG" in
  python|py)
    exec python3 python/app.py
    ;;
  node|nodejs|js)
    exec node node/app.js
    ;;
  java|jvm)
    if [ ! -f java/out/App.class ]; then
      echo "[core-so-paas] 编译 Java 版…" >&2
      mkdir -p java/out
      javac -d java/out java/CoreLib.java java/App.java
    fi
    exec java --enable-native-access=ALL-UNNAMED -cp java/out App
    ;;
  *)
    echo "[core-so-paas] APP_LANG 只能是 python / node / java，收到: $APP_LANG" >&2
    exit 1
    ;;
esac
