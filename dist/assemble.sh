#!/usr/bin/env bash
# 把 dist/parts/ 里的 .so 分片还原成完整动态库（已存在则跳过）。
# 分片只是为了通过 GitHub API 的单次请求大小限制，内容与 core-so/dist 完全一致。
set -euo pipefail
cd "$(dirname "$0")"

for lib in \
  libsingbox-linux-amd64.so \
  libsingbox-linux-arm64.so \
  libxray-linux-amd64.so \
  libxray-linux-arm64.so
do
  if [ -f "$lib" ]; then
    continue
  fi
  if [ ! -f "parts/$lib.000" ]; then
    echo "[core-so-paas] 缺少分片 parts/$lib.000" >&2
    exit 1
  fi
  cat parts/"$lib".* > "$lib.tmp"
  mv "$lib.tmp" "$lib"
  echo "[core-so-paas] 已从分片还原 $lib"
done

if [ -f SHA256SUMS ]; then
  sha256sum -c --status SHA256SUMS 2>/dev/null || {
    echo "[core-so-paas] 警告：还原后的 .so 与 SHA256SUMS 不一致" >&2
    exit 1
  }
fi
