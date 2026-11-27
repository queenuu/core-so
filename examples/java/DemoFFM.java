import java.lang.foreign.Arena;
import java.lang.foreign.FunctionDescriptor;
import java.lang.foreign.Linker;
import java.lang.foreign.MemorySegment;
import java.lang.foreign.SymbolLookup;
import java.lang.foreign.ValueLayout;
import java.io.IOException;
import java.lang.invoke.MethodHandle;
import java.net.InetSocketAddress;
import java.net.Socket;
import java.nio.file.Path;
import java.nio.file.Paths;
import java.util.Locale;

/**
 * 可选方案：用 JDK 22+ 的 Foreign Function &amp; Memory API（FFM）调用同一个 .so，
 * 不需要任何第三方依赖（不用 JNA）。
 *
 * 编译与运行（JDK 22 及以上；JDK 24+ 建议加上 --enable-native-access）:
 *   javac DemoFFM.java
 *   java --enable-native-access=ALL-UNNAMED DemoFFM singbox
 *   java --enable-native-access=ALL-UNNAMED DemoFFM xray 11080
 *
 * 本类与 Demo.java 的行为完全一致，只是把 JNA 换成了 JDK 自带的 FFM。
 */
public class DemoFFM {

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
        return Paths.get("..", "..", "dist").toAbsolutePath().normalize();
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

    public static void main(String[] args) throws Throwable {
        String engine = args.length > 0 ? args[0] : "singbox";
        int port = args.length > 1 ? Integer.parseInt(args[1]) : 11080;
        if (!engine.equals("singbox") && !engine.equals("xray")) {
            throw new IllegalArgumentException("第一个参数必须是 singbox 或 xray");
        }

        Path libPath = distDir().resolve("lib" + engine + "-linux-" + archSuffix() + ".so");
        System.out.println("== 加载 " + libPath);

        Linker linker = Linker.nativeLinker();
        SymbolLookup lib = SymbolLookup.libraryLookup(libPath, Arena.global());

        MethodHandle version = linker.downcallHandle(
                lib.find("Version").orElseThrow(),
                FunctionDescriptor.of(ValueLayout.ADDRESS));
        MethodHandle start = linker.downcallHandle(
                lib.find("Start").orElseThrow(),
                FunctionDescriptor.of(ValueLayout.ADDRESS, ValueLayout.ADDRESS));
        MethodHandle stop = linker.downcallHandle(
                lib.find("Stop").orElseThrow(),
                FunctionDescriptor.of(ValueLayout.ADDRESS));
        MethodHandle status = linker.downcallHandle(
                lib.find("Status").orElseThrow(),
                FunctionDescriptor.of(ValueLayout.ADDRESS));
        MethodHandle freeString = linker.downcallHandle(
                lib.find("FreeString").orElseThrow(),
                FunctionDescriptor.ofVoid(ValueLayout.ADDRESS));

        System.out.println("== Version()");
        System.out.println(take(freeString, (MemorySegment) version.invoke()));

        String config = engine.equals("singbox") ? singboxConfig(port) : xrayConfig(port);
        System.out.println("== Start() 本地 SOCKS5 端口 " + port);
        try (Arena arena = Arena.ofConfined()) {
            MemorySegment cfg = arena.allocateFrom(config);
            System.out.println(take(freeString, (MemorySegment) start.invoke(cfg)));
        }

        System.out.println("== Status()");
        System.out.println(take(freeString, (MemorySegment) status.invoke()));

        Thread.sleep(300);
        System.out.println("== 端口 " + port + " 可连接: " + portOpen(port));

        System.out.println("== Stop()");
        System.out.println(take(freeString, (MemorySegment) stop.invoke()));

        System.out.println("== Status() 停止后");
        System.out.println(take(freeString, (MemorySegment) status.invoke()));

        System.out.println("== 端口 " + port + " 可连接: " + portOpen(port));
    }

    /** 读取 NUL 结尾的 C 字符串，然后调用 FreeString 释放。 */
    private static String take(MethodHandle freeString, MemorySegment ptr) throws Throwable {
        if (ptr == null || ptr.address() == 0) {
            return "{\"ok\":false,\"error\":\"null pointer returned\"}";
        }
        try {
            return ptr.reinterpret(Long.MAX_VALUE).getString(0);
        } finally {
            freeString.invoke(ptr);
        }
    }
}
