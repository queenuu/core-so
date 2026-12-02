# core-so-paas — 通用 PaaS 镜像
#
# 只装一种运行时（默认 Python）：
#   docker build --build-arg APP_LANG=python -t core-so-paas:py .
#   docker build --build-arg APP_LANG=node   -t core-so-paas:node .
#   docker build --build-arg APP_LANG=java   -t core-so-paas:java .
# 三种都装（镜像更大）：
#   docker build --build-arg APP_LANG=all    -t core-so-paas:all .
#
# 运行：
#   docker run -p 8080:8080 -e CORE=singbox -e UUID=<uuid> -e SUB_KEY=<key> core-so-paas:py
FROM debian:bookworm-slim

ARG APP_LANG=python
ARG NODE_VERSION=22.14.0
ARG TEMURIN_JDK=25

ENV DEBIAN_FRONTEND=noninteractive \
    APP_LANG=${APP_LANG} \
    PORT=8080 \
    CORE=singbox \
    WS_PATH=/ws

# 基础工具 + 按 APP_LANG 安装运行时。glibc（bookworm）与 .so 匹配，不用 Alpine/musl。
RUN set -eux; \
    apt-get update; \
    apt-get install -y --no-install-recommends ca-certificates curl xz-utils; \
    rm -rf /var/lib/apt/lists/*; \
    arch="$(dpkg --print-architecture)"; \
    if [ "$APP_LANG" = "python" ] || [ "$APP_LANG" = "all" ]; then \
        apt-get update; \
        apt-get install -y --no-install-recommends python3; \
        rm -rf /var/lib/apt/lists/*; \
    fi; \
    if [ "$APP_LANG" = "node" ] || [ "$APP_LANG" = "all" ]; then \
        case "$arch" in \
            amd64) narch=x64 ;; \
            arm64) narch=arm64 ;; \
            *) echo "不支持的架构: $arch" >&2; exit 1 ;; \
        esac; \
        curl -fsSL "https://nodejs.org/dist/v${NODE_VERSION}/node-v${NODE_VERSION}-linux-${narch}.tar.xz" \
            | tar -xJ -C /usr/local --strip-components=1; \
        node -v; \
    fi; \
    if [ "$APP_LANG" = "java" ] || [ "$APP_LANG" = "all" ]; then \
        case "$arch" in \
            amd64) jarch=x64 ;; \
            arm64) jarch=aarch64 ;; \
            *) echo "不支持的架构: $arch" >&2; exit 1 ;; \
        esac; \
        mkdir -p /opt/jdk; \
        curl -fsSL "https://api.adoptium.net/v3/binary/latest/${TEMURIN_JDK}/ga/linux/${jarch}/jdk/hotspot/normal/eclipse" \
            -o /tmp/jdk.tar.gz; \
        tar -xzf /tmp/jdk.tar.gz -C /opt/jdk --strip-components=1; \
        rm /tmp/jdk.tar.gz; \
        ln -sf /opt/jdk/bin/java /usr/local/bin/java; \
        ln -sf /opt/jdk/bin/javac /usr/local/bin/javac; \
        java -version; \
    fi

WORKDIR /app
COPY . /app

RUN set -eux; \
    test -f web/index.html; \
    chmod +x start.sh dist/assemble.sh; \
    bash dist/assemble.sh; \
    if [ "$APP_LANG" = "node" ] || [ "$APP_LANG" = "all" ]; then \
        cd node && npm install --omit=dev; \
    fi; \
    if [ "$APP_LANG" = "java" ] || [ "$APP_LANG" = "all" ]; then \
        mkdir -p java/out; \
        javac -d java/out java/CoreLib.java java/App.java; \
    fi

EXPOSE 8080
CMD ["./start.sh"]
