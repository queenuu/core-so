// Package api 实现两个 .so 共用的那套 C-ABI 语义：
// 单实例生命周期（Start / Stop / Status）、版本查询，以及统一的 JSON 返回格式。
package api

import (
	"context"
	"encoding/json"
	"fmt"
	"runtime"
	"strings"
	"sync"
	"time"

	"coreco/engine"
)

// ABIVersion 是 C 接口的版本号，接口不兼容变更时递增。
const ABIVersion = 1

var (
	mu      sync.Mutex
	inst    = engine.New()
	running bool
	since   time.Time
)

func engineName() string { return inst.Name() }

// reply 把 map 编码成 JSON 字符串；编码失败也要给出一个合法 JSON。
func reply(fields map[string]any) string {
	if _, ok := fields["ok"]; !ok {
		fields["ok"] = true
	}
	if _, ok := fields["engine"]; !ok {
		fields["engine"] = engineName()
	}
	data, err := json.Marshal(fields)
	if err != nil {
		return `{"ok":false,"error":"failed to encode result"}`
	}
	return string(data)
}

// Version 返回当前 .so 内置的内核名称与版本。
func Version() string {
	return reply(map[string]any{
		"version":  inst.Version(),
		"abi":      ABIVersion,
		"go":       runtime.Version(),
		"platform": runtime.GOOS + "/" + runtime.GOARCH,
	})
}

// Start 用该内核的 JSON 配置启动内核。已有实例在运行时直接拒绝，必须先 Stop()。
func Start(configJSON string) (result string) {
	mu.Lock()
	defer mu.Unlock()

	defer func() {
		if r := recover(); r != nil {
			// 内核内部 panic 不能让宿主进程（Python/Node/Java）崩掉
			running = false
			result = reply(map[string]any{"ok": false, "error": fmt.Sprintf("panic: %v", r)})
		}
	}()

	if running {
		return reply(map[string]any{
			"ok":    false,
			"error": "engine already running, call Stop() first",
		})
	}
	if strings.TrimSpace(configJSON) == "" {
		return reply(map[string]any{"ok": false, "error": "empty config"})
	}
	if err := inst.Start(context.Background(), []byte(configJSON)); err != nil {
		return reply(map[string]any{"ok": false, "error": err.Error()})
	}
	running = true
	since = time.Now()
	return reply(map[string]any{
		"ok":         true,
		"running":    true,
		"started_at": since.Format(time.RFC3339),
	})
}

// Stop 停止正在运行的内核并释放资源。没有在运行时返回成功但 stopped=false。
func Stop() (result string) {
	mu.Lock()
	defer mu.Unlock()

	defer func() {
		if r := recover(); r != nil {
			result = reply(map[string]any{"ok": false, "error": fmt.Sprintf("panic: %v", r)})
		}
	}()

	if !running {
		return reply(map[string]any{
			"ok":      true,
			"running": false,
			"stopped": false,
			"note":    "engine was not running",
		})
	}
	if err := inst.Stop(); err != nil {
		// 关闭出错也认为实例已经不可用，状态归零，避免卡在 running
		running = false
		return reply(map[string]any{"ok": false, "error": err.Error(), "running": false})
	}
	running = false
	uptime := time.Since(since).Seconds()
	since = time.Time{}
	return reply(map[string]any{
		"ok":             true,
		"running":        false,
		"stopped":        true,
		"uptime_seconds": int(uptime),
	})
}

// Status 返回当前运行状态。
func Status() string {
	mu.Lock()
	defer mu.Unlock()

	fields := map[string]any{"running": running}
	if running {
		fields["uptime_seconds"] = int(time.Since(since).Seconds())
		fields["started_at"] = since.Format(time.RFC3339)
	}
	return reply(fields)
}
