/*
 * libcore.h — sing-box / xray-core 动态库统一 C-ABI 头文件
 *
 * libsingbox-linux-amd64.so 与 libxray-linux-amd64.so 导出完全相同的 5 个符号，
 * 上层代码只需更换加载的 .so 文件名，调用方式不变。
 *
 * 所有返回值为 char*（以 '\0' 结尾的 UTF-8 JSON 字符串），内存由 Go 侧用 C.CString 分配，
 * 调用方读完内容后 **必须** 调用 FreeString() 释放，否则会内存泄漏。
 * 所有函数都是线程安全的（内部 sync.Mutex），同一时刻只允许一个内核实例运行。
 *
 * 返回的 JSON 结构：
 *   Version()        {"ok":true,"engine":"sing-box","version":"v1.14.4","abi":1,"go":"go1.27.4","platform":"linux/amd64"}
 *   Start(config)    {"ok":true,"engine":"sing-box","running":true,"started_at":"2026-11-26T23:30:00+08:00"}
 *                    {"ok":false,"engine":"sing-box","error":"..."}
 *   Status()         {"ok":true,"engine":"sing-box","running":true,"uptime_seconds":12,"started_at":"..."}
 *   Stop()           {"ok":true,"engine":"sing-box","running":false,"stopped":true,"uptime_seconds":12}
 *                    {"ok":true,"engine":"sing-box","running":false,"stopped":false,"note":"engine was not running"}
 */

#ifndef LIBCORE_H
#define LIBCORE_H

#ifdef __cplusplus
extern "C" {
#endif

/* 返回本库内置内核的名称与版本，永久有效，需 FreeString()。 */
extern char *Version(void);

/* 启动内核。
 * configJSON: 该内核原生格式的 JSON 配置字符串（UTF-8，NUL 结尾）。
 * 若已有实例在运行，返回 {"ok":false,"error":"engine already running, call Stop() first"}。
 */
extern char *Start(char *configJSON);

/* 停止当前内核并释放端口/连接/协程，可安全地重复调用，需 FreeString()。 */
extern char *Stop(void);

/* 查询运行状态，需 FreeString()。 */
extern char *Status(void);

/* 释放由本库返回的字符串。传入 NULL 安全。 */
extern void FreeString(char *s);

#ifdef __cplusplus
}
#endif

#endif /* LIBCORE_H */
