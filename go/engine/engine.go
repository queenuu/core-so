package engine

import (
	"context"
	"runtime/debug"
)

// Engine 是一个内核的抽象。两个 .so 各自只编译实现其中一个实现体，
// 通过构建标签 singbox / xray 选择，对外表现完全一致。
type Engine interface {
	// Name 返回内核名称，例如 "sing-box" / "xray"。
	Name() string
	// Version 返回内核版本号。
	Version() string
	// Start 用 JSON 配置启动内核。调用方保证同一时刻只有一个实例在运行。
	Start(ctx context.Context, configJSON []byte) error
	// Stop 停止内核并释放其占用的资源。
	Stop() error
}

// moduleVersion 从构建信息里读出依赖模块的真实版本号：
// 以库的方式嵌入时，上游自带的 Version 变量通常是 "unknown"，
// 而模块版本会写进二进制的 build info 里。
func moduleVersion(path string) string {
	if info, ok := debug.ReadBuildInfo(); ok {
		for _, dep := range info.Deps {
			if dep.Path == path && dep.Version != "" && dep.Version != "(devel)" {
				return dep.Version
			}
		}
	}
	return "unknown"
}
