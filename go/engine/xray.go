//go:build xray

package engine

import (
	"bytes"
	"context"
	"sync"

	"github.com/xtls/xray-core/core"
	"github.com/xtls/xray-core/infra/conf/serial"

	// 注册全部协议 / 传输 / 特性（VMess/VLESS/Trojan/Shadowsocks/QUIC/…）。
	_ "github.com/xtls/xray-core/main/distro/all"
)

const engineName = "xray"

type xrayEngine struct {
	mu   sync.Mutex
	inst core.Server
}

// New 由构建标签决定返回哪个内核（见 singbox.go / xray.go / none.go）。
func New() Engine { return &xrayEngine{} }

func (e *xrayEngine) Name() string { return engineName }

func (e *xrayEngine) Version() string { return core.Version() }

func (e *xrayEngine) Start(ctx context.Context, configJSON []byte) error {
	e.mu.Lock()
	defer e.mu.Unlock()

	config, err := serial.LoadJSONConfig(bytes.NewReader(configJSON))
	if err != nil {
		return err
	}
	instance, err := core.New(config)
	if err != nil {
		return err
	}
	if err = instance.Start(); err != nil {
		_ = instance.Close()
		return err
	}
	e.inst = instance
	return nil
}

func (e *xrayEngine) Stop() error {
	e.mu.Lock()
	defer e.mu.Unlock()
	if e.inst == nil {
		return nil
	}
	err := e.inst.Close()
	e.inst = nil
	return err
}
