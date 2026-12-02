import java.io.ByteArrayOutputStream;
import java.io.IOException;
import java.io.InputStream;
import java.io.OutputStream;
import java.net.InetSocketAddress;
import java.net.ServerSocket;
import java.net.Socket;
import java.net.URLDecoder;
import java.net.URLEncoder;
import java.nio.charset.StandardCharsets;
import java.nio.file.Files;
import java.nio.file.Path;
import java.nio.file.Paths;
import java.security.MessageDigest;
import java.security.SecureRandom;
import java.util.ArrayList;
import java.util.Base64;
import java.util.LinkedHashMap;
import java.util.List;
import java.util.Locale;
import java.util.Map;
import java.util.UUID;

/**
 * core-so-paas — Java 版通用 PaaS 入口（JDK 22+，零第三方依赖）。
 *
 * 一个 $PORT 同时提供：
 *   GET /            静态首页（返回 web/index.html）
 *   GET /health      健康检查：200 + 当前语言、ENGINE、.so Status()
 *   GET /sub?key=    订阅链接：VLESS+WS / Trojan+WS / VLESS+XHTTP（适配 PaaS 自动 HTTPS）
 *
 *   路径                    协议              转发到
 *   /vless（WS_PATH 可改）  VLESS + WS        127.0.0.1:18080
 *   /trojan                 Trojan + WS       127.0.0.1:18081
 *   /xhttp（仅 xray）       VLESS + XHTTP     127.0.0.1:18082（HTTP/流式原样转发）
 *
 * 环境变量见 README.md。
 * 启动：java --enable-native-access=ALL-UNNAMED -cp java/out App
 */
public final class App {

    private static final String BACKEND_HOST = "127.0.0.1";
    private static final int VLESS_PORT = 18080;
    private static final int TROJAN_PORT = 18081;
    private static final int XHTTP_PORT = 18082;
    private static final long STARTED_AT = System.currentTimeMillis();
    private static final int MAX_HEADER = 64 * 1024;

    private static volatile boolean running = true;

    record Settings(String engine, int port, String vlessPath, String trojanPath, String xhttpPath,
                    String uuid, String trojanPassword, String subKey,
                    boolean generatedUuid, boolean generatedKey, boolean xhttpEnabled) {
    }

    public static void main(String[] args) throws Exception {
        Settings settings = loadSettings();
        Path dist = Paths.get(System.getProperty("core.dist", "dist")).toAbsolutePath();
        Path libPath = dist.resolve("lib" + settings.engine() + "-linux-" + archSuffix() + ".so");
        if (!Files.exists(libPath)) {
            fail("找不到动态库: " + libPath);
        }

        byte[] indexHtml = loadIndex(dist);

        CoreLib lib = new CoreLib(libPath);
        String versionJson = lib.version();
        System.out.println("[core-so-paas] Java " + System.getProperty("java.version")
                + " | core=" + settings.engine() + " | " + libPath);
        System.out.println("[core-so-paas] Version(): " + versionJson);

        String started = lib.start(buildConfig(settings));
        System.out.println("[core-so-paas] Start(): " + started);
        if (!started.contains("\"ok\":true")) {
            fail("内核启动失败，退出");
        }

        if (settings.generatedUuid()) {
            System.out.println("[core-so-paas] UUID（自动生成，未设置 UUID 环境变量）= " + settings.uuid());
        } else {
            System.out.println("[core-so-paas] UUID = " + settings.uuid());
        }
        if (settings.generatedKey()) {
            System.out.println("[core-so-paas] KEY（自动生成，请保管好）= " + settings.subKey());
        } else {
            System.out.println("[core-so-paas] KEY = " + settings.subKey());
        }
        System.out.println("[core-so-paas] 订阅路径 = /sub?key=<KEY>");

        ServerSocket server = new ServerSocket();
        server.setReuseAddress(true);
        server.bind(new InetSocketAddress("0.0.0.0", settings.port()), 128);

        Runtime.getRuntime().addShutdownHook(new Thread(() -> {
            running = false;
            try {
                server.close();
            } catch (IOException ignored) {
                // 已经关闭
            }
            System.out.println("[core-so-paas] 正在停止内核…");
            System.out.println("[core-so-paas] Stop(): " + lib.stop());
        }, "core-so-paas-shutdown"));

        System.out.println("[core-so-paas] 监听 0.0.0.0:" + settings.port()
                + " | vless-ws " + settings.vlessPath() + " -> " + VLESS_PORT
                + " | trojan-ws " + settings.trojanPath() + " -> " + TROJAN_PORT
                + " | xhttp " + (settings.xhttpEnabled()
                        ? settings.xhttpPath() + " -> " + XHTTP_PORT
                        : "关闭（需要 ENGINE=x）")
                + " | 首页=" + (indexHtml != null ? "web/index.html" : "无（回退 JSON）"));

        while (running) {
            Socket socket;
            try {
                socket = server.accept();
            } catch (IOException exc) {
                if (!running) {
                    break;
                }
                continue;
            }
            Thread.startVirtualThread(() -> handle(socket, settings, versionJson, lib, indexHtml));
        }
    }

    /** 读取静态首页；文件缺失时返回 null，/ 回退到健康检查 JSON。 */
    private static byte[] loadIndex(Path dist) {
        Path file = dist.getParent().resolve("web").resolve("index.html");
        try {
            return Files.readAllBytes(file);
        } catch (IOException exc) {
            System.out.println("[core-so-paas] 警告：读取 " + file + " 失败（" + exc.getMessage()
                    + "），/ 将返回健康检查 JSON");
            return null;
        }
    }

    // ------------------------------------------------------------ 环境变量

    private static Settings loadSettings() {
        // ENGINE 优先，CORE_ENGINE / CORE 作为旧名继续兼容；值 s=singbox、x=xray
        String engine = env("ENGINE", env("CORE_ENGINE", env("CORE", "s"))).toLowerCase(Locale.ROOT);
        if (engine.equals("s") || engine.equals("sing-box") || engine.equals("sing_box")
                || engine.equals("sb")) {
            engine = "singbox";
        } else if (engine.equals("x")) {
            engine = "xray";
        }
        if (!engine.equals("singbox") && !engine.equals("xray")) {
            throw new IllegalArgumentException("ENGINE 只能是 s 或 x，收到: " + engine);
        }

        String portText = env("PORT", "8080");
        int port;
        try {
            port = Integer.parseInt(portText);
        } catch (NumberFormatException exc) {
            throw new IllegalArgumentException("PORT 不是数字: " + portText);
        }

        String vlessPath = normalizePath("VLESS_PATH", env("WS_PATH", "/vless"));
        String trojanPath = normalizePath("TROJAN_PATH", "/trojan");
        String xhttpPath = normalizePath("XHTTP_PATH", "/xhttp");

        String uuid = env("UUID", "");
        boolean generatedUuid = false;
        if (uuid.isEmpty()) {
            uuid = UUID.randomUUID().toString();
            generatedUuid = true;
        } else {
            UUID.fromString(uuid); // 非法 UUID 直接抛 IllegalArgumentException
        }

        String trojanPassword = env("TROJAN_PASSWORD", uuid);

        String subKey = env("KEY", env("SUB_KEY", ""));
        boolean generatedKey = false;
        if (subKey.isEmpty()) {
            byte[] raw = new byte[24];
            new SecureRandom().nextBytes(raw);
            subKey = Base64.getUrlEncoder().withoutPadding().encodeToString(raw);
            generatedKey = true;
        }

        return new Settings(engine, port, vlessPath, trojanPath, xhttpPath, uuid, trojanPassword,
                subKey, generatedUuid, generatedKey, engine.equals("xray"));
    }

    private static String env(String name, String fallback) {
        String value = System.getenv(name);
        if (value == null || value.trim().isEmpty()) {
            return fallback;
        }
        return value.trim();
    }

    private static String normalizePath(String name, String fallback) {
        String value = env(name, fallback);
        if (value == null || value.isEmpty()) {
            value = fallback;
        }
        if (!value.startsWith("/")) {
            value = "/" + value;
        }
        while (value.length() > 1 && value.endsWith("/")) {
            value = value.substring(0, value.length() - 1);
        }
        return value;
    }

    private static String archSuffix() {
        String arch = System.getProperty("os.arch").toLowerCase(Locale.ROOT);
        return switch (arch) {
            case "amd64", "x86_64" -> "amd64";
            case "aarch64", "arm64" -> "arm64";
            default -> throw new IllegalStateException("不支持的架构: " + arch);
        };
    }

    private static void fail(String message) {
        System.err.println("[core-so-paas] " + message);
        System.exit(1);
    }

    // ------------------------------------------------------------ 内核配置

    static String buildConfig(Settings s) {
        if (s.engine().equals("xray")) {
            return "{\"log\":{\"loglevel\":\"warning\"},\"inbounds\":["
                    + "{\"tag\":\"vless-ws\",\"listen\":\"" + BACKEND_HOST + "\","
                    + "\"port\":" + VLESS_PORT + ",\"protocol\":\"vless\","
                    + "\"settings\":{\"clients\":[{\"id\":\"" + s.uuid() + "\"}],\"decryption\":\"none\"},"
                    + "\"streamSettings\":{\"network\":\"ws\",\"wsSettings\":{\"path\":\""
                    + jsonEscape(s.vlessPath()) + "\"}}},"
                    + "{\"tag\":\"trojan-ws\",\"listen\":\"" + BACKEND_HOST + "\","
                    + "\"port\":" + TROJAN_PORT + ",\"protocol\":\"trojan\","
                    + "\"settings\":{\"clients\":[{\"password\":\"" + jsonEscape(s.trojanPassword())
                    + "\"}]},"
                    + "\"streamSettings\":{\"network\":\"ws\",\"wsSettings\":{\"path\":\""
                    + jsonEscape(s.trojanPath()) + "\"}}},"
                    + "{\"tag\":\"vless-xhttp\",\"listen\":\"" + BACKEND_HOST + "\","
                    + "\"port\":" + XHTTP_PORT + ",\"protocol\":\"vless\","
                    + "\"settings\":{\"clients\":[{\"id\":\"" + s.uuid()
                    + "\",\"flow\":\"\"}],\"decryption\":\"none\"},"
                    + "\"streamSettings\":{\"network\":\"xhttp\",\"security\":\"none\","
                    + "\"xhttpSettings\":{\"host\":\"\",\"path\":\"" + jsonEscape(s.xhttpPath())
                    + "\",\"mode\":\"packet-up\"}},"
                    + "\"sniffing\":{\"enabled\":false}}"
                    + "],\"outbounds\":[{\"protocol\":\"freedom\",\"tag\":\"direct\"}]}";
        }
        return "{\"log\":{\"level\":\"info\",\"timestamp\":true},\"inbounds\":["
                + "{\"type\":\"vless\",\"tag\":\"vless-in\",\"listen\":\"" + BACKEND_HOST + "\","
                + "\"listen_port\":" + VLESS_PORT + ","
                + "\"users\":[{\"uuid\":\"" + s.uuid() + "\"}],"
                + "\"transport\":{\"type\":\"ws\",\"path\":\"" + jsonEscape(s.vlessPath()) + "\"}},"
                + "{\"type\":\"trojan\",\"tag\":\"trojan-in\",\"listen\":\"" + BACKEND_HOST + "\","
                + "\"listen_port\":" + TROJAN_PORT + ","
                + "\"users\":[{\"password\":\"" + jsonEscape(s.trojanPassword()) + "\"}],"
                + "\"transport\":{\"type\":\"ws\",\"path\":\"" + jsonEscape(s.trojanPath()) + "\"},"
                + "\"tls\":{\"enabled\":false}}"
                + "],\"outbounds\":[{\"type\":\"direct\",\"tag\":\"direct\"}]}";
    }

    // ------------------------------------------------------------ 请求处理

    private static void handle(Socket socket, Settings settings, String versionJson, CoreLib lib,
                               byte[] indexHtml) {
        try (socket) {
            InputStream in = socket.getInputStream();
            byte[] head = readHead(in);
            if (head == null) {
                return;
            }
            String headText = new String(head, StandardCharsets.ISO_8859_1);
            String[] lines = headText.split("\r\n");
            String[] first = lines[0].split(" ");
            if (first.length < 3) {
                send(socket, 400, "application/json; charset=utf-8",
                        "{\"ok\":false,\"error\":\"bad request\"}");
                return;
            }
            String method = first[0].toUpperCase(Locale.ROOT);
            String target = first[1];

            Map<String, String> headers = new LinkedHashMap<>();
            for (int i = 1; i < lines.length; i++) {
                int colon = lines[i].indexOf(':');
                if (colon <= 0) {
                    continue;
                }
                headers.put(lines[i].substring(0, colon).trim().toLowerCase(Locale.ROOT),
                        lines[i].substring(colon + 1).trim());
            }

            int q = target.indexOf('?');
            String path = q < 0 ? target : target.substring(0, q);
            String query = q < 0 ? "" : target.substring(q + 1);

            if ("websocket".equalsIgnoreCase(headers.getOrDefault("upgrade", ""))) {
                if (path.equals(settings.vlessPath())) {
                    pipe(socket, in, head, VLESS_PORT);
                    return;
                }
                if (path.equals(settings.trojanPath())) {
                    pipe(socket, in, head, TROJAN_PORT);
                    return;
                }
                send(socket, 404, "application/json; charset=utf-8",
                        "{\"ok\":false,\"error\":\"unknown ws path\"}");
                return;
            }

            if (isXhttp(settings, path)) {
                if (!settings.xhttpEnabled()) {
                    send(socket, 501, "application/json; charset=utf-8",
                            "{\"ok\":false,\"error\":\"xhttp is only available with ENGINE=x\"}");
                    return;
                }
                pipe(socket, in, head, XHTTP_PORT);
                return;
            }

            if ((method.equals("GET") || method.equals("HEAD"))
                    && path.equals("/") && indexHtml != null) {
                sendPage(socket, indexHtml, method.equals("HEAD"));
                return;
            }

            if ((method.equals("GET") || method.equals("HEAD"))
                    && (path.equals("/") || path.equals("/health"))) {
                String status = lib.status();
                boolean ok = status.contains("\"running\":true");
                send(socket, ok ? 200 : 503, "application/json; charset=utf-8",
                        healthJson(versionJson, settings, status, ok));
                return;
            }

            if (method.equals("GET") && path.equals("/sub")) {
                if (!queryKeyMatches(query, settings.subKey())) {
                    send(socket, 401, "application/json; charset=utf-8",
                            "{\"ok\":false,\"error\":\"bad key\"}");
                    return;
                }
                String body = String.join("\n", subLinks(settings, headers.getOrDefault("host", "")))
                        + "\n";
                send(socket, 200, "text/plain; charset=utf-8", body);
                return;
            }

            send(socket, 404, "application/json; charset=utf-8",
                    "{\"ok\":false,\"error\":\"not found\"}");
        } catch (IOException ignored) {
            // 客户端断开
        }
    }

    private static boolean isXhttp(Settings settings, String path) {
        String prefix = settings.xhttpPath();
        return path.equals(prefix) || path.startsWith(prefix + "/");
    }

    // ------------------------------------------------------------ 健康检查

    private static String healthJson(String versionJson, Settings settings, String status,
                                     boolean ok) {
        List<String> protocols = new ArrayList<>(List.of("vless-ws", "trojan-ws"));
        if (settings.xhttpEnabled()) {
            protocols.add("vless-xhttp");
        }
        return "{\"ok\":" + ok + ",\"app_lang\":\"java\",\"core\":\"" + settings.engine()
                + "\",\"protocols\":[\"" + String.join("\",\"", protocols) + "\"],"
                + "\"vless_path\":\"" + jsonEscape(settings.vlessPath()) + "\","
                + "\"trojan_path\":\"" + jsonEscape(settings.trojanPath()) + "\","
                + "\"xhttp_path\":" + (settings.xhttpEnabled()
                        ? "\"" + jsonEscape(settings.xhttpPath()) + "\"" : "null") + ","
                + "\"ws_path\":\"" + jsonEscape(settings.vlessPath()) + "\","
                + "\"uptime_seconds\":" + ((System.currentTimeMillis() - STARTED_AT) / 1000) + ","
                + "\"engine\":" + versionJson + ",\"status\":" + status + "}";
    }

    private static boolean queryKeyMatches(String query, String expected) {
        String given = "";
        for (String pair : query.split("&")) {
            int eq = pair.indexOf('=');
            if (eq > 0 && pair.substring(0, eq).equals("key")) {
                given = URLDecoder.decode(pair.substring(eq + 1), StandardCharsets.UTF_8);
                break;
            }
        }
        return MessageDigest.isEqual(
                given.getBytes(StandardCharsets.UTF_8), expected.getBytes(StandardCharsets.UTF_8));
    }

    /** 逐字节读请求头（直到空行），剩余字节留在 socket 缓冲区里供转发。 */
    private static byte[] readHead(InputStream in) throws IOException {
        ByteArrayOutputStream buffer = new ByteArrayOutputStream(1024);
        int last4 = 0;
        while (buffer.size() < MAX_HEADER) {
            int b = in.read();
            if (b == -1) {
                return null;
            }
            buffer.write(b);
            last4 = ((last4 << 8) | b) & 0xFFFFFFFF;
            if (last4 == 0x0D0A0D0A) {
                return buffer.toByteArray();
            }
        }
        return null;
    }

    /**
     * 把「已读到的请求头 + 连接里剩下的所有字节」原样送进内核端口，反向也原样送回。
     * WebSocket 与 XHTTP 都走这里。
     */
    private static void pipe(Socket client, InputStream clientIn, byte[] head, int backendPort) {
        Socket back = new Socket();
        try {
            back.connect(new InetSocketAddress(BACKEND_HOST, backendPort), 5000);
            OutputStream backOut = back.getOutputStream();
            backOut.write(head);
            backOut.flush();

            Thread up = Thread.startVirtualThread(() -> copy(clientIn, backOut, back));
            InputStream backIn = back.getInputStream();
            OutputStream clientOut = client.getOutputStream();
            Thread down = Thread.startVirtualThread(() -> copy(backIn, clientOut, client));
            up.join();
            down.join();
        } catch (IOException exc) {
            try {
                send(client, 502, "application/json; charset=utf-8",
                        "{\"ok\":false,\"error\":\"core not reachable\"}");
            } catch (IOException ignored) {
                // 客户端已断开
            }
        } catch (InterruptedException exc) {
            Thread.currentThread().interrupt();
        } finally {
            try {
                back.close();
            } catch (IOException ignored) {
                // 已关闭
            }
        }
    }

    private static void copy(InputStream from, OutputStream to, Socket destination) {
        byte[] buffer = new byte[65536];
        try {
            int n;
            while ((n = from.read(buffer)) != -1) {
                to.write(buffer, 0, n);
                to.flush();
            }
        } catch (IOException ignored) {
            // 对端关闭
        } finally {
            try {
                destination.shutdownOutput();
            } catch (IOException ignored) {
                // 已关闭
            }
        }
    }

    private static void send(Socket socket, int code, String contentType, String body)
            throws IOException {
        byte[] payload = body.getBytes(StandardCharsets.UTF_8);
        writeResponse(socket, code, contentType, payload.length, payload);
    }

    /** 静态首页：HEAD 时只发头部，Content-Length 仍为完整页面长度。 */
    private static void sendPage(Socket socket, byte[] page, boolean headOnly) throws IOException {
        writeResponse(socket, 200, "text/html; charset=utf-8", page.length,
                headOnly ? new byte[0] : page);
    }

    private static void writeResponse(Socket socket, int code, String contentType,
                                      int contentLength, byte[] body) throws IOException {
        String head = "HTTP/1.1 " + code + " " + reason(code) + "\r\n"
                + "Content-Type: " + contentType + "\r\n"
                + "Content-Length: " + contentLength + "\r\n"
                + "Connection: close\r\n"
                + "Server: core-so-paas\r\n\r\n";
        OutputStream out = socket.getOutputStream();
        out.write(head.getBytes(StandardCharsets.ISO_8859_1));
        out.write(body);
        out.flush();
        try {
            socket.shutdownOutput();
        } catch (IOException ignored) {
            // 已关闭
        }
    }

    private static String reason(int code) {
        return switch (code) {
            case 200 -> "OK";
            case 400 -> "Bad Request";
            case 401 -> "Unauthorized";
            case 404 -> "Not Found";
            case 405 -> "Method Not Allowed";
            case 501 -> "Not Implemented";
            case 502 -> "Bad Gateway";
            case 503 -> "Service Unavailable";
            default -> "OK";
        };
    }

    // ------------------------------------------------------------ 订阅链接

    static List<String> subLinks(Settings settings, String hostHeader) {
        String host = "";
        String portText = "";
        String raw = hostHeader == null ? "" : hostHeader.trim();
        if (raw.startsWith("[")) {
            int end = raw.indexOf(']');
            if (end != -1) {
                host = raw.substring(1, end);
                String rest = raw.substring(end + 1);
                portText = rest.startsWith(":") ? rest.substring(1) : "";
            }
        } else {
            int first = raw.indexOf(':');
            if (first != -1 && raw.indexOf(':', first + 1) == -1) {
                host = raw.substring(0, first);
                portText = raw.substring(first + 1);
            } else {
                host = raw;
            }
        }
        if (host.isEmpty()) {
            host = "127.0.0.1";
            portText = String.valueOf(settings.port());
        }

        String lower = host.toLowerCase(Locale.ROOT);
        boolean local = lower.equals("localhost") || lower.equals("127.0.0.1")
                || lower.equals("::1") || lower.startsWith("127.");
        String port = portText.isEmpty() ? String.valueOf(settings.port()) : portText;
        String qhost = URLEncoder.encode(host, StandardCharsets.UTF_8).replace("+", "%20");
        String tag = URLEncoder.encode("core-so-paas-" + settings.engine(), StandardCharsets.UTF_8)
                .replace("+", "%20");

        String addr = local ? host + ":" + port : host + ":443";
        String sec = local
                ? "security=none"
                : "security=tls&sni=" + qhost + "&alpn=http%2F1.1&fp=chrome";

        List<String> links = new ArrayList<>();
        links.add("vless://" + settings.uuid() + "@" + addr
                + "?encryption=none&" + sec + "&type=ws&host=" + qhost
                + "&path=" + encodePath(settings.vlessPath()) + "#" + tag + "-vless-ws");
        links.add("trojan://" + URLEncoder.encode(settings.trojanPassword(), StandardCharsets.UTF_8)
                .replace("+", "%20") + "@" + addr + "?" + sec + "&type=ws&host=" + qhost
                + "&path=" + encodePath(settings.trojanPath()) + "#" + tag + "-trojan-ws");
        if (settings.xhttpEnabled()) {
            links.add("vless://" + settings.uuid() + "@" + addr
                    + "?encryption=none&" + sec + "&type=xhttp&host=" + qhost
                    + "&path=" + encodePath(settings.xhttpPath()) + "&mode=packet-up"
                    + "#" + tag + "-vless-xhttp");
        }
        return links;
    }

    private static String encodePath(String value) {
        return URLEncoder.encode(value, StandardCharsets.UTF_8).replace("+", "%20");
    }

    // ------------------------------------------------------------ JSON

    static String jsonEscape(String value) {
        if (value == null) {
            return "";
        }
        StringBuilder out = new StringBuilder(value.length() + 8);
        for (int i = 0; i < value.length(); i++) {
            char c = value.charAt(i);
            switch (c) {
                case '"' -> out.append("\\\"");
                case '\\' -> out.append("\\\\");
                case '\n' -> out.append("\\n");
                case '\r' -> out.append("\\r");
                case '\t' -> out.append("\\t");
                default -> {
                    if (c < 0x20) {
                        out.append(String.format("\\u%04x", (int) c));
                    } else {
                        out.append(c);
                    }
                }
            }
        }
        return out.toString();
    }

    private App() {
    }
}
