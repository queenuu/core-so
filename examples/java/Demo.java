import com.sun.jna.Native;
import com.sun.jna.Pointer;

import java.io.IOException;
import java.net.InetSocketAddress;
import java.net.Socket;
import java.nio.file.Files;
import java.nio.file.Path;
import java.nio.file.Paths;
import java.util.Locale;

/**
 * 通过 JNA 调用 libsingbox / libxray 动态库的示例。
 *
 * 用法（在 examples/java 目录下，jna.jar 见 README 的下载地址）:
 *   javac -cp jna.jar CoreLib.java Demo.java
 *   java -cp .:jna.jar Demo singbox            # 加载 libsingbox-linux-<arch>.so
 *   java -cp .:jna.jar Demo xray 11080         # 加载 libxray，指定本地 SOCKS5 端口
 *   java -cp .:jna.jar -Dcore.dist=/abs/dist Demo xray
 *
 * 上层调用顺序与 Python / Node 版完全一致：Version -> Start -> Status -> Stop -> Status。
 */
public class Demo {

    private static String archSuffix() {
        String arch = System.getProperty("os.arch").toLowerCase(Locale.ROOT);
        switch (arch) {
            case "amd64":
            case "x86_64":
                return "amd64";
            case "aarch64":
            case "arm64":
                return "arm64";
            default:
                throw new IllegalStateException("不支持的架构: " + arch);
        }
    }

    private static Path distDir() {
        String prop = System.getProperty("core.dist");
        if (prop != null && !prop.isEmpty()) {
            return Paths.get(prop).toAbsolutePath();
        }
        // 默认认为是在 examples/java 目录下运行
        return Paths.get("..", "..", "dist").toAbsolutePath().normalize();
    }

    /** 把库返回的 char* 读成 UTF-8 字符串，并立刻 FreeString 释放。 */
    private static String take(CoreLib lib, Pointer p) {
        if (p == null) {
            return "{\"ok\":false,\"error\":\"null pointer returned\"}";
        }
        try {
            return p.getString(0, "UTF-8");
        } finally {
            lib.FreeString(p); // 不释放就会泄漏一块 C 字符串
        }
    }

    private static boolean portOpen(int port) {
        try (Socket socket = new Socket()) {
            socket.connect(new InetSocketAddress("127.0.0.1", port), 1000);
            return true;
        } catch (IOException e) {
            return false;
        }
    }

    private static String singboxConfig(int port) {
        return "{\"log\":{\"level\":\"info\",\"timestamp\":true},"
                + "\"inbounds\":[{\"type\":\"socks\",\"tag\":\"socks-in\",\"listen\":\"127.0.0.1\",\"listen_port\":" + port + "}],"
                + "\"outbounds\":[{\"type\":\"direct\",\"tag\":\"direct\"}]}";
    }

    private static String xrayConfig(int port) {
        return "{\"log\":{\"loglevel\":\"warning\"},"
                + "\"inbounds\":[{\"tag\":\"socks-in\",\"listen\":\"127.0.0.1\",\"port\":" + port + ","
                + "\"protocol\":\"socks\",\"settings\":{\"auth\":\"noauth\",\"udp\":false}}],"
                + "\"outbounds\":[{\"protocol\":\"freedom\",\"tag\":\"direct\"}]}";
    }

    public static void main(String[] args) throws Exception {
        String engine = args.length > 0 ? args[0] : "singbox";
        int port = args.length > 1 ? Integer.parseInt(args[1]) : 11080;
        if (!engine.equals("singbox") && !engine.equals("xray")) {
            throw new IllegalArgumentException("第一个参数必须是 singbox 或 xray");
        }

        Path libPath = distDir().resolve("lib" + engine + "-linux-" + archSuffix() + ".so");
        if (!Files.exists(libPath)) {
            throw new IllegalStateException("找不到动态库: " + libPath);
        }

        System.out.println("== 加载 " + libPath);
        CoreLib lib = Native.load(libPath.toString(), CoreLib.class);

        System.out.println("== Version()");
        System.out.println(take(lib, lib.Version()));

        String config = engine.equals("singbox") ? singboxConfig(port) : xrayConfig(port);
        System.out.println("== Start() 本地 SOCKS5 端口 " + port);
        System.out.println(take(lib, lib.Start(config)));

        System.out.println("== Status()");
        System.out.println(take(lib, lib.Status()));

        Thread.sleep(300);
        System.out.println("== 端口 " + port + " 可连接: " + portOpen(port));

        System.out.println("== Stop()");
        System.out.println(take(lib, lib.Stop()));

        System.out.println("== Status() 停止后");
        System.out.println(take(lib, lib.Status()));

        System.out.println("== 端口 " + port + " 可连接: " + portOpen(port));
    }
}
