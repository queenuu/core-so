//go:build singbox

package engine

import (
	"context"
	"sync"

	box "github.com/sagernet/sing-box"
	"github.com/sagernet/sing-box/include"
	"github.com/sagernet/sing-box/option"
)

const engineName = "sing-box"

type singBoxEngine struct {
	mu  sync.Mutex
	box *box.Box
}

// New 由构建标签决定返回哪个内核（见 singbox.go / xray.go / none.go）。
func New() Engine { return &singBoxEngine{} }

func (e *singBoxEngine) Name() string { return engineName }

func (e *singBoxEngine) Version() string {
	return moduleVersion("github.com/sagernet/sing-box")
}

func (e *singBoxEngine) Start(ctx context.Context, configJSON []byte) error {
	e.mu.Lock()
	defer e.mu.Unlock()

	// include.Context 把全部协议（inbound/outbound/endpoint/dns/service…）注册进 context，
	// 不注册的话配置里的协议类型会报 "unknown type"。
	ctx = include.Context(ctx)

	var opts option.Options
	if err := opts.UnmarshalJSONContext(ctx, configJSON); err != nil {
		return err
	}
	instance, err := box.New(box.Options{Context: ctx, Options: opts})
	if err != nil {
		return err
	}
	if err = instance.Start(); err != nil {
		// 启动失败时把已经建立起来的资源收掉，避免端口 / socket 泄漏
		_ = instance.Close()
		return err
	}
	e.box = instance
	return nil
}

func (e *singBoxEngine) Stop() error {
	e.mu.Lock()
	defer e.mu.Unlock()
	if e.box == nil {
		return nil
	}
	err := e.box.Close()
	e.box = nil
	return err
}
