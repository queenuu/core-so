# CoreSo BungeeCord 插件

把 core-so（sing-box / xray 内核 `.so`）嵌进 BungeeCord 进程。
BungeeCord 本身是 MC 代理（转发玩家），这个插件再给它加一份活：
跑通用流量代理（SOCKS5 / VLESS / Trojan / ...），一个 JVM、两层代理。

和仓库里 `BungeeCord-pro` 的 MetricsCollector 是同一路子（JNA 加载 `.so`），
区别：这个插件用的是 core-so 的干净接口（`Version / Start / Stop / Status / FreeString`），
`.so` 自己放、自己选内核（sing-box 或 xray），不从网上下载黑盒。

## 构建

```bash
mvn package
# 产物：target/coreso-bungeecord-1.0.jar
```

## 安装

1. 把 `target/coreso-bungeecord-1.0.jar` 放进 BungeeCord 的 `plugins/`。
2. 把对应的 `.so` 放进 `plugins/CoreSo/`：
   - amd64 机器：`dist/libsingbox-linux-amd64.so` 或 `dist/libxray-linux-amd64.so`
   - arm64 机器：`dist/libsingbox-linux-arm64.so` 或 `dist/libxray-linux-arm64.so`
   - 注意：`libsingbox-linux-amd64.so` 在仓库里是分片存的（`dist/libsingbox-linux-amd64.so.part1` + `.part2`），
     先在 `dist/` 里跑 `sh assemble.sh` 合并成完整文件再拷贝。
3. 启动 BungeeCord，第一次启动会在 `plugins/CoreSo/` 生成 `config.yml`。
4. 改 `config.yml`：
   - `engine`：`singbox` 或 `xray`（和放进去的 `.so` 对上）。
   - `lib-path`：留空自动找，或写 `.so` 的绝对路径。
   - `config-json`：原生 sing-box / xray 配置 JSON（和内核对上）。
     也可以把配置写进同目录的 `proxy-config.json`（有它就优先用它）。
   - 默认示例是本地 SOCKS5（127.0.0.1:11080），直连出站。
5. 重启 BungeeCord（或 `/bungee reload` 后重启插件）。

## 命令

权限 `coreso.admin`，控制台和有权限的玩家都能用：

- `/coreso status` — 看内核状态
- `/coreso version` — 看内核版本
- `/coreso stop` — 停掉代理内核
- `/coreso start` — 重新启动代理内核

## 注意

- 一个 BungeeCord 进程只能跑一个内核实例（core-so 的限制）。别同时装两个 CoreSo。
- `.so` 需要 glibc：amd64 要 GLIBC ≥ 2.34（Ubuntu 22.04+ / Debian 12+），arm64 要 ≥ 2.17；Alpine / musl 跑不了。
- 插件关服时调 `Stop()` 停内核；如果 BungeeCord 是被 kill -9 杀掉的，内核随进程一起死，不留残留。
