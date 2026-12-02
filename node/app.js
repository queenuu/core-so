#!/usr/bin/env node
'use strict';
/**
 * core-so-paas — Node.js 版通用 PaaS 入口。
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
 * 入口自己解析 HTTP/1.1 请求头，命中隧道路径后整条 TCP 连接原样转交内核，
 * 所以 WebSocket 升级、XHTTP 的分块上传与长轮询下行都不需要额外处理。
 *
 * 环境变量见 README.md。
 */

const net = require('net');
const fs = require('fs');
const path = require('path');
const crypto = require('crypto');
const koffi = require('koffi');

const ROOT = path.resolve(__dirname, '..');
const DIST = path.join(ROOT, 'dist');
const INDEX = path.join(ROOT, 'web', 'index.html');
const BACKEND_HOST = '127.0.0.1';
const VLESS_PORT = 18080;
const TROJAN_PORT = 18081;
const XHTTP_PORT = 18082;
const MAX_HEADER = 64 * 1024;
const STARTED_AT = Date.now();
const LOOPBACK = new Set(['localhost', '127.0.0.1', '::1', '[::1]']);

// ---------------------------------------------------------------- 环境变量

function env(name, fallback) {
  const value = process.env[name];
  if (value === undefined || value.trim() === '') return fallback;
  return value.trim();
}

function normalizePath(name, fallback) {
  let value = env(name, fallback) || fallback;
  if (!value.startsWith('/')) value = '/' + value;
  value = value.replace(/\/+$/, '');
  return value || '/';
}

function fail(message) {
  console.error(`[core-so-paas] ${message}`);
  process.exit(1);
}

function loadSettings() {
  // ENGINE 优先，CORE_ENGINE / CORE 作为旧名继续兼容；值 s=singbox、x=xray
  let engine = (env('ENGINE') || env('CORE_ENGINE') || env('CORE', 's') || 's').toLowerCase();
  if (['s', 'sing-box', 'sing_box', 'sb'].includes(engine)) engine = 'singbox';
  else if (engine === 'x') engine = 'xray';
  if (!['singbox', 'xray'].includes(engine)) {
    fail(`ENGINE 只能是 s 或 x，收到: ${JSON.stringify(engine)}`);
  }

  const portText = env('PORT', '8080');
  const port = Number(portText);
  if (!Number.isInteger(port) || port <= 0 || port > 65535) {
    fail(`PORT 不是合法端口: ${JSON.stringify(portText)}`);
  }

  const vlessPath = normalizePath('VLESS_PATH', env('WS_PATH', '/vless'));
  const trojanPath = normalizePath('TROJAN_PATH', '/trojan');
  const xhttpPath = normalizePath('XHTTP_PATH', '/xhttp');

  let uuid = env('UUID');
  let generatedUuid = false;
  if (!uuid) {
    uuid = crypto.randomUUID();
    generatedUuid = true;
  } else if (!/^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$/i.test(uuid)) {
    fail(`UUID 不是合法 UUID: ${JSON.stringify(uuid)}`);
  }

  const trojanPassword = env('TROJAN_PASSWORD', uuid);

  let subKey = env('KEY') || env('SUB_KEY');
  let generatedKey = false;
  if (!subKey) {
    subKey = crypto.randomBytes(24).toString('base64url');
    generatedKey = true;
  }

  return {
    engine, port, vlessPath, trojanPath, xhttpPath, uuid, trojanPassword, subKey,
    generatedUuid, generatedKey, xhttpEnabled: engine === 'xray',
  };
}

// ---------------------------------------------------------------- 动态库

function archSuffix() {
  if (process.arch === 'x64') return 'amd64';
  if (process.arch === 'arm64') return 'arm64';
  return fail(`不支持的架构: ${process.arch}`);
}

class Core {
  constructor(engine) {
    const file = path.join(DIST, `lib${engine}-linux-${archSuffix()}.so`);
    this.path = file;
    this.engine = engine;
    const lib = koffi.load(file);
    this.Version = lib.func('Version', 'void*', []);
    this.Start = lib.func('Start', 'void*', ['str']);
    this.Stop = lib.func('Stop', 'void*', []);
    this.Status = lib.func('Status', 'void*', []);
    this.FreeString = lib.func('FreeString', 'void', ['void*']);
  }

  /** 调用库函数，把返回的 char* 解析成对象后立即 FreeString。 */
  call(fn, ...args) {
    const ptr = fn(...args);
    if (!ptr) return { ok: false, error: 'null pointer returned' };
    try {
      return JSON.parse(koffi.decode(ptr, 'char', -1));
    } finally {
      this.FreeString(ptr);
    }
  }

  version() { return this.call(this.Version); }
  status() { return this.call(this.Status); }
  start(config) { return this.call(this.Start, JSON.stringify(config)); }
  stop() { return this.call(this.Stop); }
}

// ---------------------------------------------------------------- 内核配置

function buildConfig(s) {
  if (s.engine === 'xray') {
    return {
      log: { loglevel: 'warning' },
      inbounds: [
        {
          tag: 'vless-ws',
          listen: BACKEND_HOST,
          port: VLESS_PORT,
          protocol: 'vless',
          settings: { clients: [{ id: s.uuid }], decryption: 'none' },
          streamSettings: { network: 'ws', wsSettings: { path: s.vlessPath } },
        },
        {
          tag: 'trojan-ws',
          listen: BACKEND_HOST,
          port: TROJAN_PORT,
          protocol: 'trojan',
          settings: { clients: [{ password: s.trojanPassword }] },
          streamSettings: { network: 'ws', wsSettings: { path: s.trojanPath } },
        },
        {
          tag: 'vless-xhttp',
          listen: BACKEND_HOST,
          port: XHTTP_PORT,
          protocol: 'vless',
          settings: { clients: [{ id: s.uuid, flow: '' }], decryption: 'none' },
          streamSettings: {
            network: 'xhttp',
            security: 'none',
            xhttpSettings: { host: '', path: s.xhttpPath, mode: 'packet-up' },
          },
          sniffing: { enabled: false },
        },
      ],
      outbounds: [{ protocol: 'freedom', tag: 'direct' }],
    };
  }
  return {
    log: { level: 'info', timestamp: true },
    inbounds: [
      {
        type: 'vless',
        tag: 'vless-in',
        listen: BACKEND_HOST,
        listen_port: VLESS_PORT,
        users: [{ uuid: s.uuid }],
        transport: { type: 'ws', path: s.vlessPath },
      },
      {
        type: 'trojan',
        tag: 'trojan-in',
        listen: BACKEND_HOST,
        listen_port: TROJAN_PORT,
        users: [{ password: s.trojanPassword }],
        transport: { type: 'ws', path: s.trojanPath },
        tls: { enabled: false },
      },
    ],
    outbounds: [{ type: 'direct', tag: 'direct' }],
  };
}

// ---------------------------------------------------------------- 订阅链接

function splitHost(value) {
  const raw = (value || '').trim();
  if (raw.startsWith('[')) {
    const end = raw.indexOf(']');
    if (end !== -1) {
      const host = raw.slice(1, end);
      const rest = raw.slice(end + 1);
      return [host, rest.startsWith(':') ? rest.slice(1) : ''];
    }
  }
  const first = raw.indexOf(':');
  if (first !== -1 && raw.indexOf(':', first + 1) === -1) {
    return [raw.slice(0, first), raw.slice(first + 1)];
  }
  return [raw, ''];
}

function subLinks(s, headers) {
  let [host, portText] = splitHost(headers.host || '');
  if (!host) {
    host = '127.0.0.1';
    portText = String(s.port);
  }
  const local = LOOPBACK.has(host.toLowerCase()) || host.toLowerCase().startsWith('127.');
  const port = portText || String(s.port);
  const qhost = encodeURIComponent(host);
  const tag = encodeURIComponent(`core-so-paas-${s.engine}`);
  const endpoint = () => (local
    ? [`${host}:${port}`, 'security=none']
    : [`${host}:443`, `security=tls&sni=${qhost}&alpn=http%2F1.1&fp=chrome`]);

  const links = [];
  let [addr, sec] = endpoint();
  links.push(`vless://${s.uuid}@${addr}?encryption=none&${sec}&type=ws`
    + `&host=${qhost}&path=${encodeURIComponent(s.vlessPath)}#${tag}-vless-ws`);

  [addr, sec] = endpoint();
  links.push(`trojan://${encodeURIComponent(s.trojanPassword)}@${addr}?${sec}&type=ws`
    + `&host=${qhost}&path=${encodeURIComponent(s.trojanPath)}#${tag}-trojan-ws`);

  if (s.xhttpEnabled) {
    [addr, sec] = endpoint();
    links.push(`vless://${s.uuid}@${addr}?encryption=none&${sec}&type=xhttp`
      + `&host=${qhost}&path=${encodeURIComponent(s.xhttpPath)}&mode=packet-up`
      + `#${tag}-vless-xhttp`);
  }
  return links;
}

// ---------------------------------------------------------------- HTTP

const REASONS = {
  200: 'OK', 400: 'Bad Request', 401: 'Unauthorized', 404: 'Not Found',
  405: 'Method Not Allowed', 501: 'Not Implemented', 502: 'Bad Gateway',
  503: 'Service Unavailable',
};

function responseBuffer(code, body, contentType = 'application/json; charset=utf-8') {
  const payload = Buffer.isBuffer(body) ? body : Buffer.from(String(body));
  const head = `HTTP/1.1 ${code} ${REASONS[code] || 'OK'}\r\n`
    + `Content-Type: ${contentType}\r\n`
    + `Content-Length: ${payload.length}\r\n`
    + 'Connection: close\r\n'
    + 'Server: core-so-paas\r\n\r\n';
  return Buffer.concat([Buffer.from(head, 'latin1'), payload]);
}

function sendJson(socket, code, body) {
  socket.end(responseBuffer(code, JSON.stringify(body)));
}

/** 只解析第一段请求头；返回 {method, path, query, headers, headBytes} 或 null。 */
function parseHead(buf) {
  const text = buf.toString('latin1');
  const lines = text.split('\r\n');
  const parts = lines[0].split(' ');
  if (parts.length < 3) return null;
  const headers = {};
  for (let i = 1; i < lines.length; i++) {
    const line = lines[i];
    if (!line || !line.includes(':')) continue;
    const idx = line.indexOf(':');
    headers[line.slice(0, idx).trim().toLowerCase()] = line.slice(idx + 1).trim();
  }
  const target = parts[1];
  const q = target.indexOf('?');
  return {
    method: parts[0].toUpperCase(),
    path: q < 0 ? target : target.slice(0, q),
    query: q < 0 ? '' : target.slice(q + 1),
    headers,
  };
}

function loadIndex() {
  try {
    return fs.readFileSync(INDEX);
  } catch (err) {
    console.warn(`[core-so-paas] 警告：读取 ${INDEX} 失败（${err.message}），/ 将返回健康检查 JSON`);
    return null;
  }
}

function health(s, core) {
  const status = core.status();
  const running = Boolean(status && status.running);
  const protocols = ['vless-ws', 'trojan-ws'];
  if (s.xhttpEnabled) protocols.push('vless-xhttp');
  return {
    code: running ? 200 : 503,
    body: {
      ok: running,
      app_lang: 'node',
      core: s.engine,
      protocols,
      vless_path: s.vlessPath,
      trojan_path: s.trojanPath,
      xhttp_path: s.xhttpEnabled ? s.xhttpPath : null,
      ws_path: s.vlessPath,
      uptime_seconds: Math.floor((Date.now() - STARTED_AT) / 1000),
      engine: core.version(),
      status,
    },
  };
}

function keyMatches(query, expected) {
  const given = new URLSearchParams(query).get('key') || '';
  const a = Buffer.from(given);
  const b = Buffer.from(expected);
  return a.length === b.length && crypto.timingSafeEqual(a, b);
}

/**
 * 把「已读到的请求头 + 连接里剩下的所有字节」原样送进内核端口，
 * 反向也原样送回客户端。WebSocket 与 XHTTP 都走这里。
 */
function pipeToBackend(socket, headBytes, rest, backendPort) {
  const backend = net.connect({ host: BACKEND_HOST, port: backendPort });
  const close = () => {
    socket.destroy();
    backend.destroy();
  };
  backend.on('connect', () => {
    backend.write(headBytes);
    if (rest && rest.length) backend.write(rest);
    socket.pipe(backend);
    backend.pipe(socket);
  });
  backend.on('error', close);
  socket.on('error', close);
  socket.on('close', () => backend.destroy());
  backend.on('close', () => socket.destroy());
}

function handleConnection(socket, ctx) {
  const { settings, core, index } = ctx;
  let buf = Buffer.alloc(0);
  let decided = false;

  socket.on('error', () => socket.destroy());

  const onData = (chunk) => {
    if (decided) return;
    buf = Buffer.concat([buf, chunk]);
    if (buf.length > MAX_HEADER) {
      socket.removeListener('data', onData);
      socket.end(responseBuffer(400, '{"ok":false,"error":"header too large"}'));
      return;
    }
    const idx = buf.indexOf('\r\n\r\n');
    if (idx < 0) return;

    decided = true;
    socket.pause();
    socket.removeListener('data', onData);
    const headBytes = buf.subarray(0, idx + 4);
    const rest = buf.subarray(idx + 4);

    const parsed = parseHead(headBytes);
    if (!parsed) {
      socket.end(responseBuffer(400, '{"ok":false,"error":"bad request"}'));
      return;
    }
    route(socket, parsed, headBytes, rest, ctx);
  };

  socket.on('data', onData);
}

function route(socket, parsed, headBytes, rest, ctx) {
  const { settings, core, index } = ctx;
  const { method, path: pathname, query, headers } = parsed;
  const isXhttp = pathname === settings.xhttpPath || pathname.startsWith(`${settings.xhttpPath}/`);

  if ((headers.upgrade || '').toLowerCase() === 'websocket') {
    if (pathname === settings.vlessPath) {
      return pipeToBackend(socket, headBytes, rest, VLESS_PORT);
    }
    if (pathname === settings.trojanPath) {
      return pipeToBackend(socket, headBytes, rest, TROJAN_PORT);
    }
    return sendJson(socket, 404, { ok: false, error: 'unknown ws path' });
  }

  if (isXhttp) {
    if (!settings.xhttpEnabled) {
      return sendJson(socket, 501, {
        ok: false, error: 'xhttp is only available with ENGINE=x',
      });
    }
    return pipeToBackend(socket, headBytes, rest, XHTTP_PORT);
  }

  if ((method === 'GET' || method === 'HEAD') && pathname === '/' && index) {
    const page = responseBuffer(200, index, 'text/html; charset=utf-8');
    if (method === 'HEAD') {
      const headEnd = page.indexOf('\r\n\r\n') + 4;
      return socket.end(page.subarray(0, headEnd));
    }
    return socket.end(page);
  }

  if ((method === 'GET' || method === 'HEAD') && (pathname === '/' || pathname === '/health')) {
    const result = health(settings, core);
    return socket.end(responseBuffer(result.code, JSON.stringify(result.body)));
  }

  if (method === 'GET' && pathname === '/sub') {
    if (!keyMatches(query, settings.subKey)) {
      return sendJson(socket, 401, { ok: false, error: 'bad key' });
    }
    const body = `${subLinks(settings, headers).join('\n')}\n`;
    return socket.end(responseBuffer(200, body, 'text/plain; charset=utf-8'));
  }

  return sendJson(socket, 404, { ok: false, error: 'not found' });
}

function main() {
  const settings = loadSettings();
  const core = new Core(settings.engine);

  console.log(`[core-so-paas] Node ${process.version} | core=${settings.engine} | ${core.path}`);
  console.log(`[core-so-paas] Version(): ${JSON.stringify(core.version())}`);

  const started = core.start(buildConfig(settings));
  console.log(`[core-so-paas] Start(): ${JSON.stringify(started)}`);
  if (!started.ok) fail('内核启动失败，退出');

  if (settings.generatedUuid) {
    console.log(`[core-so-paas] UUID（自动生成，未设置 UUID 环境变量）= ${settings.uuid}`);
  } else {
    console.log(`[core-so-paas] UUID = ${settings.uuid}`);
  }
  if (settings.generatedKey) {
    console.log(`[core-so-paas] KEY（自动生成，请保管好）= ${settings.subKey}`);
  } else {
    console.log(`[core-so-paas] KEY = ${settings.subKey}`);
  }
  console.log('[core-so-paas] 订阅路径 = /sub?key=<KEY>');

  const index = loadIndex();
  const ctx = { settings, core, index };

  const server = net.createServer((socket) => handleConnection(socket, ctx));
  server.on('error', (err) => fail(`监听失败: ${err.message}`));

  server.listen(settings.port, '0.0.0.0', () => {
    console.log(`[core-so-paas] 监听 0.0.0.0:${settings.port}`
      + ` | vless-ws ${settings.vlessPath} -> ${VLESS_PORT}`
      + ` | trojan-ws ${settings.trojanPath} -> ${TROJAN_PORT}`
      + ` | xhttp ${settings.xhttpEnabled ? `${settings.xhttpPath} -> ${XHTTP_PORT}` : '关闭（需要 ENGINE=x）'}`
      + ` | 首页=${index ? 'web/index.html' : '无（回退 JSON）'}`);
  });

  let stopping = false;
  const shutdown = (signalName) => {
    if (stopping) return;
    stopping = true;
    console.log(`[core-so-paas] 收到 ${signalName}，正在停止内核…`);
    console.log(`[core-so-paas] Stop(): ${JSON.stringify(core.stop())}`);
    server.close();
    process.exit(0);
  };
  process.on('SIGINT', () => shutdown('SIGINT'));
  process.on('SIGTERM', () => shutdown('SIGTERM'));
}

main();
