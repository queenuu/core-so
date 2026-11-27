//go:build !singbox && !xray

package engine

import (
	"context"
	"errors"
)

// 没有任何内核构建标签时编译这个空实现：
// 保证 `go build ./...` 在没有 -tags 的情况下也能通过，
// 并让误用的 .so 清楚地报错，而不是静默地什么都不做。
type noopEngine struct{}

func New() Engine { return &noopEngine{} }

func (e *noopEngine) Name() string { return "none" }

func (e *noopEngine) Version() string { return "unknown" }

func (e *noopEngine) Start(ctx context.Context, configJSON []byte) error {
	return errors.New("no engine compiled in: rebuild with -tags singbox or -tags xray")
}

func (e *noopEngine) Stop() error { return nil }
