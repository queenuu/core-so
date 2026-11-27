# sing-box / xray-core 双内核 `.so` 动态库

把 **sing-box** 和 **xray-core** 分别编译成两个 C-ABI 动态库，供 Python / Node.js / Java（以及任何能调 C 的语言）直接加载：

| 文件 | 内置内核 | 说明 |
|---|---|---|
| `dist/libsingbox-linux-amd64.so` | sing-box v1.14.4 | 41.1 MB |
| `dist/libxray-linux-amd64.so` | xray-core 26.3.27 | 38.9 MB |
| `dist/libsingbox-linux-arm64.so` | sing-box v1.14.4 | 38.7 MB |
| `dist/libxray-linux-arm64.so` | xray-core 26.3.27 | 36.7 MB |
| `dist/libcore.h` | — | 两个库共用的 C 头文件 |

两个库**导出完全相同的 5 个符号**，上层代码一行不用改，只换加载的 `.so` 文件名就能从 sing-box 换到 xray（反之亦然）。这是"分开编译两个同接口 `.so`"的方案：比把两个内核塞进同一个 `.so` 更小、依赖互不干扰、单个内核出问题不会拖累另一个。

---

## 1. 目录结构

```
core-so/
├── dist/                     编译产物
│   ├── libcore.h             两个库共用的 C 头文件
│   ├── libsingbox-linux-amd64.so
│   ├── libxray-linux-amd64.so
│   ├── libsingbox-linux-arm64.so
│   └── libxray-linux-arm64.so
├── go/                       Go 源码（一个模块，靠构建标签切换内核）
│   ├── go.mod / go.sum
│   ├── main.go               cgo 导出层（Start / Stop / Status / Version / FreeString）
│   ├── api/api.go            单实例生命周期、线程安全、统一 JSON 返回
│   └── engine/
│       ├── engine.go         Engine 接口 + 版本读取
│       ├── singbox.go        //go:build singbox   ← 只在 -tags singbox 时编译
│       ├── xray.go           //go:build xray      ← 只在 -tags xray 时编译
│       └── none.go           没给标签时的空实现（避免误编出"什么都没有"的库）
├── examples/
│   ├── python/demo.py        ctypes（标准库，无依赖）
│   ├── node/demo.js          koffi
│   └── java/
│       ├── CoreLib.java      JNA 接口定义
│       ├── Demo.java         JNA 版示例
│       └── DemoFFM.java      JDK 22+ FFM 版示例（零第三方依赖）
├── tests/e2e_test.py         端到端自测（13 项断言，真正开端口 + SOCKS5 握手）
├── build.sh                  一键编译（amd64 / arm64 / 全部）
└── README.md
```

---

## 2. 接口规范

```c
char *Version(void);              /* 内核名称 + 版本 */
char *Start(char *configJSON);    /* 用该内核原生 JSON 配置启动 */
char *Stop(void);                 /* 停止并释放端口/连接/协程 */
char *Status(void);               /* 当前运行状态 */
void  FreeString(char *s);        /* 释放上面返回的字符串 */
```

**规则**

* 返回值都是以 `\0` 结尾的 UTF-8 JSON 字符串，内存由 Go 侧分配；**调用方读完必须调 `FreeString()`**，否则每次调用泄漏一块内存（三种语言的示例都演示了正确释放）。
* 所有函数内部有 `sync.Mutex`，**线程安全**；同一时刻只允许一个内核实例运行。
* `Start()` 时若已有实例在跑，直接返回错误并提示先调 `Stop()`（不会静默覆盖）。
* `Stop()` 可以重复调用，不会报错；重复调用时 `stopped=false`。
* 内核内部 panic 会被捕获成 `{"ok":false,"error":"panic: ..."}`，**不会让宿主进程崩溃**。
* 内核日志走 `stderr`（sing-box 默认 info，xray 默认 warning），不会污染返回的 JSON。

**返回的 JSON**

```jsonc
// Version()
{"ok":true,"engine":"sing-box","version":"v1.14.4","abi":1,"go":"go1.27.4","platform":"linux/amd64"}
{"ok":true,"engine":"xray","version":"26.3.27","abi":1,"go":"go1.27.4","platform":"linux/amd64"}

// Start()
{"ok":true,"engine":"sing-box","running":true,"started_at":"2026-11-26T23:11:18+08:00"}
{"ok":false,"engine":"sing-box","error":"engine already running, call Stop() first"}
{"ok":false,"engine":"sing-box","error":"empty config"}
{"ok":false,"engine":"xray","error":"infra/conf/serial: failed to read config file at line 1 char 1"}

// Status()
{"ok":true,"engine":"xray","running":true,"uptime_seconds":12,"started_at":"..."}
{"ok":true,"engine":"xray","running":false}

// Stop()
{"ok":true,"engine":"xray","running":false,"stopped":true,"uptime_seconds":12}
{"ok":true,"engine":"xray","running":false,"stopped":false,"note":"engine was not running"}
```

`Start()` 收的就是该内核**原生格式**的 JSON 配置（sing-box 的 `inbounds/outbounds/route/...`，xray 的 `inbounds/outbounds/routing/...`），没有自定义封装层，所以官方文档里的任何配置都能直接传。

---

## 3. 编译

### 环境要求

* Go **1.26+**（xray-core 26.3.27 要求 go 1.26；本文所用 Go 1.27.4）
* 任意 C 编译器（`buildmode=c-shared` 必须走 cgo 外部链接）：`gcc`、`clang` 或 **zig 的 `zig cc`**
* 不需要装 OpenSSL/系统库，两个内核的依赖都由 Go 模块管理

### 一键编译

```bash
./build.sh            # 编 amd64；本机有 arm64 交叉编译器时顺带编 arm64
./build.sh amd64
./build.sh arm64
./build.sh all
```

`build.sh` 会自动挑编译器（`gcc` → `clang` → `zig cc`），也可显式指定：

```bash
CC=/usr/bin/gcc ./build.sh amd64
CC_ARM64=aarch64-linux-gnu-gcc ./build.sh arm64
ZIG=/opt/zig ./build.sh arm64          # 用 zig 交叉编译 arm64
```

底层就是两条命令（`go/` 目录下）：

```bash
# sing-box
CGO_ENABLED=1 go build -tags singbox -buildmode=c-shared -trimpath -ldflags="-s -w" \
    -o ../dist/libsingbox-linux-amd64.so .

# xray-core
CGO_ENABLED=1 go build -tags xray -buildmode=c-shared -trimpath -ldflags="-s -w" \
    -o ../dist/libxray-linux-amd64.so .

# arm64 交叉编译（zig 自带 libc，不用装 aarch64-linux-gnu-gcc）
GOOS=linux GOARCH=arm64 CC="zig cc -target aarch64-linux-gnu" \
    go build -tags singbox -buildmode=c-shared ... -o ../dist/libsingbox-linux-arm64.so .
```

**构建标签说明**：`-tags singbox` 只编译 `engine/singbox.go`（只链入 sing-box），`-tags xray` 只编译 `engine/xray.go`（只链入 xray-core）。两个标签同时给或都不给都会失败/给出空实现，保证不会出现"以为装了 A 其实编的是 B"。

> 首次编译 xray-core 在 2 核 1.5GB 的机器上需要 10 分钟以上，建议 `-p 1` 限制并行，否则容易 OOM；已编译过的包会被 cache，第二次只需要链接时间（约 1~1.5 分钟）。

---

## 4. 三种语言怎么跑

### Python（标准库 ctypes，零依赖）

```bash
cd examples/python
python3 demo.py singbox          # 默认端口 11080
python3 demo.py xray 11080
python3 demo.py --lib /path/to/libxray-linux-arm64.so xray
```

`demo.py` 用 `platform.machine()` 自动选 `amd64` / `arm64`，依次调 `Version()` → `Start()` → `Status()` → 检查端口 → `Stop()`，每次返回都调 `FreeString()`。

### Node.js（koffi）

```bash
cd examples/node
npm install                     # 装 koffi（带预编译二进制，不需要 node-gyp）
node demo.js singbox
node demo.js xray 11080
```

`demo.js` 用 `process.arch` 选架构。**关键点**：koffi 的 `char*` 返回值会被自动转成 JS 字符串、丢掉指针，无法释放；所以这里把返回值声明成 `void*`，再用 `koffi.decode(ptr, 'char', -1)` 读到 NUL，最后 `FreeString(ptr)`。

### Java（JNA，JDK 8+）

```bash
cd examples/java
curl -LO https://repo1.maven.org/maven2/net/java/dev/jna/jna/5.17.0/jna-5.17.0.jar
javac -cp jna.jar CoreLib.java Demo.java
java -cp .:jna.jar Demo singbox            # 端口 11080
java -cp .:jna.jar Demo xray 11080
java -cp .:jna.jar -Dcore.dist=/abs/dist Demo xray   # 自定义 dist 路径
```

`CoreLib.java` 是 JNA 接口（`Pointer Version(); Pointer Start(String); ...`），`Demo.java` 里每次 `p.getString(0,"UTF-8")` 之后立刻 `FreeString(p)`。JDK 24+ 会提示受限方法警告，加 `--enable-native-access=ALL-UNNAMED` 即可消除。

### Java（JDK 22+ FFM，不需要 JNA）

```bash
cd examples/java
javac DemoFFM.java
java --enable-native-access=ALL-UNNAMED DemoFFM singbox
java --enable-native-access=ALL-UNNAMED DemoFFM xray 11080
```

`DemoFFM.java` 用 JDK 自带的 `java.lang.foreign`（`Linker.downcallHandle` + `SymbolLookup.libraryLookup`），效果与 JNA 版完全一致，只是不依赖任何第三方 jar。

---

## 5. 实测结果（真实运行，不是只编译）

编译机：Linux x86_64，2 核 / 1.5GB 内存，Go 1.27.4 + zig cc 0.17.1（沙箱里没有 gcc），glibc 2.41。

`python3 tests/e2e_test.py`（13 项断言，对每个内核各跑一遍）：

| 检查项 | sing-box | xray |
|---|---|---|
| `Version()` 返回内核名/版本/平台 | ✔ v1.14.4 | ✔ 26.3.27 |
| 非法 JSON 被拒绝（不崩溃） | ✔ | ✔ |
| 空配置被拒绝 | ✔ | ✔ |
| `Start()` 返回 `running:true` | ✔ | ✔ |
| 端口进入监听 | ✔ 127.0.0.1:11500 | ✔ 127.0.0.1:11510 |
| **SOCKS5 握手成功**（真的是代理入站） | ✔ | ✔ |
| 运行中重复 `Start()` 被拒绝并提示 Stop() | ✔ | ✔ |
| `Status()` 返回 running + uptime | ✔ | ✔ |
| `Stop()` 后端口释放 | ✔ | ✔ |
| `Status()` 返回 not running | ✔ | ✔ |
| 重复 `Stop()` 安全 | ✔ | ✔ |
| Stop 后可再次 Start 同一端口 | ✔ | ✔ |

三种语言调用示例同样**逐个真机跑过**（amd64，两个内核各一遍，结果一致）：

| 语言/绑定 | sing-box | xray |
|---|---|---|
| Python 3.12 `ctypes` | ✔ | ✔ |
| Node.js 22.14 + koffi 2.16 | ✔ | ✔ |
| Java 25 + JNA 5.17 | ✔ | ✔ |
| Java 25 + FFM（`--enable-native-access`） | ✔ | ✔ |

**未实测项（如实说明）**：

* **arm64 的两个 `.so` 只编译成功、没有运行验证**——编译机是 x86_64，沙箱里没有 qemu，无法执行 aarch64 代码。已用 ELF 头确认产物是 `ELF64 / machine=AArch64 / type=SHARED`，接口代码与 amd64 完全同一份源码，但"能在 arm64 上跑起来"这一点需要你在真机（树莓派、ARM 云主机、M 系列 Mac 的 Linux 容器）上确认。
* 只测了 SOCKS5 入站这一条最小链路；其它协议（VMess/VLESS/Trojan/Shadowsocks/TUN 等）没有逐个跑，但走的是上游原生配置解析，理论上没有任何裁剪。

---

## 6. 注意事项

1. **一定要 `FreeString()`**。返回的字符串是 Go 用 `C.CString`（malloc）分配的，Python 的 `ctypes.string_at` / Java 的 `getString` 只是拷贝，不会释放原内存。
2. **一个 `.so` 同时只有一个实例**。要换配置就先 `Stop()` 再 `Start()`；进程退出前最好也调一次 `Stop()`，否则端口要等进程结束才释放。
3. **不要 `dlclose` 后继续调用**。Go 运行时在 `dlopen` 时初始化，卸载库会让 Go 的线程/信号处理失效；正确做法是只 `Stop()`，别卸载，或每次都用新进程。
4. **日志在 stderr**。想让日志进入自己的 log 系统，把进程 stderr 重定向即可（示例里为了干净在输出中过滤了内核日志行）。
5. **`Status()` 的 `uptime_seconds` 是整个库实例的运行时长**，不是内核内部某个连接的时长。
6. TUN 类入站需要 root / `NET_ADMIN` 能力，这是内核本身的要求，与本库无关。
7. **系统兼容性（glibc 依赖）**：两个库都只依赖 `libc.so.6`，没有第三方 .so。
   - `linux-amd64` 版本最高用到 `GLIBC_2.34`，需要发行版 glibc ≥ 2.34（Ubuntu 22.04+、Debian 12+、CentOS Stream 9+、RHEL 9+）。
   - `linux-arm64` 版本最高用到 `GLIBC_2.17`，兼容面更宽（Ubuntu 20.04 arm64、Debian 11 arm64 等）。
   - **Alpine / musl 系不能用**（需要 glibc）。老系统（如 CentOS 7，glibc 2.17 的 x86_64 版本）也不行，这种情况用 zig 以 `-target x86_64-linux-gnu.2.17` 重新交叉编译即可。
