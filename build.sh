#!/usr/bin/env bash
#
# 编译 libsingbox / libxray 两个 C-ABI 动态库（同一套源码，靠构建标签切换内核）。
#
# 依赖：Go 1.26+，以及任意 C 编译器（c-shared 需要 cgo 链接）：
#   - gcc / clang，或
#   - zig 的 `zig cc`（zig 自带 libc，可以直接跨架构编 arm64）
#
# 用法:
#   ./build.sh              # 编 amd64；本机有 arm64 交叉编译器时顺带编 arm64
#   ./build.sh amd64
#   ./build.sh arm64
#   ./build.sh all
#
# 可用环境变量覆盖：
#   GO=/path/to/go       指定 go 可执行文件
#   CC=...               指定 amd64 用的 C 编译器
#   CC_ARM64=...         指定 arm64 用的 C 编译器
#   ZIG=/path/to/zig     指定 zig（默认从 PATH 找）
#
# 产物:
#   dist/libsingbox-linux-<arch>.so
#   dist/libxray-linux-<arch>.so
#   dist/libcore.h       两个库共用的一份头文件
#
set -euo pipefail

cd "$(dirname "$0")"
SRC=go
OUT=dist
mkdir -p "$OUT"

GO="${GO:-go}"
export CGO_ENABLED=1

find_zig() {
	if [ -n "${ZIG:-}" ] && [ -x "${ZIG}" ]; then
		echo "${ZIG}"
		return
	fi
	command -v zig 2>/dev/null || true
}

pick_cc() {
	local arch="$1"
	if [ "$arch" = "arm64" ]; then
		if [ -n "${CC_ARM64:-}" ]; then echo "${CC_ARM64}"; return; fi
		if command -v aarch64-linux-gnu-gcc >/dev/null 2>&1; then echo aarch64-linux-gnu-gcc; return; fi
		local zig
		zig="$(find_zig)"
		if [ -n "${zig}" ]; then echo "${zig} cc -target aarch64-linux-gnu"; return; fi
		echo ""
		return
	fi
	if [ -n "${CC:-}" ]; then echo "${CC}"; return; fi
	if command -v gcc >/dev/null 2>&1; then echo gcc; return; fi
	if command -v clang >/dev/null 2>&1; then echo clang; return; fi
	local zig
	zig="$(find_zig)"
	if [ -n "${zig}" ]; then echo "${zig} cc"; return; fi
	echo ""
}

build_one() {
	local engine="$1" tag="$2" arch="$3"
	local cc
	cc="$(pick_cc "${arch}")"
	if [ -z "${cc}" ]; then
		echo "!! 跳过 lib${engine} ${arch}：找不到可用的 C 编译器" >&2
		return 1
	fi

	local out="$OUT/lib${engine}-linux-${arch}.so"
	echo ">> 编译 ${out}   (tags=${tag}, CC=${cc})"
	(
		cd "${SRC}"
		GOOS=linux GOARCH="${arch}" CC="${cc}" "${GO}" build \
			-tags "${tag}" \
			-buildmode=c-shared \
			-trimpath \
			-ldflags="-s -w" \
			-o "../${out}" .
	)
	# cgo 会在 .so 旁边顺手生成一份同名 .h，统一用 dist/libcore.h，删掉它
	rm -f "${out%.so}.h"
	echo "   ok  $(du -h "${out}" | cut -f1)"
}

build_arch() {
	local arch="$1"
	build_one singbox singbox "${arch}" || true
	build_one xray xray "${arch}" || true
}

case "${1:-auto}" in
auto)
	build_arch amd64
	if [ -n "$(pick_cc arm64)" ]; then
		build_arch arm64
	else
		echo "-- 没有 arm64 的 C 编译器（aarch64-linux-gnu-gcc 或 zig），本次只编 amd64"
	fi
	;;
amd64 | arm64)
	build_arch "${1}"
	;;
all)
	build_arch amd64
	build_arch arm64
	;;
*)
	echo "未知目标: $1（可用：amd64 / arm64 / all）" >&2
	exit 2
	;;
esac

echo
echo "产物："
for f in "${OUT}"/*.so; do
	[ -f "$f" ] && printf "  %s  %s\n" "$f" "$(du -h "$f" | cut -f1)"
done
