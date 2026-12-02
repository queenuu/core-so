import java.lang.foreign.Arena;
import java.lang.foreign.FunctionDescriptor;
import java.lang.foreign.Linker;
import java.lang.foreign.MemorySegment;
import java.lang.foreign.SymbolLookup;
import java.lang.foreign.ValueLayout;
import java.lang.invoke.MethodHandle;
import java.nio.file.Path;
import java.util.Arrays;

/**
 * libsingbox / libxray 的 JDK 22+ FFM（Foreign Function &amp; Memory）封装。
 *
 * 两个 .so 导出完全相同的 5 个符号，所以这一个类既能绑 sing-box 也能绑 xray。
 * 返回值是以 NUL 结尾的 char*（JSON 字符串），读完必须调用 FreeString 释放。
 *
 * 需要 JDK 22 及以上；JDK 24+ 启动时加 --enable-native-access=ALL-UNNAMED。
 */
public final class CoreLib implements AutoCloseable {

    private static final Linker LINKER = Linker.nativeLinker();

    private final Arena arena;
    private final MethodHandle version;
    private final MethodHandle start;
    private final MethodHandle stop;
    private final MethodHandle status;
    private final MethodHandle freeString;

    public CoreLib(Path libPath) {
        this.arena = Arena.ofShared();
        SymbolLookup lib = SymbolLookup.libraryLookup(libPath, arena);
        this.version = downcall(lib, "Version", FunctionDescriptor.of(ValueLayout.ADDRESS));
        this.start = downcall(lib, "Start",
                FunctionDescriptor.of(ValueLayout.ADDRESS, ValueLayout.ADDRESS));
        this.stop = downcall(lib, "Stop", FunctionDescriptor.of(ValueLayout.ADDRESS));
        this.status = downcall(lib, "Status", FunctionDescriptor.of(ValueLayout.ADDRESS));
        this.freeString = downcall(lib, "FreeString",
                FunctionDescriptor.ofVoid(ValueLayout.ADDRESS));
    }

    private static MethodHandle downcall(SymbolLookup lib, String name, FunctionDescriptor fd) {
        MemorySegment symbol = lib.find(name).orElseThrow(
                () -> new UnsatisfiedLinkError("找不到符号: " + name));
        return LINKER.downcallHandle(symbol, fd);
    }

    public String version() {
        return invoke(version);
    }

    public String start(String configJson) {
        try (Arena confined = Arena.ofConfined()) {
            MemorySegment config = confined.allocateFrom(configJson);
            return invoke(start, config);
        }
    }

    public String stop() {
        return invoke(stop);
    }

    public String status() {
        return invoke(status);
    }

    private String invoke(MethodHandle handle, MemorySegment... args) {
        try {
            MemorySegment ptr = (MemorySegment) handle.invokeWithArguments(Arrays.asList(args));
            return take(ptr);
        } catch (Throwable t) {
            return error(t);
        }
    }

    /** 读取 NUL 结尾的 C 字符串，然后调用 FreeString 释放。 */
    private String take(MemorySegment ptr) {
        if (ptr == null || ptr.address() == 0) {
            return error("null pointer returned");
        }
        try {
            return ptr.reinterpret(Long.MAX_VALUE).getString(0);
        } catch (Throwable t) {
            return error(t);
        } finally {
            try {
                freeString.invoke(ptr);
            } catch (Throwable ignored) {
                // FreeString 失败无法补救；吞掉以免影响返回值
            }
        }
    }

    private static String error(Object detail) {
        return "{\"ok\":false,\"error\":\"" + App.jsonEscape(String.valueOf(detail)) + "\"}";
    }

    @Override
    public void close() {
        arena.close();
    }
}
