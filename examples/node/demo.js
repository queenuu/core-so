#!/usr/bin/env node
/**
 * 通过 koffi 调用 libsingbox / libxray 动态库的示例。
 *
 * 用法:
 *   npm install
 *   node demo.js singbox            # 加载 libsingbox-linux-<arch>.so
 *   node demo.js xray               # 加载 libxray-linux-<arch>.so
 *   node demo.js singbox 11080      # 指定本地 SOCKS5 端口
 *   node demo.js --lib /path/x.so singbox
 *
 * 与 Python 版调用顺序完全一致：Version -> Start -> Status -> Stop -> Status。
 * 关键点：库返回的是 Go 侧 malloc 出来的 char*，koffi 必须以 void* 接收，
 * 自己 decode 成字符串后调用 FreeString 释放，不能让 koffi 自动转成 JS string 而丢掉指针。
 */
'use strict';

const path = require('path');
const net = require('net');
const koffi = require('koffi');

const DIST = path.resolve(__dirname, '..', '..', 'dist');

function archSuffix() {
  const arch = process.arch; // 'x64' | 'arm64' | ...
  if (arch === 'x64') return 'amd64';
  if (arch === 'arm64') return 'arm64';
  throw new Error(`不支持的架构: ${arch}`);
}

function libPathFor(engine) {
  const file = path.join(DIST, `lib${engine}-linux-${archSuffix()}.so`);
  return file;
}

function load(libPath) {
  const lib = koffi.load(libPath);

  const Version = lib.func('Version', 'void*', []);
  const Start = lib.func('Start', 'void*', ['str']);
  const Stop = lib.func('Stop', 'void*', []);
  const Status = lib.func('Status', 'void*', []);
  const FreeString = lib.func('FreeString', 'void', ['void*']);

  // 解析返回的 char*：按 char 读到 NUL 为止 -> 释放内存。
  // 注意 koffi.decode(ptr, 'char*') 会把 ptr 的内容当成指针再解引用，必须用 ('char', -1)。
  function call(fn, ...args) {
    const ptr = fn(...args);
    if (!ptr) return { ok: false, error: 'null pointer returned' };
    try {
      return JSON.parse(koffi.decode(ptr, 'char', -1));
    } finally {
      FreeString(ptr); // 不释放就会泄漏一块 C 字符串
    }
  }

  return { Version, Start, Stop, Status, call };
}

function singboxConfig(port) {
  return {
    log: { level: 'info', timestamp: true },
    inbounds: [{
      type: 'socks',
      tag: 'socks-in',
      listen: '127.0.0.1',
      listen_port: port,
    }],
    outbounds: [{ type: 'direct', tag: 'direct' }],
  };
}

function xrayConfig(port) {
  return {
    log: { loglevel: 'warning' },
    inbounds: [{
      tag: 'socks-in',
      listen: '127.0.0.1',
      port,
      protocol: 'socks',
      settings: { auth: 'noauth', udp: false },
    }],
    outbounds: [{ protocol: 'freedom', tag: 'direct' }],
  };
}

function portOpen(port, host = '127.0.0.1', timeout = 1000) {
  return new Promise((resolve) => {
    const socket = net.connect({ port, host });
    const done = (result) => { socket.destroy(); resolve(result); };
    socket.setTimeout(timeout);
    socket.once('connect', () => done(true));
    socket.once('timeout', () => done(false));
    socket.once('error', () => done(false));
  });
}

const sleep = (ms) => new Promise((r) => setTimeout(r, ms));

async function main() {
  const argv = process.argv.slice(2);
  let explicitLib = null;
  const libIdx = argv.indexOf('--lib');
  if (libIdx !== -1) {
    explicitLib = argv[libIdx + 1];
    argv.splice(libIdx, 2);
  }

  const engine = argv[0] || 'singbox';
  const port = Number(argv[1] || 11080);
  if (!['singbox', 'xray'].includes(engine)) {
    throw new Error('第一个参数必须是 singbox 或 xray');
  }

  const libPath = explicitLib || libPathFor(engine);
  console.log(`== 加载 ${libPath}`);
  const core = load(libPath);

  console.log('== Version()');
  console.log(JSON.stringify(core.call(core.Version)));

  const config = engine === 'singbox' ? singboxConfig(port) : xrayConfig(port);
  console.log(`== Start() 本地 SOCKS5 端口 ${port}`);
  console.log(JSON.stringify(core.call(core.Start, JSON.stringify(config))));

  console.log('== Status()');
  console.log(JSON.stringify(core.call(core.Status)));

  await sleep(300);
  console.log(`== 端口 ${port} 可连接: ${await portOpen(port)}`);

  console.log('== Stop()');
  console.log(JSON.stringify(core.call(core.Stop)));

  console.log('== Status() 停止后');
  console.log(JSON.stringify(core.call(core.Status)));

  console.log(`== 端口 ${port} 可连接: ${await portOpen(port, '127.0.0.1', 500)}`);
}

main().catch((err) => {
  console.error(err);
  process.exit(1);
});
