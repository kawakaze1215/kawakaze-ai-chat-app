// 江风（Kawakaze）· 方案 A 合体主程序（2026-11-26）
// 单一 Electron 实例 + 统一系统托盘 + 聊天主窗 + 透明 Live2D 桌宠窗
// 后台自动托管无界面 Python 核心大脑（core_daemon.py），全程本地 HTTP + SSE（<5ms，零文件轮询）。

const {
  app, BrowserWindow, Tray, Menu, Notification,
  ipcMain, screen, clipboard, dialog, nativeImage, globalShortcut,
} = require('electron');
const { spawn, execFile } = require('child_process');
const path = require('path');
const http = require('http');
const fs = require('fs');

const PET_DIR = __dirname;
const ROOT_DIR = path.resolve(PET_DIR, '..');
const DATA_DIR = path.join(ROOT_DIR, 'data');
const DAEMON_CRASH_LOG = path.join(DATA_DIR, 'daemon_crash.log');
const DAEMON_CRASH_LOG_MAX_BYTES = 2 * 1024 * 1024;
const ICO_PATH = path.join(ROOT_DIR, 'kawakaze.ico');
const ICON_PNG_PATH = path.join(PET_DIR, 'assets', 'kawakaze_icon.png');
const DAEMON_EXE = path.join(ROOT_DIR, 'core_daemon.exe');
const DAEMON_SCRIPT = path.join(ROOT_DIR, 'core_daemon.py');

if (process.platform === 'win32') {
  app.setAppUserModelId('com.kawakaze.desktop');
}

function loadAppIcon() {
  for (const p of [ICON_PNG_PATH, ICO_PATH]) {
    if (fs.existsSync(p)) {
      const img = nativeImage.createFromPath(p);
      if (img && !img.isEmpty()) return img;
    }
  }
  return nativeImage.createEmpty();
}

// 单实例锁：重复双击直接顶出聊天窗口
const gotLock = app.requestSingleInstanceLock();
if (!gotLock) {
  app.quit();
}

let staticPort = 0;
let staticServer = null;
let daemonProc = null;
let daemonPort = 0;
let daemonToken = '';
let sseReq = null;
let sseReconnectTimer = null;
let sseBackoffMs = 1000;
let sseConnecting = false;
let quitting = false;

const SSE_MIN_BACKOFF_MS = 1000;
const SSE_MAX_BACKOFF_MS = 15000;
const SSE_MAX_BUF_BYTES = 4 * 1024 * 1024;
const MAX_CHAT_IMAGE_CHARS = 21 * 1024 * 1024;
const STDOUT_RING_MAX = 8192;
const PET_RELOAD_MAX = 3;
const PET_RELOAD_WINDOW_MS = 60000;
const petReloadTimes = [];

const DAEMON_RESTART_WINDOW_MS = 5 * 60 * 1000;
const DAEMON_RESTART_MAX = 3;
const DAEMON_RESTART_BACKOFFS_MS = [1000, 3000, 5000];
let daemonStartedAt = 0;
let daemonRestarting = false;
let daemonRestartTimer = null;
const daemonRestartTimes = [];

let chatWin = null;
let petWin = null;
let roomWin = null;
let gameWin = null;
let gameMiniMode = false;
let gameAlwaysOnTop = true;
let tray = null;
let trayBaseIcon = null;
let trayBadgeIcon = null;
let hasUnread = false;

let latestInit = null;
let closeAction = 'ask';
let mobileUrl = '';
let petMsgSeq = 0;
let petStreamedLip = false;
let peekOn = true;
let peekHotkey = 'Alt+Shift+K';
let registeredHotkey = '';
let lastPeekTriggerAt = 0;

// 独立 Q 版悬浮桌宠尺寸与缩放（顶部预留 ~125px 透明气泡区，左下内置正比 Live2D 另由 chat.html 承载）
const PET_W = 280, PET_H = 380;
let curW = PET_W, curH = PET_H;
const SCALE_MIN = 0.5, SCALE_MAX = 2.0, SCALE_STEP = 0.08;
let dragTimer = null;
let dragOffset = null;
let dragStartedAt = 0;
let mouseIgnored = false;
let cursorTimer = null;
let petKeepTimer = null;

// ---------- 本地静态资源服务（给聊天页与 Live2D 模型用） ----------

const STATIC_DENY_FILES = new Set([
  'unified.js',
  'preload.js',
  'preload_chat.js',
  'preload_room.js',
  'preload_game.js',
  'package.json',
  'package-lock.json',
  'chat_pos.json',
  'pos.json',
  'game_pos.json',
]);

function isPlainObject(v) {
  return !!v && typeof v === 'object' && !Array.isArray(v);
}

function attachWindowGuards(win) {
  if (!win || win.isDestroyed()) return;
  const wc = win.webContents;
  wc.on('will-navigate', (e, url) => {
    try {
      const allowedOrigin = 'http://127.0.0.1:' + staticPort;
      if (!staticPort || new URL(url).origin !== allowedOrigin) {
        e.preventDefault();
      }
    } catch (_err) {
      e.preventDefault();
    }
  });
  wc.on('will-attach-webview', (e) => {
    e.preventDefault();
  });
  wc.setWindowOpenHandler(() => ({ action: 'deny' }));
}

function safeReloadPet(delayMs) {
  if (quitting || !petWin || petWin.isDestroyed()) return false;
  const now = Date.now();
  while (petReloadTimes.length && (now - petReloadTimes[0]) > PET_RELOAD_WINDOW_MS) {
    petReloadTimes.shift();
  }
  if (petReloadTimes.length >= PET_RELOAD_MAX) return false;
  petReloadTimes.push(now);
  setTimeout(() => {
    if (petWin && !petWin.isDestroyed() && !quitting) {
      try { petWin.reload(); } catch (_e) {}
    }
  }, delayMs);
  return true;
}

function startStaticServer() {
  const mime = {
    '.html': 'text/html; charset=utf-8',
    '.js': 'text/javascript; charset=utf-8',
    '.css': 'text/css; charset=utf-8',
    '.json': 'application/json; charset=utf-8',
    '.png': 'image/png',
    '.jpg': 'image/jpeg',
    '.jpeg': 'image/jpeg',
    '.webp': 'image/webp',
    '.gif': 'image/gif',
    '.svg': 'image/svg+xml',
    '.ico': 'image/x-icon',
    '.moc3': 'application/octet-stream',
    '.inp': 'application/octet-stream',
  };
  const PET_DIR_RESOLVED = path.resolve(PET_DIR);
  const IMG_DIR_RESOLVED = path.resolve(ROOT_DIR, 'data', 'images');
  return new Promise((resolve) => {
    const srv = http.createServer((req, res) => {
      const rawUrl = String((req && req.url) || '/').split('?')[0];
      let p;
      try {
        p = decodeURIComponent(rawUrl);
      } catch (_e) {
        res.writeHead(400);
        res.end('bad request');
        return;
      }
      // 本地聊天图片预览路由：/local-image/<安全文件名>
      if (p.startsWith('/local-image/')) {
        const name = p.slice('/local-image/'.length);
        if (!/^[A-Za-z0-9._-]{4,80}$/.test(name) || name.includes('..')) {
          res.writeHead(400);
          res.end('bad');
          return;
        }
        const fp = path.resolve(IMG_DIR_RESOLVED, name);
        if (!fp.startsWith(IMG_DIR_RESOLVED + path.sep)) {
          res.writeHead(403);
          res.end('forbidden');
          return;
        }
        let st;
        try {
          st = fs.statSync(fp);
        } catch (_e) {
          res.writeHead(404);
          res.end('not found');
          return;
        }
        if (!st.isFile()) {
          res.writeHead(404);
          res.end('not found');
          return;
        }
        res.writeHead(200, {
          'Content-Type': mime[path.extname(fp).toLowerCase()] || 'image/jpeg',
          'Cache-Control': 'private, max-age=86400',
          'X-Content-Type-Options': 'nosniff',
        });
        const rs = fs.createReadStream(fp);
        rs.on('error', () => {
          if (!res.headersSent) res.writeHead(404);
          res.end('not found');
        });
        rs.pipe(res);
        return;
      }

      const rel = (p === '/' ? '/chat.html' : p).replace(/^\/+/, '');
      const resolvedFile = path.resolve(PET_DIR_RESOLVED, rel);
      if (!resolvedFile.startsWith(PET_DIR_RESOLVED + path.sep)) {
        res.writeHead(403);
        res.end('forbidden');
        return;
      }
      const relPosix = path.relative(PET_DIR_RESOLVED, resolvedFile).replace(/\\/g, '/');
      const relLower = relPosix.toLowerCase();
      const firstSeg = relLower.split('/')[0];
      if (firstSeg === 'node_modules' || STATIC_DENY_FILES.has(relLower)) {
        res.writeHead(403);
        res.end('forbidden');
        return;
      }
      let st;
      try {
        st = fs.statSync(resolvedFile);
      } catch (_e) {
        res.writeHead(404);
        res.end('not found');
        return;
      }
      if (!st.isFile()) {
        res.writeHead(404);
        res.end('not found');
        return;
      }
      res.writeHead(200, {
        'Content-Type': mime[path.extname(resolvedFile).toLowerCase()] || 'application/octet-stream',
        'X-Content-Type-Options': 'nosniff',
      });
      const rs = fs.createReadStream(resolvedFile);
      rs.on('error', () => {
        if (!res.headersSent) res.writeHead(500);
        res.end('read error');
      });
      rs.pipe(res);
    });
    staticServer = srv;
    srv.listen(0, '127.0.0.1', () => resolve(srv.address().port));
  });
}

// ---------- Python 核心大脑托管 ----------

function findPythonExe() {
  const cands = [
    path.join(ROOT_DIR, '.pack_venv', 'Scripts', 'python.exe'),
    path.join(process.env.USERPROFILE || '', '.local', 'share', 'TeleAgent', 'runtimes', 'python', 'python.exe'),
  ];
  for (const p of cands) {
    if (p && fs.existsSync(p)) return p;
  }
  return 'python';
}

function notifyDaemonFatal(text) {
  if (chatWin && !chatWin.isDestroyed()) {
    try {
      chatWin.webContents.send('daemon:event', {
        event: 'sysline',
        data: { kind: 'err', text },
      });
    } catch (_e) {}
  }
}

function notifyDaemonInfo(text) {
  if (chatWin && !chatWin.isDestroyed()) {
    try {
      chatWin.webContents.send('daemon:event', {
        event: 'sysline',
        data: { kind: 'info', text },
      });
    } catch (_e) {}
  }
}

function sanitizeCrashText(rawText, token) {
  let s = String(rawText || '');
  if (!s) return '';
  if (token) {
    s = s.split(String(token)).join('[REDACTED]');
  }
  s = s.replace(/\bREADY\s+(\d+)\s+\S+/g, 'READY $1 [REDACTED]');
  s = s.replace(/(Bearer\s+)[A-Za-z0-9._-]+/gi, '$1[REDACTED]');
  s = s.replace(/\b(?:sk|ark)-[A-Za-z0-9_-]{8,}\b/g, '[REDACTED]');
  return s;
}

function appendDaemonCrashLog(meta, logPath = DAEMON_CRASH_LOG, maxBytes = DAEMON_CRASH_LOG_MAX_BYTES) {
  try {
    const dir = path.dirname(logPath);
    if (dir) fs.mkdirSync(dir, { recursive: true });
    try {
      const st = fs.statSync(logPath);
      if (st.size >= maxBytes) {
        const bak = logPath + '.1';
        try { fs.unlinkSync(bak); } catch (_e) {}
        try {
          fs.renameSync(logPath, bak);
        } catch (_e) {
          fs.truncateSync(logPath, 0);
        }
      }
    } catch (_e) {}

    const ts = new Date().toISOString();
    const tok = meta && meta.token ? meta.token : daemonToken;
    const lines = [
      `[${ts}] [electron:daemon] event=${meta.event || 'exit'} pid=${meta.pid || 0} code=${meta.code} signal=${meta.signal || ''} uptime_sec=${meta.uptimeSec !== undefined ? meta.uptimeSec : -1}${meta.detail ? (' detail=' + sanitizeCrashText(meta.detail, tok)) : ''}`,
    ];
    const errTail = sanitizeCrashText(meta.errBuf || '', tok).trim();
    if (errTail) {
      lines.push('--- stderr tail ---');
      lines.push(errTail.slice(-3000));
    }
    const outTail = sanitizeCrashText(meta.stdoutTail || '', tok).trim();
    if (outTail) {
      lines.push('--- stdout tail ---');
      lines.push(outTail.slice(-1500));
    }
    fs.appendFileSync(logPath, lines.join('\n') + '\n', 'utf8');
  } catch (_e) {}
}

function decideDaemonRestart(restartTimes, nowMs = Date.now()) {
  const cutoff = nowMs - DAEMON_RESTART_WINDOW_MS;
  while (restartTimes.length && restartTimes[0] < cutoff) {
    restartTimes.shift();
  }
  if (restartTimes.length >= DAEMON_RESTART_MAX) {
    return { allow: false, attempt: restartTimes.length, delayMs: 0 };
  }
  restartTimes.push(nowMs);
  const idx = Math.min(restartTimes.length - 1, DAEMON_RESTART_BACKOFFS_MS.length - 1);
  return { allow: true, attempt: restartTimes.length, delayMs: DAEMON_RESTART_BACKOFFS_MS[idx] };
}

function disconnectSSE() {
  if (sseReconnectTimer) {
    clearTimeout(sseReconnectTimer);
    sseReconnectTimer = null;
  }
  if (sseReq) {
    const oldReq = sseReq;
    sseReq = null;
    try { oldReq.removeAllListeners(); } catch (_e) {}
    try { oldReq.destroy(); } catch (_e) {}
  }
  sseConnecting = false;
}

function ensureProcessTreeExited(pid) {
  return new Promise((resolve) => {
    const numPid = Number(pid);
    if (!Number.isFinite(numPid) || numPid <= 0) {
      resolve();
      return;
    }
    if (process.platform === 'win32') {
      execFile(
        'taskkill',
        ['/PID', String(numPid), '/T', '/F'],
        { windowsHide: true, timeout: 4000 },
        () => setTimeout(resolve, 250),
      );
      return;
    }
    try { process.kill(numPid, 'SIGKILL'); } catch (_e) {}
    setTimeout(resolve, 200);
  });
}

function triggerControlledDaemonRestart(oldPid, code, signal) {
  if (quitting || daemonRestarting) return;
  daemonRestarting = true;
  disconnectSSE();
  daemonPort = 0;

  const decision = decideDaemonRestart(daemonRestartTimes, Date.now());
  if (!decision.allow) {
    daemonRestarting = false;
    appendDaemonCrashLog({
      event: 'circuit_open',
      pid: oldPid,
      code,
      signal,
      uptimeSec: 0,
      detail: `auto-restart limit reached (${DAEMON_RESTART_MAX} times in 5 min)`,
    });
    const sigText = signal ? (', signal=' + signal) : '';
    notifyDaemonFatal(
      '（核心大脑 5 分钟内连续异常退出已达上限（code=' + code + sigText + '），已停止自动重启。请手动重启江风，并查看 data/daemon_crash.log 排查原因）'
    );
    return;
  }

  appendDaemonCrashLog({
    event: 'restart_scheduled',
    pid: oldPid,
    code,
    signal,
    uptimeSec: 0,
    detail: `attempt=${decision.attempt}/${DAEMON_RESTART_MAX} delay_ms=${decision.delayMs}`,
  });

  daemonRestartTimer = setTimeout(async () => {
    daemonRestartTimer = null;
    if (quitting) {
      daemonRestarting = false;
      return;
    }
    try {
      await ensureProcessTreeExited(oldPid);
      if (quitting) {
        daemonRestarting = false;
        return;
      }
      await startDaemon();
      latestInit = await daemonRequest('GET', '/api/init');
      if (latestInit && latestInit.ok) {
        closeAction = latestInit.close_action || closeAction;
        mobileUrl = latestInit.mobile_url || '';
        if (typeof latestInit.peek_on === 'boolean') peekOn = latestInit.peek_on;
        if (typeof latestInit.peek_hotkey === 'string' && latestInit.peek_hotkey.trim()) {
          peekHotkey = latestInit.peek_hotkey.trim();
        }
        refreshTrayMenu();
      }
      sseBackoffMs = SSE_MIN_BACKOFF_MS;
      connectSSE();
      appendDaemonCrashLog({
        event: 'restart_ok',
        pid: daemonProc ? daemonProc.pid : 0,
        code: 0,
        signal: '',
        uptimeSec: 0,
        detail: `attempt=${decision.attempt}/${DAEMON_RESTART_MAX} port=${daemonPort}`,
      });
      notifyDaemonInfo('（核心大脑已自动恢复连接）');
      daemonRestarting = false;
    } catch (err) {
      const msg = (err && err.message) || String(err);
      appendDaemonCrashLog({
        event: 'restart_failed',
        pid: oldPid,
        code: -1,
        signal: '',
        uptimeSec: 0,
        detail: msg,
      });
      daemonRestarting = false;
      if (!quitting) {
        triggerControlledDaemonRestart(0, -1, 'restart_failed');
      }
    }
  }, decision.delayMs);
}

function parseDaemonReadyLine(line) {
  const s = String(line || '').trim();
  if (!s) return null;
  const m = s.match(/^READY\s+(\d+)\s+(\S+)$/);
  if (m) return { port: Number(m[1]), token: m[2] };
  if (s.startsWith('{') && s.endsWith('}')) {
    try {
      const obj = JSON.parse(s);
      const port = Number(obj && obj.port);
      const token = String((obj && obj.token) || '');
      if (obj && (obj.ready === true || obj.event === 'ready') && Number.isFinite(port) && port > 0 && token) {
        return { port, token };
      }
    } catch (_e) {}
  }
  return null;
}

function startDaemon() {
  return new Promise((resolve, reject) => {
    const commonArgs = [
      '--port', '0',
      '--parent-pid', String(process.pid),
      '--base-dir', ROOT_DIR,
    ];
    let cmd, args;
    if (fs.existsSync(DAEMON_EXE)) {
      cmd = DAEMON_EXE;
      args = commonArgs;
    } else {
      cmd = findPythonExe();
      args = ['-u', DAEMON_SCRIPT, ...commonArgs];
    }
    const proc = spawn(cmd, args, {
      cwd: ROOT_DIR,
      windowsHide: true,
      stdio: ['ignore', 'pipe', 'pipe'],
    });
    const procPid = proc.pid || 0;
    const procStartMs = Date.now();
    daemonProc = proc;
    daemonStartedAt = procStartMs;
    let lineBuf = '';
    let stdoutTail = '';
    let errBuf = '';
    let settled = false;
    const timer = setTimeout(() => {
      if (!settled) {
        settled = true;
        reject(new Error('核心大脑启动超时：\n' + errBuf));
      }
    }, 15000);

    proc.stdout.on('data', (chunk) => {
      const text = chunk.toString('utf8');
      if (!settled) {
        lineBuf += text;
        let idx;
        while ((idx = lineBuf.indexOf('\n')) !== -1) {
          const line = lineBuf.slice(0, idx).replace(/\r$/, '').trim();
          lineBuf = lineBuf.slice(idx + 1);
          const ready = parseDaemonReadyLine(line);
          if (ready) {
            settled = true;
            clearTimeout(timer);
            daemonPort = ready.port;
            daemonToken = ready.token;
            stdoutTail = lineBuf.slice(-STDOUT_RING_MAX);
            lineBuf = '';
            resolve();
            return;
          }
        }
        if (lineBuf.length > 65536) {
          lineBuf = lineBuf.slice(-16384);
        }
      } else {
        stdoutTail += text;
        if (stdoutTail.length > STDOUT_RING_MAX) {
          stdoutTail = stdoutTail.slice(-STDOUT_RING_MAX);
        }
      }
    });
    proc.stderr.on('data', (chunk) => {
      errBuf += chunk.toString('utf8');
      if (errBuf.length > 4000) errBuf = errBuf.slice(-4000);
    });
    proc.on('error', (err) => {
      const msg = (err && err.message) || String(err);
      const uptimeSec = Math.max(0, Math.round((Date.now() - procStartMs) / 1000));
      appendDaemonCrashLog({
        event: 'error',
        pid: procPid,
        code: -1,
        signal: '',
        uptimeSec,
        detail: msg,
        errBuf,
        stdoutTail,
        token: daemonToken,
      });
      if (!settled) {
        settled = true;
        clearTimeout(timer);
        reject(new Error('核心大脑启动失败：' + msg + (errBuf ? ('\n' + errBuf) : '')));
      } else if (!quitting && daemonProc === proc) {
        daemonProc = null;
        triggerControlledDaemonRestart(procPid, -1, 'error');
      }
    });
    proc.on('exit', (code, signal) => {
      const uptimeSec = Math.max(0, Math.round((Date.now() - procStartMs) / 1000));
      if (!settled) {
        settled = true;
        clearTimeout(timer);
        appendDaemonCrashLog({
          event: 'early_exit',
          pid: procPid,
          code,
          signal: signal || '',
          uptimeSec,
          errBuf,
          stdoutTail,
          token: daemonToken,
        });
        if (daemonProc === proc) daemonProc = null;
        reject(new Error('核心大脑提前退出（code=' + code + '）：\n' + errBuf));
      } else if (!quitting && daemonProc === proc) {
        daemonProc = null;
        appendDaemonCrashLog({
          event: 'exit',
          pid: procPid,
          code,
          signal: signal || '',
          uptimeSec,
          errBuf,
          stdoutTail,
          token: daemonToken,
        });
        triggerControlledDaemonRestart(procPid, code, signal || '');
      }
    });
  });
}

function daemonRequest(method, urlPath, bodyObj, timeoutMs = 15000, extraHeaders = null) {
  return new Promise((resolve, reject) => {
    const payload = bodyObj ? Buffer.from(JSON.stringify(bodyObj), 'utf8') : null;
    const req = http.request({
      host: '127.0.0.1',
      port: daemonPort,
      path: urlPath,
      method,
      headers: {
        'X-Kawakaze-Token': daemonToken,
        ...(extraHeaders && typeof extraHeaders === 'object' ? extraHeaders : {}),
        ...(payload ? {
          'Content-Type': 'application/json; charset=utf-8',
          'Content-Length': payload.length,
        } : {}),
      },
      timeout: timeoutMs,
    }, (res) => {
      const chunks = [];
      res.on('data', (c) => chunks.push(c));
      res.on('end', () => {
        try {
          resolve(JSON.parse(Buffer.concat(chunks).toString('utf8')));
        } catch (_e) {
          resolve({ ok: false });
        }
      });
    });
    req.on('error', reject);
    req.on('timeout', () => { req.destroy(); reject(new Error('timeout')); });
    if (payload) req.write(payload);
    req.end();
  });
}

// ---------- SSE 实时事件总线（<5ms 直推聊天窗与桌宠窗） ----------

function pushToPet(cmd, ...args) {
  if (quitting || !petWin || petWin.isDestroyed()) return;
  try {
    petWin.webContents.send('pet:cmd', { cmd, args });
  } catch (_e) {}
}

function syncPetState(d) {
  if (!d) return;
  if (typeof d.live2d_emotion === 'string') {
    pushToPet('setEmotion', d.live2d_emotion);
  }
  if (typeof d.talking === 'boolean') {
    pushToPet('setTalking', d.talking);
  }
  if (typeof d.sleeping === 'boolean') {
    pushToPet('setSleeping', d.sleeping);
  }
}

function isChatHidden() {
  return !chatWin || chatWin.isDestroyed() ||
         !chatWin.isVisible() || chatWin.isMinimized() ||
         !chatWin.isFocused();
}

function pushPetBubble(text, secs, skipLip = false, opts = null) {
  const t = String(text || '').trim();
  if (!t) return;
  petMsgSeq += 1;
  const o = opts && typeof opts === 'object' ? opts : {};
  pushToPet('onPetMsg', t, petMsgSeq, Number(secs) || 12, !!skipLip, o);
}

function registerPeekHotkey() {
  try {
    if (registeredHotkey) {
      try { globalShortcut.unregister(registeredHotkey); } catch (_e) {}
      registeredHotkey = '';
    }
    const hk = String(peekHotkey || '').trim();
    if (!hk) return;
    if (globalShortcut.register(hk, () => triggerPeekNow())) {
      registeredHotkey = hk;
    }
  } catch (_e) {}
}

async function triggerPeekNow() {
  const now = Date.now();
  if (quitting || now - lastPeekTriggerAt < 3000) return;
  lastPeekTriggerAt = now;
  pushToPet('triggerPeekGlance');
  try {
    const res = await daemonRequest('POST', '/api/peek_now', {}, 45000);
    if (!res || !res.ok) {
      const msg = (res && res.error) || '当前无法看屏';
      if (isPetOpen()) {
        pushPetBubble(msg, 5, true, { peeked: false, markUnread: false });
      } else {
        try {
          new Notification({
            title: '江风',
            body: msg,
            icon: fs.existsSync(ICO_PATH) ? ICO_PATH : undefined,
          }).show();
        } catch (_e) {}
      }
    }
  } catch (_e) {}
}

async function togglePeekOn(nextOn) {
  peekOn = !!nextOn;
  try {
    const res = await daemonRequest('POST', '/api/set_peek', { on: peekOn });
    if (res && typeof res.peek_on === 'boolean') {
      peekOn = res.peek_on;
    }
  } catch (_e) {}
  refreshTrayMenu();
}

function scheduleSseReconnect() {
  if (quitting || !daemonPort) return;
  if (sseReconnectTimer) {
    clearTimeout(sseReconnectTimer);
    sseReconnectTimer = null;
  }
  const delay = sseBackoffMs;
  sseBackoffMs = Math.min(SSE_MAX_BACKOFF_MS, sseBackoffMs * 2);
  sseReconnectTimer = setTimeout(() => {
    sseReconnectTimer = null;
    connectSSE();
  }, delay);
}

function connectSSE() {
  if (quitting || !daemonPort || sseConnecting) return;
  if (sseReconnectTimer) {
    clearTimeout(sseReconnectTimer);
    sseReconnectTimer = null;
  }
  if (sseReq) {
    const oldReq = sseReq;
    sseReq = null;
    try { oldReq.removeAllListeners(); } catch (_e) {}
    try { oldReq.destroy(); } catch (_e) {}
  }
  sseConnecting = true;
  let dropped = false;
  let req = null;
  const onDrop = () => {
    if (dropped) return;
    dropped = true;
    sseConnecting = false;
    if (sseReq === req) sseReq = null;
    scheduleSseReconnect();
  };

  req = http.get({
    host: '127.0.0.1',
    port: daemonPort,
    path: '/api/events',
    headers: { 'X-Kawakaze-Token': daemonToken },
  }, (res) => {
    if (quitting || sseReq !== req) {
      res.resume();
      return;
    }
    if (res.statusCode !== 200) {
      res.resume();
      onDrop();
      return;
    }
    sseConnecting = false;
    sseBackoffMs = SSE_MIN_BACKOFF_MS;
    let buf = '';
    res.setEncoding('utf8');
    res.on('data', (chunk) => {
      if (dropped || quitting || sseReq !== req) return;
      buf += chunk;
      if (Buffer.byteLength(buf, 'utf8') > SSE_MAX_BUF_BYTES) {
        buf = '';
        try { req.destroy(); } catch (_e) {}
        onDrop();
        return;
      }
      let m;
      while ((m = /\r?\n\r?\n/.exec(buf)) !== null) {
        const raw = buf.slice(0, m.index);
        buf = buf.slice(m.index + m[0].length);
        let evName = 'message';
        const dataLines = [];
        for (const line of raw.split(/\r?\n/)) {
          if (line.startsWith('event:')) evName = line.slice(6).trim();
          else if (line.startsWith('data:')) dataLines.push(line.slice(5).trim());
        }
        if (!dataLines.length) continue;
        try {
          const data = JSON.parse(dataLines.join('\n'));
          handleDaemonEvent(evName, data);
        } catch (_e) {}
      }
    });
    res.on('end', onDrop);
    res.on('close', onDrop);
    res.on('error', onDrop);
  });
  req.on('error', onDrop);
  sseReq = req;
}

function handleDaemonEvent(event, data) {
  if (event === 'hello') {
    latestInit = data;
    closeAction = data.close_action || 'ask';
    mobileUrl = data.mobile_url || '';
    if (typeof data.peek_on === 'boolean') peekOn = data.peek_on;
    if (typeof data.peek_hotkey === 'string' && data.peek_hotkey.trim()) {
      peekHotkey = data.peek_hotkey.trim();
    }
    petStreamedLip = false;
    registerPeekHotkey();
    refreshTrayMenu();
    syncPetState(data);
    if (data.current_prop && data.current_prop.svg) {
      pushToPet('showProp', data.current_prop);
    }
  } else if (event === 'meta') {
    if (typeof data.peek_on === 'boolean') {
      peekOn = data.peek_on;
      refreshTrayMenu();
    }
  } else if (event === 'peek_notice') {
    pushToPet('triggerPeekGlance');
  } else if (event === 'user_msg') {
    petStreamedLip = false;
  } else if (event === 'chunk') {
    const piece = (data && typeof data.text === 'string') ? data.text : '';
    if (piece) {
      if (!petStreamedLip) {
        petStreamedLip = true;
        pushToPet('resetLip');
        pushToPet('pushLipChunk', piece);
      } else {
        pushToPet('pushLipChunk', piece);
      }
    }
  } else if (event === 'pet_state') {
    if (latestInit) Object.assign(latestInit, data);
    syncPetState(data);
  } else if (event === 'show_prop') {
    if (data && data.svg) {
      pushToPet('showProp', data);
    }
  } else if (event === 'hide_prop') {
    pushToPet('hideProp');
  } else if (event === 'sysline') {
    if (data && data.kind === 'err') {
      petStreamedLip = false;
    }
  } else if (event === 'her_done') {
    const streamed = petStreamedLip;
    petStreamedLip = false;
    if (latestInit) {
      latestInit.emotion = data.emotion;
      latestInit.live2d_emotion = data.live2d_emotion;
      latestInit.state_text = data.state_text;
      latestInit.busy = false;
      latestInit.talking = false;
    }
    syncPetState({
      live2d_emotion: data.live2d_emotion,
      talking: false,
    });
    if (data.content && !data.refuse && !data.noreply) {
      pushPetBubble(data.content, data.bubble_secs, streamed, {
        peeked: !!data.peeked,
        markUnread: isChatHidden(),
      });
    }
  } else if (event === 'proactive') {
    if (data.content) {
      const hidden = isChatHidden();
      pushPetBubble(data.content, data.bubble_secs, false, {
        peeked: !!data.peeked,
        markUnread: hidden,
      });
      if (hidden) {
        setUnreadBadge(true);
        try {
          const prefix = data.peeked ? '👀 ' : '';
          const n = new Notification({
            title: '江风',
            body: (prefix + data.content).slice(0, 100),
            icon: fs.existsSync(ICO_PATH) ? ICO_PATH : undefined,
          });
          n.on('click', () => showChatWindow());
          n.show();
        } catch (_e) {}
      }
    }
  }

  if (chatWin && !chatWin.isDestroyed()) {
    chatWin.webContents.send('daemon:event', { event, data });
  }
  if (roomWin && !roomWin.isDestroyed()) {
    roomWin.webContents.send('daemon:event', { type: event, event, data });
  }
  if (gameWin && !gameWin.isDestroyed()) {
    gameWin.webContents.send('daemon:event', { type: event, event, data });
  }
}

// ---------- 窗口 1：聊天主窗 ----------

function loadJson(file) {
  try { return JSON.parse(fs.readFileSync(file, 'utf8')); }
  catch (_e) { return null; }
}

const pendingJsonWrites = new Map();

function makeTmpPath(file) {
  return file + '.' + process.pid + '.' + Date.now() + '.' + Math.random().toString(16).slice(2, 8) + '.tmp';
}

async function atomicWriteJsonAsync(file, obj) {
  const tmp = makeTmpPath(file);
  const data = JSON.stringify(obj);
  try {
    await fs.promises.writeFile(tmp, data, 'utf8');
    await fs.promises.rename(tmp, file);
  } catch (_e) {
    try { await fs.promises.unlink(tmp); } catch (_u) {}
  }
}

function atomicWriteJsonSync(file, obj) {
  const tmp = makeTmpPath(file);
  try {
    fs.writeFileSync(tmp, JSON.stringify(obj), 'utf8');
    fs.renameSync(tmp, file);
  } catch (_e) {
    try { fs.unlinkSync(tmp); } catch (_u) {}
  }
}

function scheduleSaveJson(file, obj, delayMs = 500) {
  let rec = pendingJsonWrites.get(file);
  if (!rec) {
    rec = { timer: null, obj: null, writing: false };
    pendingJsonWrites.set(file, rec);
  }
  rec.obj = obj;
  if (rec.timer) clearTimeout(rec.timer);
  rec.timer = setTimeout(async () => {
    rec.timer = null;
    if (rec.writing) return;
    while (rec.obj !== null) {
      const payload = rec.obj;
      rec.obj = null;
      rec.writing = true;
      try {
        await atomicWriteJsonAsync(file, payload);
      } finally {
        rec.writing = false;
      }
    }
  }, delayMs);
}

function flushPendingJsonWrites() {
  for (const [file, rec] of pendingJsonWrites.entries()) {
    if (rec.timer) {
      clearTimeout(rec.timer);
      rec.timer = null;
    }
    if (rec.obj !== null) {
      const payload = rec.obj;
      rec.obj = null;
      atomicWriteJsonSync(file, payload);
    }
  }
}

function pickDisplayWorkArea(rect) {
  try {
    const displays = screen.getAllDisplays();
    if (rect && typeof rect.x === 'number' && typeof rect.y === 'number') {
      const onAny = displays.some((d) => {
        const a = d.workArea;
        return rect.x + rect.width > a.x + 30 && rect.x < a.x + a.width - 30 &&
               rect.y + rect.height > a.y + 30 && rect.y < a.y + a.height - 30;
      });
      if (onAny) {
        const matched = screen.getDisplayMatching(rect);
        if (matched && matched.workArea) return matched.workArea;
      }
    }
  } catch (_e) {}
  return screen.getPrimaryDisplay().workArea;
}

const STAGE_WIDTH = 300;
let chatStageOn = true;

function createChatWindow() {
  if (quitting) return;
  const posFile = path.join(PET_DIR, 'chat_pos.json');
  const saved = loadJson(posFile);
  const primaryArea = screen.getPrimaryDisplay().workArea;
  const hasStageVer = !!(saved && saved.stageVer === 1);
  chatStageOn = hasStageVer ? (saved.stageOn !== false) : true;
  const defaultW = chatStageOn
    ? Math.min(780, Math.round(primaryArea.width * 0.56))
    : Math.min(460, Math.round(primaryArea.width * 0.28));
  const w = (hasStageVer && saved && saved.w >= (chatStageOn ? 640 : 360))
    ? saved.w : defaultW;
  const h = (saved && saved.h >= 500) ? saved.h : Math.min(700, Math.round(primaryArea.height * 0.68));
  const savedRect = (saved && typeof saved.x === 'number' && typeof saved.y === 'number')
    ? { x: saved.x, y: saved.y, width: w, height: h }
    : null;
  const workArea = pickDisplayWorkArea(savedRect);
  let x = savedRect ? saved.x : Math.round(workArea.x + (workArea.width - w) / 2);
  let y = savedRect ? saved.y : Math.round(workArea.y + (workArea.height - h) / 2);
  x = Math.max(workArea.x, Math.min(x, workArea.x + Math.max(0, workArea.width - w)));
  y = Math.max(workArea.y, Math.min(y, workArea.y + Math.max(0, workArea.height - h)));

  const winIcon = loadAppIcon();
  chatWin = new BrowserWindow({
    width: w, height: h, x, y,
    minWidth: chatStageOn ? 640 : 360, minHeight: 500,
    title: '江风',
    icon: !winIcon.isEmpty() ? winIcon : undefined,
    frame: false,
    backgroundColor: '#d9ebf2',
    show: false,
    webPreferences: {
      preload: path.join(PET_DIR, 'preload_chat.js'),
      nodeIntegration: false,
      contextIsolation: true,
    },
  });
  attachWindowGuards(chatWin);
  if (!winIcon.isEmpty()) chatWin.setIcon(winIcon);
  chatWin.loadURL('http://127.0.0.1:' + staticPort + '/chat.html');
  chatWin.once('ready-to-show', () => {
    if (!winIcon.isEmpty()) chatWin.setIcon(winIcon);
    chatWin.show();
  });
  chatWin.on('focus', () => {
    setUnreadBadge(false);
    pushToPet('clearUnreadFold');
  });
  chatWin.on('move', () => saveChatBounds(posFile));
  chatWin.on('resize', () => saveChatBounds(posFile));
  chatWin.on('close', (e) => {
    if (!quitting) {
      e.preventDefault();
      handleChatCloseRequest();
    }
  });
}

function saveChatBounds(posFile) {
  if (!chatWin || chatWin.isDestroyed() || chatWin.isMinimized()) return;
  const b = chatWin.getBounds();
  scheduleSaveJson(posFile, {
    x: b.x, y: b.y, w: b.width, h: b.height,
    stageOn: chatStageOn, stageVer: 1,
  }, 500);
}

function applyChatStageMode(on) {
  if (quitting) return;
  const next = !!on;
  if (!chatWin || chatWin.isDestroyed()) {
    chatStageOn = next;
    return;
  }
  const changed = next !== chatStageOn;
  chatStageOn = next;
  chatWin.setMinimumSize(chatStageOn ? 640 : 360, 500);
  if (!changed || chatWin.isMaximized() || chatWin.isMinimized()) return;
  const { workArea } = screen.getDisplayMatching(chatWin.getBounds());
  const b = chatWin.getBounds();
  const targetW = chatStageOn
    ? Math.max(660, Math.min(b.width + STAGE_WIDTH, workArea.width))
    : Math.max(360, Math.min(b.width - STAGE_WIDTH, workArea.width));
  const targetX = Math.max(workArea.x, Math.min(b.x, workArea.x + workArea.width - targetW));
  chatWin.setBounds({ x: targetX, y: b.y, width: targetW, height: b.height }, true);
  saveChatBounds(path.join(PET_DIR, 'chat_pos.json'));
}

function showChatWindow() {
  if (quitting) return;
  if (!chatWin || chatWin.isDestroyed()) {
    createChatWindow();
    return;
  }
  if (chatWin.isMinimized()) chatWin.restore();
  chatWin.show();
  chatWin.focus();
  setUnreadBadge(false);
}

function handleChatCloseRequest() {
  if (quitting) return;
  if (closeAction === 'hide') {
    chatWin.hide();
  } else if (closeAction === 'exit') {
    gracefulQuit();
  } else {
    showChatWindow();
    chatWin.webContents.send('win:askClose');
  }
}

// ---------- 窗口 2：透明 Q 版桌宠窗（全功能复用 chibi.html / chibi.js） ----------

function savePetPos() {
  if (!petWin || petWin.isDestroyed()) return;
  const [x, y] = petWin.getPosition();
  scheduleSaveJson(path.join(PET_DIR, 'pos.json'), { x, y, s: +(curW / PET_W).toFixed(3), v: 3 }, 500);
}

function stopPetDrag(shouldSave) {
  if (!dragTimer) return;
  clearInterval(dragTimer);
  dragTimer = null;
  dragOffset = null;
  dragStartedAt = 0;
  if (shouldSave) savePetPos();
}

function fixPetBounds() {
  if (!petWin || petWin.isDestroyed()) return;
  const [w, h] = petWin.getSize();
  if (w !== curW || h !== curH) {
    const [x, y] = petWin.getPosition();
    petWin.setBounds({ x, y, width: curW, height: curH }, false);
  }
}

function applyPetScale(nf, anchorScr) {
  const s = Math.min(Math.max(nf, SCALE_MIN), SCALE_MAX);
  const nw = Math.round(PET_W * s), nh = Math.round(PET_H * s);
  if (nw === curW && nh === curH) return s;
  let [x, y] = petWin.getPosition();
  if (anchorScr) {
    const rx = (anchorScr.x - x) / curW, ry = (anchorScr.y - y) / curH;
    x = Math.round(anchorScr.x - rx * nw);
    y = Math.round(anchorScr.y - ry * nh);
  } else {
    x = Math.round(x + (curW - nw) / 2);
    y = Math.round(y + (curH - nh) / 2);
  }
  curW = nw; curH = nh;
  petWin.setBounds({ x, y, width: nw, height: nh }, false);
  savePetPos();
  return s;
}

function openPetWindow() {
  if (quitting) return false;
  if (petWin && !petWin.isDestroyed()) {
    mouseIgnored = false;
    try { petWin.setIgnoreMouseEvents(false); } catch (_e) {}
    petWin.show();
    notifyPetStatus();
    return true;
  }
  const primaryArea = screen.getPrimaryDisplay().workArea;
  const saved = loadJson(path.join(PET_DIR, 'pos.json'));
  const hasChibiPos = !!(saved && saved.v === 3);
  let scale = 1;
  if (hasChibiPos && typeof saved.s === 'number' && Number.isFinite(saved.s)) {
    scale = Math.min(Math.max(saved.s, SCALE_MIN), SCALE_MAX);
    curW = Math.round(PET_W * scale);
    curH = Math.round(PET_H * scale);
  } else {
    curW = PET_W; curH = PET_H;
  }
  let px = primaryArea.x + primaryArea.width - curW - 36;
  let py = primaryArea.y + primaryArea.height - curH - 12;
  if (hasChibiPos && typeof saved.x === 'number' && typeof saved.y === 'number') {
    const sy = saved.y;
    const visible = screen.getAllDisplays().some((d) => {
      const a = d.workArea;
      return saved.x + curW > a.x + 30 && saved.x < a.x + a.width - 30 &&
             sy + curH > a.y + 30 && sy < a.y + a.height - 30;
    });
    if (visible) {
      const targetArea = pickDisplayWorkArea({ x: saved.x, y: sy, width: curW, height: curH });
      px = saved.x;
      py = Math.max(targetArea.y - Math.round(curH * 0.15), Math.min(sy, targetArea.y + targetArea.height - curH));
    }
  }

  mouseIgnored = false;
  const petIcon = loadAppIcon();
  petWin = new BrowserWindow({
    width: curW, height: curH, x: px, y: py,
    icon: !petIcon.isEmpty() ? petIcon : undefined,
    transparent: true, frame: false, resizable: false,
    alwaysOnTop: true, skipTaskbar: true, hasShadow: false, focusable: true,
    webPreferences: {
      preload: path.join(PET_DIR, 'preload.js'),
      nodeIntegration: false,
      contextIsolation: true,
      backgroundThrottling: false,
    },
  });
  attachWindowGuards(petWin);
  petWin.setAlwaysOnTop(true, 'screen-saver');
  try { petWin.setIgnoreMouseEvents(false); } catch (_e) {}
  petWin.loadURL('http://127.0.0.1:' + staticPort + '/chibi.html');
  petWin.on('resize', fixPetBounds);
  petWin.on('blur', () => stopPetDrag(true));

  petWin.webContents.on('did-finish-load', () => {
    if (quitting || !petWin || petWin.isDestroyed()) return;
    if (latestInit) syncPetState(latestInit);
    // 20fps 全局光标余光 + 透明穿透（静止超 9.5s 休眠省电）
    clearInterval(cursorTimer);
    let lastCx = null, lastCy = null, lastMoveAt = Date.now(), idleSent = false;
    cursorTimer = setInterval(() => {
      if (quitting || !petWin || petWin.isDestroyed()) return;
      try {
        const c = screen.getCursorScreenPoint();
        const now = Date.now();
        const moved = (c.x !== lastCx || c.y !== lastCy);
        if (moved) { lastCx = c.x; lastCy = c.y; lastMoveAt = now; idleSent = false; }
        const idleMs = now - lastMoveAt;
        if (!moved && idleMs > 9500) {
          if (idleSent) return;
          idleSent = true;
        }
        const b = petWin.getBounds();
        const inside = c.x >= b.x && c.x <= b.x + b.width &&
                       c.y >= b.y && c.y <= b.y + b.height;
        petWin.webContents.send('cursor', {
          x: c.x - b.x, y: c.y - b.y, w: b.width, h: b.height, inside, idleMs,
        });
      } catch (_e) {}
    }, 50);
  });

  clearInterval(petKeepTimer);
  petKeepTimer = setInterval(() => {
    if (quitting || !petWin || petWin.isDestroyed()) return;
    try {
      if (petWin.isMinimized()) petWin.restore();
      if (!petWin.isVisible()) petWin.showInactive();
      petWin.setAlwaysOnTop(true, 'screen-saver');
    } catch (_e) {}
  }, 10000);

  petWin.webContents.on('render-process-gone', (_e, details) => {
    if (!petWin || petWin.isDestroyed() || quitting) return;
    if (details && details.reason !== 'clean-exit') {
      safeReloadPet(600);
    }
  });

  petWin.on('closed', () => {
    clearInterval(cursorTimer);
    cursorTimer = null;
    clearInterval(petKeepTimer);
    petKeepTimer = null;
    stopPetDrag(false);
    mouseIgnored = false;
    petWin = null;
    notifyPetStatus();
    refreshTrayMenu();
  });

  notifyPetStatus();
  refreshTrayMenu();
  return true;
}

function closePetWindow() {
  stopPetDrag(false);
  mouseIgnored = false;
  if (petWin && !petWin.isDestroyed()) {
    petWin.destroy();
  }
  petWin = null;
  notifyPetStatus();
  refreshTrayMenu();
  return false;
}

function isPetOpen() {
  return !!(petWin && !petWin.isDestroyed());
}

function notifyPetStatus() {
  if (chatWin && !chatWin.isDestroyed()) {
    chatWin.webContents.send('pet:status', isPetOpen());
  }
}

// ---------- 窗口 3：独立 2.5D 江风的小屋副窗（纯视图层，关闭绝不暂停后台空间） ----------

function isRoomOpen() {
  return !!(roomWin && !roomWin.isDestroyed());
}

function notifyRoomStatus() {
  if (chatWin && !chatWin.isDestroyed()) {
    chatWin.webContents.send('room:status', isRoomOpen());
  }
}

function openRoomWindow() {
  if (quitting) return false;
  if (roomWin && !roomWin.isDestroyed()) {
    if (roomWin.isMinimized()) roomWin.restore();
    roomWin.show();
    roomWin.focus();
    notifyRoomStatus();
    refreshTrayMenu();
    return true;
  }
  const appIcon = loadAppIcon();
  roomWin = new BrowserWindow({
    width: 848, height: 648, minWidth: 640, minHeight: 480,
    icon: !appIcon.isEmpty() ? appIcon : undefined,
    frame: false, resizable: true, transparent: false,
    backgroundColor: '#efe7db',
    webPreferences: {
      preload: path.join(PET_DIR, 'preload_room.js'),
      nodeIntegration: false,
      contextIsolation: true,
    },
  });
  attachWindowGuards(roomWin);
  roomWin.loadURL('http://127.0.0.1:' + staticPort + '/room.html');
  roomWin.on('closed', () => {
    roomWin = null;
    notifyRoomStatus();
    refreshTrayMenu();
  });
  notifyRoomStatus();
  refreshTrayMenu();
  return true;
}

function closeRoomWindow() {
  if (roomWin && !roomWin.isDestroyed()) {
    roomWin.destroy();
  }
  roomWin = null;
  notifyRoomStatus();
  refreshTrayMenu();
  return false;
}

// ---------- 窗口 4：独立悬浮游戏陪玩小窗（纯内存游戏对话，不污染日常记忆） ----------

function isGameOpen() {
  return !!(gameWin && !gameWin.isDestroyed());
}

function saveGamePos() {
  if (!gameWin || gameWin.isDestroyed()) return;
  const b = gameWin.getBounds();
  const prev = loadJson(path.join(PET_DIR, 'game_pos.json')) || {};
  const next = Object.assign({}, prev, { alwaysOnTop: gameAlwaysOnTop });
  if (gameMiniMode) {
    next.miniX = b.x;
    next.miniY = b.y;
    next.miniW = b.width;
    next.miniH = b.height;
  } else {
    next.x = b.x;
    next.y = b.y;
    next.w = b.width;
    next.h = b.height;
  }
  scheduleSaveJson(path.join(PET_DIR, 'game_pos.json'), next, 350);
}

function applyGameMiniMode(isMini) {
  if (!gameWin || gameWin.isDestroyed()) return { mini: false, alwaysOnTop: gameAlwaysOnTop };
  const targetMini = !!isMini;
  if (targetMini === gameMiniMode) {
    return { mini: gameMiniMode, alwaysOnTop: gameAlwaysOnTop };
  }
  // 切换前先保存当前模式位置尺寸
  const cur = gameWin.getBounds();
  const saved = loadJson(path.join(PET_DIR, 'game_pos.json')) || {};
  if (gameMiniMode) {
    saved.miniX = cur.x; saved.miniY = cur.y; saved.miniW = cur.width; saved.miniH = cur.height;
  } else {
    saved.x = cur.x; saved.y = cur.y; saved.w = cur.width; saved.h = cur.height;
  }
  saved.alwaysOnTop = gameAlwaysOnTop;
  scheduleSaveJson(path.join(PET_DIR, 'game_pos.json'), saved, 200);

  gameMiniMode = targetMini;
  if (gameMiniMode) {
    const mw = (saved.miniW >= 260 && saved.miniW <= 560) ? saved.miniW : 310;
    const mh = (saved.miniH >= 220 && saved.miniH <= 640) ? saved.miniH : 290;
    const mx = (typeof saved.miniX === 'number') ? saved.miniX : cur.x + Math.max(0, cur.width - mw);
    const my = (typeof saved.miniY === 'number') ? saved.miniY : cur.y;
    gameWin.setMinimumSize(260, 220);
    gameWin.setBounds({ x: Math.round(mx), y: Math.round(my), width: Math.round(mw), height: Math.round(mh) });
    if (gameAlwaysOnTop) {
      try { gameWin.setAlwaysOnTop(true, 'screen-saver'); } catch (_e) {}
    }
    try { gameWin.setOpacity(gameWin.isFocused() ? 1.0 : 0.82); } catch (_e) {}
  } else {
    const fw = (saved.w >= 360 && saved.w <= 960) ? saved.w : 440;
    const fh = (saved.h >= 460 && saved.h <= 1040) ? saved.h : 640;
    const fx = (typeof saved.x === 'number') ? saved.x : Math.max(20, cur.x - Math.max(0, fw - cur.width));
    const fy = (typeof saved.y === 'number') ? saved.y : cur.y;
    gameWin.setMinimumSize(360, 460);
    gameWin.setBounds({ x: Math.round(fx), y: Math.round(fy), width: Math.round(fw), height: Math.round(fh) });
    try { gameWin.setOpacity(1.0); } catch (_e) {}
  }
  return { mini: gameMiniMode, alwaysOnTop: gameAlwaysOnTop };
}

function openGameWindow() {
  if (quitting) return false;
  if (gameWin && !gameWin.isDestroyed()) {
    if (gameWin.isMinimized()) gameWin.restore();
    gameWin.show();
    gameWin.focus();
    return true;
  }
  const appIcon = loadAppIcon();
  const saved = loadJson(path.join(PET_DIR, 'game_pos.json'));
  gameMiniMode = false;
  gameAlwaysOnTop = (saved && typeof saved.alwaysOnTop === 'boolean') ? saved.alwaysOnTop : true;
  const w = (saved && saved.w >= 360 && saved.w <= 960) ? saved.w : 440;
  const h = (saved && saved.h >= 460 && saved.h <= 1040) ? saved.h : 640;
  const opts = {
    width: w, height: h, minWidth: 360, minHeight: 460,
    icon: !appIcon.isEmpty() ? appIcon : undefined,
    frame: false, resizable: true, transparent: false,
    backgroundColor: '#f3f7fa',
    webPreferences: {
      preload: path.join(PET_DIR, 'preload_game.js'),
      nodeIntegration: false,
      contextIsolation: true,
    },
  };
  if (saved && typeof saved.x === 'number' && typeof saved.y === 'number') {
    opts.x = saved.x;
    opts.y = saved.y;
  }
  gameWin = new BrowserWindow(opts);
  attachWindowGuards(gameWin);
  if (gameAlwaysOnTop) {
    try { gameWin.setAlwaysOnTop(true, 'screen-saver'); } catch (_e) {}
  }
  gameWin.loadURL('http://127.0.0.1:' + staticPort + '/game.html');
  gameWin.on('move', saveGamePos);
  gameWin.on('resize', saveGamePos);
  gameWin.on('focus', () => {
    if (gameWin && !gameWin.isDestroyed()) {
      try { gameWin.setOpacity(1.0); } catch (_e) {}
    }
  });
  gameWin.on('blur', () => {
    if (gameWin && !gameWin.isDestroyed() && gameMiniMode) {
      try { gameWin.setOpacity(0.82); } catch (_e) {}
    }
  });
  gameWin.on('closed', () => {
    gameWin = null;
    gameMiniMode = false;
  });
  return true;
}

function closeGameWindow() {
  if (gameWin && !gameWin.isDestroyed()) {
    gameWin.destroy();
  }
  gameWin = null;
  return false;
}

// ---------- 统一系统托盘（含未读小红点） ----------

function buildBadgeIcon(base) {
  try {
    const size = 32;
    const resized = base.resize({ width: size, height: size });
    const bmp = Buffer.from(resized.toBitmap());  // BGRA
    const cx = size - 7, cy = 6, r = 5;
    for (let y = 0; y < size; y++) {
      for (let x = 0; x < size; x++) {
        const d = Math.hypot(x - cx, y - cy);
        if (d <= r + 1.2) {
          const i = (y * size + x) * 4;
          if (d <= r) {
            bmp[i] = 57; bmp[i + 1] = 57; bmp[i + 2] = 230; bmp[i + 3] = 255;
          } else {
            bmp[i] = 255; bmp[i + 1] = 255; bmp[i + 2] = 255; bmp[i + 3] = 255;
          }
        }
      }
    }
    return nativeImage.createFromBitmap(bmp, { width: size, height: size });
  } catch (_e) {
    return base;
  }
}

function setUnreadBadge(on) {
  hasUnread = !!on;
  if (!tray) return;
  tray.setImage(hasUnread && trayBadgeIcon ? trayBadgeIcon : trayBaseIcon);
}

function initTray() {
  trayBaseIcon = loadAppIcon();
  trayBadgeIcon = buildBadgeIcon(trayBaseIcon);
  tray = new Tray(trayBaseIcon);
  tray.setToolTip('江风');
  tray.on('click', () => showChatWindow());
  refreshTrayMenu();
}

function refreshTrayMenu() {
  if (!tray) return;
  const items = [
    { label: '打开聊天窗口', click: () => showChatWindow() },
    {
      label: isPetOpen() ? '关闭 Q 版桌宠' : '开启 Q 版桌宠',
      click: () => (isPetOpen() ? closePetWindow() : openPetWindow()),
    },
    {
      label: isRoomOpen() ? '关闭 2.5D 小屋' : '打开 2.5D 小屋',
      click: () => (isRoomOpen() ? closeRoomWindow() : openRoomWindow()),
    },
    { type: 'separator' },
    {
      label: '给她看当前屏幕 (' + (peekHotkey || 'Alt+Shift+K') + ')',
      click: () => triggerPeekNow(),
    },
    {
      label: '允许主动窥屏 (10%)',
      type: 'checkbox',
      checked: !!peekOn,
      click: (item) => togglePeekOn(item.checked),
    },
  ];
  if (mobileUrl) {
    items.push({ type: 'separator' });
    items.push({
      label: '复制手机端链接',
      click: () => clipboard.writeText(mobileUrl),
    });
  }
  items.push({ type: 'separator' });
  items.push({ label: '退出江风', click: () => gracefulQuit() });
  tray.setContextMenu(Menu.buildFromTemplate(items));
}

// ---------- IPC 路由（聊天窗 + 桌宠窗共用） ----------

function registerIPC() {
  // 聊天窗 IPC
  ipcMain.handle('chat:init', async () => {
    if (quitting) return { init: latestInit, petOn: false, roomOn: false };
    try {
      const init = await daemonRequest('GET', '/api/init');
      latestInit = init;
      closeAction = init.close_action || 'ask';
      mobileUrl = init.mobile_url || '';
      refreshTrayMenu();
      return { init, petOn: isPetOpen(), roomOn: isRoomOpen() };
    } catch (_e) {
      return { init: latestInit, petOn: isPetOpen(), roomOn: isRoomOpen() };
    }
  });
  ipcMain.handle('chat:send', (_e, payload) => {
    if (quitting) return { ok: false, error: '正在退出' };
    if (typeof payload === 'string') {
      return daemonRequest('POST', '/api/send', { text: payload, source: 'chat' });
    }
    if (!isPlainObject(payload)) {
      return { ok: false, error: 'invalid send payload' };
    }
    const text = String(payload.text || '');
    const image = payload.image !== undefined && payload.image !== null ? String(payload.image) : '';
    if (image) {
      if (!image.startsWith('data:image/') || image.length > MAX_CHAT_IMAGE_CHARS) {
        return { ok: false, error: '图片格式无效或体积超过 15MB 上限' };
      }
    }
    return daemonRequest('POST', '/api/send', { text, image, source: 'chat' }, 30000);
  });
  ipcMain.handle('chat:memory', (_e, opts) => {
    if (quitting) return { ok: false };
    const inc = isPlainObject(opts) && opts.includeRetired ? '?include_retired=1' : '';
    return daemonRequest('GET', '/api/memory' + inc);
  });
  ipcMain.handle('memory:update', (_e, payload) => {
    if (quitting) return { ok: false, error: '正在退出' };
    if (!isPlainObject(payload)) return { ok: false, error: 'invalid payload' };
    return daemonRequest('POST', '/api/memory/update', payload);
  });
  ipcMain.handle('memory:delete', (_e, payload) => {
    if (quitting) return { ok: false, error: '正在退出' };
    if (!isPlainObject(payload)) return { ok: false, error: 'invalid payload' };
    return daemonRequest('POST', '/api/memory/delete', payload);
  });
  ipcMain.handle('memory:restore', (_e, payload) => {
    if (quitting) return { ok: false, error: '正在退出' };
    if (!isPlainObject(payload)) return { ok: false, error: 'invalid payload' };
    return daemonRequest('POST', '/api/memory/restore', payload);
  });
  ipcMain.handle('memory:pin', (_e, payload) => {
    if (quitting) return { ok: false, error: '正在退出' };
    if (!isPlainObject(payload)) return { ok: false, error: 'invalid payload' };
    return daemonRequest('POST', '/api/memory/pin', {
      id: payload.id,
      pinned: !!payload.pinned,
    });
  });
  ipcMain.handle('memory:revisions', (_e, payload) => {
    if (quitting) return { ok: false, revisions: [], sources: [] };
    const obj = isPlainObject(payload) ? payload : {};
    const params = new URLSearchParams();
    if (obj.kind) params.set('kind', String(obj.kind));
    if (obj.key) params.set('key', String(obj.key));
    if (obj.id !== undefined && obj.id !== null) params.set('id', String(obj.id));
    return daemonRequest('GET', '/api/memory/revisions?' + params.toString());
  });
  ipcMain.handle('debug:lastContexts', (_e, limit) => {
    if (quitting) return { ok: false, items: [] };
    const n = Math.min(Math.max(1, Number(limit) || 15), 20);
    return daemonRequest('GET', '/api/debug/last_contexts?limit=' + n);
  });
  ipcMain.handle('providers:status', () => {
    if (quitting) return { ok: false };
    return daemonRequest('GET', '/api/providers/status');
  });
  ipcMain.handle('providers:test', (_e, channel) => {
    if (quitting) return { ok: false, detail: '正在退出' };
    return daemonRequest('POST', '/api/providers/test', { channel: String(channel || '') }, 18000);
  });
  ipcMain.handle('memory:backfillEmbeddings', (_e, payload) => {
    if (quitting) return { ok: false, error: '正在退出' };
    const obj = isPlainObject(payload) ? payload : {};
    return daemonRequest('POST', '/api/memory/backfill_embeddings', {
      force_upgrade: !!obj.force_upgrade,
    });
  });
  ipcMain.handle('space:state', () => {
    if (quitting) return { ok: false };
    return daemonRequest('GET', '/api/space/state');
  });
  ipcMain.handle('space:somatic', () => {
    if (quitting) return { ok: false, traces: [] };
    return daemonRequest('GET', '/api/space/somatic');
  });
  ipcMain.handle('space:touch', (_e, payload) => {
    if (quitting) return { ok: false };
    const obj = isPlainObject(payload) ? payload : {};
    const src = (obj.source === 'chibi' || obj.source === 'room') ? obj.source : 'room';
    const act = (obj.action === 'poke') ? 'poke' : 'pat';
    return daemonRequest('POST', '/api/space/touch', { source: src, action: act });
  });
  ipcMain.handle('space:stepNow', () => {
    if (quitting) return { ok: false };
    return daemonRequest('POST', '/api/space/step_now', {});
  });
  ipcMain.handle('space:testSvg', () => {
    if (quitting) return { ok: false };
    return daemonRequest('POST', '/api/space/test_svg', {}, 30000);
  });
  ipcMain.handle('kawakaze:writeDiary', async () => {
    if (quitting) return { ok: false, error: '正在退出' };
    try {
      return await daemonRequest('POST', '/api/diary/write', {}, 45000);
    } catch (err) {
      return {
        ok: false,
        error: (err && err.message === 'timeout') ? '写日记超时，请稍后再试' : '连接核心异常',
      };
    }
  });
  ipcMain.handle('evolve:get', async () => {
    if (quitting) return { ok: false, error: '正在退出' };
    try {
      return await daemonRequest('GET', '/api/evolve');
    } catch (_err) {
      return { ok: false, error: '连接核心异常' };
    }
  });
  ipcMain.handle('evolve:run', async (_e, payload) => {
    if (quitting) return { ok: false, error: '正在退出' };
    const obj = isPlainObject(payload) ? payload : {};
    const body = {
      bootstrap: !!obj.bootstrap,
      force: obj.force !== undefined ? !!obj.force : true,
    };
    try {
      return await daemonRequest('POST', '/api/evolve/run', body, 45000);
    } catch (err) {
      return {
        ok: false,
        error: (err && err.message === 'timeout') ? '整理关系札记超时，请稍后再试' : '连接核心异常',
      };
    }
  });
  ipcMain.handle('evolve:drop', async (_e, payload) => {
    if (quitting) return { ok: false, error: '正在退出' };
    if (!isPlainObject(payload) ||
        typeof payload.section !== 'string' || !payload.section.trim() ||
        typeof payload.id !== 'string' || !payload.id.trim()) {
      return { ok: false, error: 'invalid drop payload' };
    }
    try {
      return await daemonRequest('POST', '/api/evolve/drop', {
        section: payload.section.trim(),
        id: payload.id.trim(),
      });
    } catch (_err) {
      return { ok: false, error: '连接核心异常' };
    }
  });
  ipcMain.handle('evolve:rollback', async () => {
    if (quitting) return { ok: false, error: '正在退出' };
    try {
      return await daemonRequest('POST', '/api/evolve/rollback', {});
    } catch (_err) {
      return { ok: false, error: '连接核心异常' };
    }
  });
  ipcMain.handle('weather:refresh', async () => {
    if (quitting) return { ok: false, error: '正在退出' };
    try {
      return await daemonRequest('POST', '/api/weather/refresh', {}, 12000);
    } catch (err) {
      return {
        ok: false,
        error: (err && err.message === 'timeout') ? '获取天气超时' : '连接核心异常',
      };
    }
  });
  ipcMain.handle('chat:setKey', (_e, payload) => {
    if (quitting) return { ok: false, error: '正在退出' };
    if (typeof payload === 'string') {
      return daemonRequest('POST', '/api/set_key', { api_key: payload });
    }
    const obj = isPlainObject(payload) ? payload : {};
    return daemonRequest('POST', '/api/set_key', {
      api_key: String(obj.api_key || ''),
      vision_key: obj.vision_key !== undefined ? String(obj.vision_key || '') : undefined,
      clear_vision: !!obj.clear_vision,
    });
  });
  ipcMain.handle('pet:toggle', () => {
    if (quitting) return false;
    return isPetOpen() ? closePetWindow() : openPetWindow();
  });
  ipcMain.handle('room:toggle', () => {
    if (quitting) return false;
    return isRoomOpen() ? closeRoomWindow() : openRoomWindow();
  });
  ipcMain.handle('game:toggle', () => {
    if (quitting) return false;
    return isGameOpen() ? closeGameWindow() : openGameWindow();
  });
  ipcMain.handle('games:status', () => {
    if (quitting) return { ok: false };
    return daemonRequest('GET', '/api/games/status', null, 8000);
  });
  ipcMain.handle('games:start', (_e, payload) => {
    if (quitting) return { ok: false, error: '正在退出' };
    const obj = isPlainObject(payload) ? payload : {};
    const body = { game: String(obj.game || '') };
    if (obj.mode !== undefined) body.mode = String(obj.mode);
    if (isPlainObject(obj.config)) body.config = obj.config;
    if (obj.space_policy !== undefined) body.space_policy = String(obj.space_policy);
    return daemonRequest('POST', '/api/games/start', body, 20000);
  });
  ipcMain.handle('games:stop', (_e, payload) => {
    if (quitting) return { ok: false, error: '正在退出' };
    const obj = isPlainObject(payload) ? payload : {};
    return daemonRequest('POST', '/api/games/stop', {
      game: String(obj.game || ''),
    }, 10000);
  });
  ipcMain.handle('games:config', (_e, payload) => {
    if (quitting) return { ok: false, error: '正在退出' };
    const obj = isPlainObject(payload) ? payload : {};
    const body = { game: String(obj.game || '') };
    if (obj.mode !== undefined) body.mode = String(obj.mode);
    if (isPlainObject(obj.config)) body.config = obj.config;
    return daemonRequest('POST', '/api/games/config', body);
  });
  ipcMain.handle('games:chat', (_e, payload) => {
    if (quitting) return { ok: false, error: '正在退出' };
    const obj = isPlainObject(payload) ? payload : {};
    return daemonRequest('POST', '/api/games/chat', {
      game: String(obj.game || ''),
      text: String(obj.text || ''),
    }, 35000);
  });
  ipcMain.handle('game:setMini', (_e, isMini) => {
    if (quitting) return { mini: false, alwaysOnTop: gameAlwaysOnTop };
    return applyGameMiniMode(!!isMini);
  });
  ipcMain.handle('game:setPin', (_e, pinned) => {
    if (quitting) return { alwaysOnTop: gameAlwaysOnTop };
    gameAlwaysOnTop = !!pinned;
    if (gameWin && !gameWin.isDestroyed()) {
      try {
        gameWin.setAlwaysOnTop(gameAlwaysOnTop, gameAlwaysOnTop ? 'screen-saver' : 'normal');
      } catch (_e) {}
    }
    saveGamePos();
    return { alwaysOnTop: gameAlwaysOnTop };
  });
  ipcMain.on('game:setOpacity', (_e, val) => {
    if (quitting || !gameWin || gameWin.isDestroyed()) return;
    const num = Math.max(0.45, Math.min(1.0, Number(val) || 1.0));
    try { gameWin.setOpacity(num); } catch (_e) {}
  });
  ipcMain.on('game:minimize', () => {
    if (quitting) return;
    if (gameWin && !gameWin.isDestroyed()) gameWin.minimize();
  });
  ipcMain.on('game:close', () => {
    if (quitting) return;
    closeGameWindow();
  });
  ipcMain.handle('world:assets', (_e, knownHashes) => {
    if (quitting) return { ok: false };
    const extra = isPlainObject(knownHashes) && Object.keys(knownHashes).length
      ? { 'X-Asset-Hashes': JSON.stringify(knownHashes) }
      : null;
    return daemonRequest('GET', '/api/world/assets', null, 15000, extra);
  });
  ipcMain.handle('world:layout', (_e, patch) => {
    if (quitting) return { ok: false, error: '正在退出' };
    if (!isPlainObject(patch) || typeof patch.item_id !== 'string' || !patch.item_id.trim()) {
      return { ok: false, error: 'invalid layout payload' };
    }
    return daemonRequest('POST', '/api/world/layout', patch);
  });
  ipcMain.handle('world:regenerate', (_e, payload) => {
    if (quitting) return { ok: false, error: '正在退出' };
    if (!isPlainObject(payload) ||
        typeof payload.kind !== 'string' || !payload.kind.trim() ||
        typeof payload.id !== 'string' || !payload.id.trim()) {
      return { ok: false, error: 'invalid regenerate payload' };
    }
    return daemonRequest('POST', '/api/world/regenerate_asset', payload);
  });
  ipcMain.on('room:minimize', () => {
    if (quitting) return;
    if (roomWin && !roomWin.isDestroyed()) roomWin.minimize();
  });
  ipcMain.on('room:close', () => {
    if (quitting) return;
    closeRoomWindow();
  });
  ipcMain.handle('app:copyMobile', () => {
    if (quitting || !mobileUrl) return false;
    clipboard.writeText(mobileUrl);
    return true;
  });

  ipcMain.on('win:stageMode', (_e, on) => {
    if (quitting) return;
    applyChatStageMode(on);
  });
  ipcMain.on('win:minimize', () => {
    if (quitting) return;
    if (chatWin && !chatWin.isDestroyed()) chatWin.minimize();
  });
  ipcMain.on('win:hide', () => {
    if (quitting) return;
    if (chatWin && !chatWin.isDestroyed()) chatWin.hide();
  });
  ipcMain.on('win:requestClose', () => {
    if (quitting) return;
    handleChatCloseRequest();
  });
  ipcMain.on('app:quit', () => gracefulQuit());

  // 桌宠窗 IPC（零文件桥：直接走 HTTP 发给 core_daemon）
  ipcMain.on('chatSend', (_e, text) => {
    if (quitting) return;
    const t = String(text || '').trim();
    if (!t) return;
    daemonRequest('POST', '/api/send', { text: t, source: 'pet' }).catch(() => {});
  });
  ipcMain.on('spaceStep', () => {
    if (quitting) return;
    daemonRequest('POST', '/api/space/step_now', {}).catch(() => {});
  });
  ipcMain.on('wheelScale', (_e, dir) => {
    if (quitting || !petWin || petWin.isDestroyed()) return;
    if (typeof dir !== 'number' || !Number.isFinite(dir) || dir === 0) return;
    const cur = curW / PET_W;
    const next = dir > 0 ? cur * (1 + SCALE_STEP) : cur / (1 + SCALE_STEP);
    applyPetScale(next, screen.getCursorScreenPoint());
  });
  ipcMain.on('setIgnoreMouse', (_e, ignore) => {
    if (quitting || !petWin || petWin.isDestroyed()) return;
    const next = !!ignore && !dragTimer;
    if (next === mouseIgnored) return;
    mouseIgnored = next;
    try { petWin.setIgnoreMouseEvents(next, { forward: true }); } catch (_e) {}
  });
  ipcMain.on('dragStart', () => {
    if (quitting || !petWin || petWin.isDestroyed()) return;
    mouseIgnored = false;
    try { petWin.setIgnoreMouseEvents(false); } catch (_e) {}
    const cur = screen.getCursorScreenPoint();
    const [wx, wy] = petWin.getPosition();
    dragOffset = { x: cur.x - wx, y: cur.y - wy };
    dragStartedAt = Date.now();
    clearInterval(dragTimer);
    dragTimer = setInterval(() => {
      if (quitting || !petWin || petWin.isDestroyed() || !dragOffset) {
        stopPetDrag(false);
        return;
      }
      // 失焦或超时兜底释放，防拖出窗口外松手永久粘连
      if (!petWin.isFocused() || (Date.now() - dragStartedAt > 30000)) {
        stopPetDrag(true);
        return;
      }
      const c = screen.getCursorScreenPoint();
      petWin.setBounds({
        x: Math.round(c.x - dragOffset.x),
        y: Math.round(c.y - dragOffset.y),
        width: curW, height: curH,
      }, false);
    }, 16);
  });
  ipcMain.on('dragEnd', () => {
    stopPetDrag(!quitting);
  });
}

// ---------- 安全退出（先等退出蒸馏，再一起收干净） ----------

async function gracefulQuit() {
  if (quitting) return;
  quitting = true;
  if (daemonRestartTimer) {
    clearTimeout(daemonRestartTimer);
    daemonRestartTimer = null;
  }
  daemonRestarting = false;
  try { globalShortcut.unregisterAll(); } catch (_e) {}
  clearInterval(cursorTimer);
  cursorTimer = null;
  clearInterval(petKeepTimer);
  petKeepTimer = null;
  stopPetDrag(false);
  if (sseReconnectTimer) {
    clearTimeout(sseReconnectTimer);
    sseReconnectTimer = null;
  }
  if (sseReq) {
    try { sseReq.removeAllListeners(); } catch (_e) {}
    try { sseReq.destroy(); } catch (_e) {}
    sseReq = null;
  }
  flushPendingJsonWrites();
  if (petWin && !petWin.isDestroyed()) petWin.destroy();
  if (roomWin && !roomWin.isDestroyed()) roomWin.destroy();

  try {
    await daemonRequest('POST', '/api/shutdown', {}, 28000);
  } catch (_e) {}

  if (daemonProc && !daemonProc.killed) {
    try { daemonProc.kill(); } catch (_e) {}
  }
  if (staticServer) {
    try { staticServer.close(); } catch (_e) {}
    staticServer = null;
  }
  if (tray) { try { tray.destroy(); } catch (_e) {} }
  if (chatWin && !chatWin.isDestroyed()) chatWin.destroy();
  app.quit();
}

// ---------- 启动入口 ----------

// GPU 进程异常退出时自动重载桌宠页，防变透明幽灵窗（60s 内最多重载 3 次）
app.on('child-process-gone', (_e, details) => {
  if (details && details.type === 'GPU' && petWin && !petWin.isDestroyed() && !quitting) {
    safeReloadPet(800);
  }
});

app.on('second-instance', () => showChatWindow());
app.on('will-quit', () => {
  try { globalShortcut.unregisterAll(); } catch (_e) {}
});
app.on('window-all-closed', () => { /* 托盘常驻，不自动退出 */ });

if (gotLock) {
  app.whenReady().then(async () => {
    try {
      staticPort = await startStaticServer();
      await startDaemon();
      latestInit = await daemonRequest('GET', '/api/init');
      closeAction = latestInit.close_action || 'ask';
      mobileUrl = latestInit.mobile_url || '';
      if (typeof latestInit.peek_on === 'boolean') peekOn = latestInit.peek_on;
      if (typeof latestInit.peek_hotkey === 'string' && latestInit.peek_hotkey.trim()) {
        peekHotkey = latestInit.peek_hotkey.trim();
      }

      registerIPC();
      registerPeekHotkey();
      initTray();
      createChatWindow();
      if (latestInit.pet_default_on !== false) {
        openPetWindow();
      }
      connectSSE();
    } catch (err) {
      dialog.showErrorBox('江风启动失败', String(err && err.message || err));
      quitting = true;
      if (daemonProc && !daemonProc.killed) {
        try { daemonProc.kill(); } catch (_e) {}
      }
      if (staticServer) {
        try { staticServer.close(); } catch (_e) {}
        staticServer = null;
      }
      app.quit();
    }
  });
}
