package com.daye.coreso;

import com.sun.jna.Native;
import com.sun.jna.Pointer;
import net.md_5.bungee.api.CommandSender;
import net.md_5.bungee.api.chat.TextComponent;
import net.md_5.bungee.api.plugin.Command;
import net.md_5.bungee.api.plugin.Plugin;
import net.md_5.bungee.config.Configuration;
import net.md_5.bungee.config.ConfigurationProvider;
import net.md_5.bungee.config.YamlConfiguration;

import java.io.File;
import java.io.IOException;
import java.io.InputStream;
import java.nio.charset.StandardCharsets;
import java.nio.file.Files;
import java.nio.file.Path;
import java.util.Locale;

/**
 * BungeeCord 插件：把 core-so（sing-box / xray 内核 .so）嵌进 BungeeCord 进程。
 *
 * 启动时加载 .so、调 Start() 跑代理；关闭时调 Stop() 停掉。
 * 和 BungeeCord 本身一样是代理，但这个是通用流量代理（SOCKS5 / VLESS / ...），
 * 不是 MC 玩家转发。两个活一个进程干。
 *
 * 配置见 plugins/CoreSo/config.yml。
 * .so 文件放进 plugins/CoreSo/（按系统架构自动选文件名，
 * 也可以在 config.yml 里用 lib-path 指定绝对路径）。
 */
public class CoreSoPlugin extends Plugin {

    private CoreLib lib;
    private volatile boolean running;
    private String configJson;
    private String engine;
    private String libPath;

    @Override
    public void onEnable() {
        try {
            loadConfig();
        } catch (IOException e) {
            getLogger().severe("读 config.yml 失败，插件不启动: " + e.getMessage());
            return;
        }
        Path libPath = resolveLibPath();
        if (libPath == null || !Files.exists(libPath)) {
            getLogger().severe("找不到 .so: " + (libPath == null ? "(未配置)" : libPath)
                    + "，把对应的 libsingbox- / libxray-linux-<arch>.so 放进 " + getDataFolder());
            return;
        }
        getLogger().info("加载 " + libPath);
        try {
            lib = Native.load(libPath.toString(), CoreLib.class);
        } catch (Throwable t) {
            getLogger().severe("加载 .so 失败: " + t);
            return;
        }
        getLogger().info("core-so 版本: " + take(lib.Version()));
        getProxy().getPluginManager().registerCommand(this, new CoreSoCommand());
        // Start() 可能耗时，放线程里做，别卡 BungeeCord 启动。
        new Thread(this::startEngine, "coreso-start").start();
    }

    @Override
    public void onDisable() {
        if (lib != null && running) {
            getLogger().info("停止 core-so: " + take(lib.Stop()));
            running = false;
        }
    }

    private void startEngine() {
        String result = take(lib.Start(configJson));
        getLogger().info("Start() 返回: " + result);
        running = result.contains("\"ok\":true") || result.contains("ok");
        if (running) {
            getLogger().info("core-so 已启动，状态: " + take(lib.Status()));
        } else {
            getLogger().severe("core-so 启动失败，请检查 config.yml 里的代理配置");
        }
    }

    /** 把库返回的 char* 读成 UTF-8 字符串，并立刻 FreeString 释放。 */
    private String take(Pointer p) {
        if (p == null) {
            return "{\"ok\":false,\"error\":\"null pointer returned\"}";
        }
        try {
            return p.getString(0, "UTF-8");
        } finally {
            lib.FreeString(p);
        }
    }

    private void loadConfig() throws IOException {
        if (!getDataFolder().exists()) {
            getDataFolder().mkdirs();
        }
        File configFile = new File(getDataFolder(), "config.yml");
        if (!configFile.exists()) {
            try (InputStream in = getResourceAsStream("config.yml")) {
                Files.copy(in, configFile.toPath());
            }
        }
        Configuration cfg = ConfigurationProvider.getProvider(YamlConfiguration.class).load(configFile);
        // 代理配置优先读同目录下的 proxy-config.json（原生 sing-box / xray 配置），
        // 没有就用 config.yml 里 inline 的 config-json。
        Path proxyConfig = getDataFolder().toPath().resolve("proxy-config.json");
        if (Files.exists(proxyConfig)) {
            configJson = Files.readString(proxyConfig, StandardCharsets.UTF_8);
            getLogger().info("代理配置来自 proxy-config.json");
        } else {
            configJson = cfg.getString("config-json", "");
            if (configJson.isEmpty()) {
                throw new IOException("config.yml 里没有 config-json，且无 proxy-config.json");
            }
        }
        // 记下 engine / lib-path 供 resolveLibPath 用
        engine = cfg.getString("engine", "singbox");
        libPath = cfg.getString("lib-path", "");
    }

    private Path resolveLibPath() {
        if (libPath != null && !libPath.isEmpty()) {
            return Path.of(libPath);
        }
        if (!engine.equals("singbox") && !engine.equals("xray")) {
            getLogger().severe("engine 必须是 singbox 或 xray，当前: " + engine);
            return null;
        }
        String arch = System.getProperty("os.arch").toLowerCase(Locale.ROOT);
        String suffix;
        switch (arch) {
            case "amd64":
            case "x86_64":
                suffix = "amd64";
                break;
            case "aarch64":
            case "arm64":
                suffix = "arm64";
                break;
            default:
                getLogger().severe("不支持的架构: " + arch);
                return null;
        }
        return getDataFolder().toPath().resolve("lib" + engine + "-linux-" + suffix + ".so");
    }

    private class CoreSoCommand extends Command {
        CoreSoCommand() {
            super("coreso", "coreso.admin");
        }

        @Override
        public void execute(CommandSender sender, String[] args) {
            if (lib == null) {
                sender.sendMessage(new TextComponent("§cCoreSo 未加载（.so 没找到或加载失败）。"));
                return;
            }
            if (args.length == 0 || args[0].equalsIgnoreCase("status")) {
                sender.sendMessage(new TextComponent("§aCoreSo 状态: " + take(lib.Status())));
                return;
            }
            if (args[0].equalsIgnoreCase("version")) {
                sender.sendMessage(new TextComponent("§aCoreSo 版本: " + take(lib.Version())));
                return;
            }
            if (args[0].equalsIgnoreCase("stop")) {
                sender.sendMessage(new TextComponent("§e停止 core-so: " + take(lib.Stop())));
                running = false;
                return;
            }
            if (args[0].equalsIgnoreCase("start")) {
                if (running) {
                    sender.sendMessage(new TextComponent("§eCoreSo 已在运行，先 /coreso stop 再启动。"));
                    return;
                }
                new Thread(CoreSoPlugin.this::startEngine, "coreso-start").start();
                sender.sendMessage(new TextComponent("§a正在启动 core-so……"));
                return;
            }
            sender.sendMessage(new TextComponent("§e用法: /coreso [status|version|start|stop]"));
        }
    }
}
