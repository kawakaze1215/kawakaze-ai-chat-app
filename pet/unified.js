// 江风（Kawakaze）· 方案 A 合体主程序（2026-11-26）
// 单一 Electron 实例 + 统一系统托盘 + 聊天主窗 + 透明 Live2D 桌宠窗
// 后台自动托管无界面 Python 核心大脑（core_daemon.py），全程本地 HTTP + SSE（<5ms，零文件轮询）。

const {
  app, BrowserWindow, Tray, Menu, Notification,
  ipcMain, screen, clipboard, dialog, nativeImage, globalShortcut,
} = require('electron');
const { spawn } = require('child_process');
const path = require('path');
const http = require('http');
const fs = require('fs');

const PET_DIR = __dirname;
const ROOT_DIR = path.resolve(PET_DIR, '..');
const ICO_PATH = path.join(ROOT_DIR, 'kawakaze.ico');
const DAEMON_EXE = path.join(ROOT_DIR, 'core_daemon.exe');
const DAEMON_SCRIPT = path.join(ROOT_DIR, 'core_daemon.py');

// 单实例锁：重复双击直接顶出聊天窗口
const gotLock = app.requestSingleInstanceLock();
if (!gotLock) {
  app.quit();
}

let staticPort = 0;
let daemonProc = null;
let daemonPort = 0;
let daemonToken = '';
let sseReq = null;
let quitting = false;

let chatWin = null;
let petWin = null;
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
let mouseIgnored = false;
let cursorTimer = null;

// ---------- 本地静态资源服务（给聊天页与 Live2D 模型用） ----------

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
    '.ico': 'image/x-icon',
    '.moc3': 'application/octet-stream',
  };
  const imgDir = path.join(ROOT_DIR, 'data', 'images');
  return new Promise((resolve) => {
    const srv = http.createServer((req, res) => {
      const p = decodeURIComponent(req.url.split('?')[0]);
      // 本地聊天图片预览路由：/local-image/<安全文件名>
      if (p.startsWith('/local-image/')) {
        const name = p.slice('/local-image/'.length);
        if (!/^[A-Za-z0-9._-]{4,80}$/.test(name) || name.includes('..')) {
          res.writeHead(400); res.end('bad'); return;
        }
        const fp = path.join(imgDir, name);
        if (!fp.startsWith(imgDir) || !fs.existsSync(fp)) {
          res.writeHead(404); res.end('not found'); return;
        }
        res.writeHead(200, {
          'Content-Type': mime[path.extname(fp).toLowerCase()] || 'image/jpeg',
          'Cache-Control': 'private, max-age=86400',
        });
        fs.createReadStream(fp).pipe(res);
        return;
      }
      const rel = (p === '/' ? '/chat.html' : p).replace(/^\/+/, '');
      const f = path.join(PET_DIR, rel);
      if (!f.startsWith(PET_DIR) || !fs.existsSync(f) || fs.statSync(f).isDirectory()) {
        res.writeHead(404);
        res.end('not found');
        return;
      }
      res.writeHead(200, {
        'Content-Type': mime[path.extname(f)] || 'application/octet-stream',
      });
      fs.createReadStream(f).pipe(res);
    });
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
    daemonProc = proc;
    let buf = '';
    let errBuf = '';
    let settled = false;
    const timer = setTimeout(() => {
      if (!settled) {
        settled = true;
        reject(new Error('核心大脑启动超时：\n' + errBuf));
      }
    }, 15000);

    proc.stdout.on('data', (chunk) => {
      buf += chunk.toString('utf8');
      const idx = buf.indexOf('\n');
      if (idx !== -1 && !settled) {
        const line = buf.slice(0, idx).trim();
        const m = line.match(/^READY\s+(\d+)\s+(\S+)$/);
        if (m) {
          settled = true;
          clearTimeout(timer);
          daemonPort = Number(m[1]);
          daemonToken = m[2];
          resolve();
        }
      }
    });
    proc.stderr.on('data', (chunk) => {
      errBuf += chunk.toString('utf8');
      if (errBuf.length > 4000) errBuf = errBuf.slice(-4000);
    });
    proc.on('exit', (code) => {
      if (!settled) {
        settled = true;
        clearTimeout(timer);
        reject(new Error('核心大脑提前退出（code=' + code + '）：\n' + errBuf));
      }
    });
  });
}

function daemonRequest(method, urlPath, bodyObj, timeoutMs = 15000) {
  return new Promise((resolve, reject) => {
    const payload = bodyObj ? Buffer.from(JSON.stringify(bodyObj), 'utf8') : null;
    const req = http.request({
      host: '127.0.0.1',
      port: daemonPort,
      path: urlPath,
      method,
      headers: {
        'X-Kawakaze-Token': daemonToken,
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

function pushToPet(js) {
  if (!petWin || petWin.isDestroyed()) return;
  petWin.webContents.executeJavaScript(js).catch(() => {});
}

function syncPetState(d) {
  if (!d) return;
  const cmds = [];
  if (typeof d.live2d_emotion === 'string') {
    cmds.push('window.setEmotion&&window.setEmotion(' + JSON.stringify(d.live2d_emotion) + ')');
  }
  if (typeof d.talking === 'boolean') {
    cmds.push('window.setTalking&&window.setTalking(' + d.talking + ')');
  }
  if (typeof d.sleeping === 'boolean') {
    cmds.push('window.setSleeping&&window.setSleeping(' + d.sleeping + ')');
  }
  if (cmds.length) pushToPet(cmds.join(';'));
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
  pushToPet(
    'window.onPetMsg&&window.onPetMsg(' +
    JSON.stringify(t) + ',' + petMsgSeq + ',' + (Number(secs) || 12) + ',' +
    (!!skipLip) + ',' + JSON.stringify(o) + ')'
  );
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
  pushToPet('window.triggerPeekGlance&&window.triggerPeekGlance()');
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

function connectSSE() {
  if (quitting || !daemonPort) return;
  const req = http.get({
    host: '127.0.0.1',
    port: daemonPort,
    path: '/api/events',
    headers: { 'X-Kawakaze-Token': daemonToken },
  }, (res) => {
    let buf = '';
    res.setEncoding('utf8');
    res.on('data', (chunk) => {
      buf += chunk;
      let sep;
      while ((sep = buf.indexOf('\n\n')) !== -1) {
        const raw = buf.slice(0, sep);
        buf = buf.slice(sep + 2);
        let evName = 'message';
        let dataLines = [];
        for (const line of raw.split('\n')) {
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
    res.on('end', () => {
      if (!quitting) setTimeout(connectSSE, 1000);
    });
  });
  req.on('error', () => {
    if (!quitting) setTimeout(connectSSE, 1000);
  });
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
  } else if (event === 'meta') {
    if (typeof data.peek_on === 'boolean') {
      peekOn = data.peek_on;
      refreshTrayMenu();
    }
  } else if (event === 'peek_notice') {
    pushToPet('window.triggerPeekGlance&&window.triggerPeekGlance()');
  } else if (event === 'user_msg') {
    petStreamedLip = false;
  } else if (event === 'chunk') {
    const piece = (data && typeof data.text === 'string') ? data.text : '';
    if (piece) {
      if (!petStreamedLip) {
        petStreamedLip = true;
        pushToPet(
          'window.resetLip&&window.resetLip();' +
          'window.pushLipChunk&&window.pushLipChunk(' + JSON.stringify(piece) + ')'
        );
      } else {
        pushToPet(
          'window.pushLipChunk&&window.pushLipChunk(' + JSON.stringify(piece) + ')'
        );
      }
    }
  } else if (event === 'pet_state') {
    if (latestInit) Object.assign(latestInit, data);
    syncPetState(data);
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
}

// ---------- 窗口 1：聊天主窗 ----------

function loadJson(file) {
  try { return JSON.parse(fs.readFileSync(file, 'utf8')); }
  catch (_e) { return null; }
}
function saveJson(file, obj) {
  try { fs.writeFileSync(file, JSON.stringify(obj), 'utf8'); } catch (_e) {}
}

const STAGE_WIDTH = 300;
let chatStageOn = true;

function createChatWindow() {
  const posFile = path.join(PET_DIR, 'chat_pos.json');
  const saved = loadJson(posFile);
  const { workArea } = screen.getPrimaryDisplay();
  const hasStageVer = !!(saved && saved.stageVer === 1);
  chatStageOn = hasStageVer ? (saved.stageOn !== false) : true;
  const defaultW = chatStageOn
    ? Math.min(780, Math.round(workArea.width * 0.56))
    : Math.min(460, Math.round(workArea.width * 0.28));
  const w = (hasStageVer && saved && saved.w >= (chatStageOn ? 640 : 360))
    ? saved.w : defaultW;
  const h = (saved && saved.h >= 500) ? saved.h : Math.min(700, Math.round(workArea.height * 0.68));
  let x = (saved && typeof saved.x === 'number') ? saved.x : Math.round(workArea.x + (workArea.width - w) / 2);
  let y = (saved && typeof saved.y === 'number') ? saved.y : Math.round(workArea.y + (workArea.height - h) / 2);
  x = Math.max(workArea.x, Math.min(x, workArea.x + workArea.width - w));
  y = Math.max(workArea.y, Math.min(y, workArea.y + workArea.height - h));

  chatWin = new BrowserWindow({
    width: w, height: h, x, y,
    minWidth: chatStageOn ? 640 : 360, minHeight: 500,
    title: '江风',
    icon: fs.existsSync(ICO_PATH) ? ICO_PATH : undefined,
    frame: false,
    backgroundColor: '#d9ebf2',
    show: false,
    webPreferences: {
      preload: path.join(PET_DIR, 'preload_chat.js'),
      nodeIntegration: false,
      contextIsolation: true,
    },
  });
  chatWin.loadURL('http://127.0.0.1:' + staticPort + '/chat.html');
  chatWin.once('ready-to-show', () => chatWin.show());
  chatWin.on('focus', () => {
    setUnreadBadge(false);
    pushToPet('window.clearUnreadFold&&window.clearUnreadFold()');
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
  saveJson(posFile, {
    x: b.x, y: b.y, w: b.width, h: b.height,
    stageOn: chatStageOn, stageVer: 1,
  });
}

function applyChatStageMode(on) {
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
  saveJson(path.join(PET_DIR, 'pos.json'), { x, y, s: +(curW / PET_W).toFixed(3), v: 3 });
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
  if (petWin && !petWin.isDestroyed()) {
    petWin.show();
    notifyPetStatus();
    return true;
  }
  const { workArea } = screen.getPrimaryDisplay();
  const saved = loadJson(path.join(PET_DIR, 'pos.json'));
  const hasChibiPos = !!(saved && saved.v === 3);
  let scale = 1;
  if (hasChibiPos && typeof saved.s === 'number') {
    scale = Math.min(Math.max(saved.s, SCALE_MIN), SCALE_MAX);
    curW = Math.round(PET_W * scale);
    curH = Math.round(PET_H * scale);
  } else {
    curW = PET_W; curH = PET_H;
  }
  let px = workArea.x + workArea.width - curW - 36;
  let py = workArea.y + workArea.height - curH - 12;
  if (hasChibiPos && typeof saved.x === 'number' && typeof saved.y === 'number') {
    const sy = saved.y;
    const visible = screen.getAllDisplays().some((d) => {
      const a = d.workArea;
      return saved.x + curW > a.x + 30 && saved.x < a.x + a.width - 30 &&
             sy + curH > a.y + 30 && sy < a.y + a.height - 30;
    });
    if (visible) {
      px = saved.x;
      py = Math.max(workArea.y - Math.round(curH * 0.15), Math.min(sy, workArea.y + workArea.height - curH));
    }
  }

  petWin = new BrowserWindow({
    width: curW, height: curH, x: px, y: py,
    transparent: true, frame: false, resizable: false,
    alwaysOnTop: true, skipTaskbar: true, hasShadow: false, focusable: true,
    webPreferences: {
      preload: path.join(PET_DIR, 'preload.js'),
      nodeIntegration: false,
      contextIsolation: true,
      backgroundThrottling: false,
    },
  });
  petWin.setAlwaysOnTop(true, 'screen-saver');
  petWin.loadURL('http://127.0.0.1:' + staticPort + '/chibi.html');
  petWin.on('resize', fixPetBounds);

  petWin.webContents.on('did-finish-load', () => {
    if (latestInit) syncPetState(latestInit);
    // 20fps 全局光标余光 + 透明穿透（静止超 9.5s 休眠省电）
    clearInterval(cursorTimer);
    let lastCx = null, lastCy = null, lastMoveAt = Date.now(), idleSent = false;
    cursorTimer = setInterval(() => {
      if (!petWin || petWin.isDestroyed()) return;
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

  const keepTimer = setInterval(() => {
    if (!petWin || petWin.isDestroyed()) return;
    try {
      if (petWin.isMinimized()) petWin.restore();
      if (!petWin.isVisible()) petWin.showInactive();
      petWin.setAlwaysOnTop(true, 'screen-saver');
    } catch (_e) {}
  }, 10000);

  petWin.webContents.on('render-process-gone', (_e, details) => {
    if (!petWin || petWin.isDestroyed() || quitting) return;
    if (details && details.reason !== 'clean-exit') {
      setTimeout(() => {
        if (petWin && !petWin.isDestroyed()) petWin.reload();
      }, 600);
    }
  });

  petWin.on('closed', () => {
    clearInterval(cursorTimer);
    cursorTimer = null;
    clearInterval(keepTimer);
    clearInterval(dragTimer);
    dragTimer = null;
    petWin = null;
    notifyPetStatus();
    refreshTrayMenu();
  });

  notifyPetStatus();
  refreshTrayMenu();
  return true;
}

function closePetWindow() {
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
  trayBaseIcon = fs.existsSync(ICO_PATH)
    ? nativeImage.createFromPath(ICO_PATH)
    : nativeImage.createEmpty();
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
    try {
      const init = await daemonRequest('GET', '/api/init');
      latestInit = init;
      closeAction = init.close_action || 'ask';
      mobileUrl = init.mobile_url || '';
      refreshTrayMenu();
      return { init, petOn: isPetOpen() };
    } catch (_e) {
      return { init: latestInit, petOn: isPetOpen() };
    }
  });
  ipcMain.handle('chat:send', (_e, payload) => {
    if (typeof payload === 'string') {
      return daemonRequest('POST', '/api/send', { text: payload, source: 'chat' });
    }
    const text = String((payload && payload.text) || '');
    const image = String((payload && payload.image) || '');
    return daemonRequest('POST', '/api/send', { text, image, source: 'chat' }, 30000);
  });
  ipcMain.handle('chat:memory', () => daemonRequest('GET', '/api/memory'));
  ipcMain.handle('kawakaze:writeDiary', async () => {
    try {
      return await daemonRequest('POST', '/api/diary/write', {}, 45000);
    } catch (err) {
      return {
        ok: false,
        error: (err && err.message === 'timeout') ? '写日记超时，请稍后再试' : '连接核心异常',
      };
    }
  });
  ipcMain.handle('weather:refresh', async () => {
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
    if (typeof payload === 'string') {
      return daemonRequest('POST', '/api/set_key', { api_key: payload });
    }
    const obj = (payload && typeof payload === 'object') ? payload : {};
    return daemonRequest('POST', '/api/set_key', {
      api_key: String(obj.api_key || ''),
      vision_key: obj.vision_key !== undefined ? String(obj.vision_key || '') : undefined,
      clear_vision: !!obj.clear_vision,
    });
  });
  ipcMain.handle('pet:toggle', () =>
    (isPetOpen() ? closePetWindow() : openPetWindow()));
  ipcMain.handle('app:copyMobile', () => {
    if (!mobileUrl) return false;
    clipboard.writeText(mobileUrl);
    return true;
  });

  ipcMain.on('win:stageMode', (_e, on) => applyChatStageMode(on));
  ipcMain.on('win:minimize', () => { if (chatWin && !chatWin.isDestroyed()) chatWin.minimize(); });
  ipcMain.on('win:hide', () => { if (chatWin && !chatWin.isDestroyed()) chatWin.hide(); });
  ipcMain.on('win:requestClose', () => handleChatCloseRequest());
  ipcMain.on('app:quit', () => gracefulQuit());

  // 桌宠窗 IPC（零文件桥：直接走 HTTP 发给 core_daemon）
  ipcMain.on('chatSend', (_e, text) => {
    const t = String(text || '').trim();
    if (!t) return;
    daemonRequest('POST', '/api/send', { text: t, source: 'pet' }).catch(() => {});
  });
  ipcMain.on('wheelScale', (_e, dir) => {
    if (!petWin || petWin.isDestroyed()) return;
    const cur = curW / PET_W;
    const next = dir > 0 ? cur * (1 + SCALE_STEP) : cur / (1 + SCALE_STEP);
    applyPetScale(next, screen.getCursorScreenPoint());
  });
  ipcMain.on('setIgnoreMouse', (_e, ignore) => {
    if (!petWin || petWin.isDestroyed()) return;
    const next = !!ignore && !dragTimer;
    if (next === mouseIgnored) return;
    mouseIgnored = next;
    try { petWin.setIgnoreMouseEvents(next, { forward: true }); } catch (_e) {}
  });
  ipcMain.on('dragStart', () => {
    if (!petWin || petWin.isDestroyed()) return;
    mouseIgnored = false;
    try { petWin.setIgnoreMouseEvents(false); } catch (_e) {}
    const cur = screen.getCursorScreenPoint();
    const [wx, wy] = petWin.getPosition();
    dragOffset = { x: cur.x - wx, y: cur.y - wy };
    clearInterval(dragTimer);
    dragTimer = setInterval(() => {
      if (!petWin || petWin.isDestroyed()) return;
      const c = screen.getCursorScreenPoint();
      petWin.setBounds({
        x: Math.round(c.x - dragOffset.x),
        y: Math.round(c.y - dragOffset.y),
        width: curW, height: curH,
      }, false);
    }, 16);
  });
  ipcMain.on('dragEnd', () => {
    clearInterval(dragTimer);
    dragTimer = null;
    savePetPos();
  });
}

// ---------- 安全退出（先等退出蒸馏，再一起收干净） ----------

async function gracefulQuit() {
  if (quitting) return;
  quitting = true;
  try { globalShortcut.unregisterAll(); } catch (_e) {}
  clearInterval(cursorTimer);
  clearInterval(dragTimer);
  if (sseReq) { try { sseReq.destroy(); } catch (_e) {} }
  if (petWin && !petWin.isDestroyed()) petWin.destroy();

  try {
    await daemonRequest('POST', '/api/shutdown', {}, 28000);
  } catch (_e) {}

  if (daemonProc && !daemonProc.killed) {
    try { daemonProc.kill(); } catch (_e) {}
  }
  if (tray) { try { tray.destroy(); } catch (_e) {} }
  if (chatWin && !chatWin.isDestroyed()) chatWin.destroy();
  app.quit();
}

// ---------- 启动入口 ----------

// GPU 进程异常退出时自动重载桌宠页，防变透明幽灵窗
app.on('child-process-gone', (_e, details) => {
  if (details && details.type === 'GPU' && petWin && !petWin.isDestroyed() && !quitting) {
    setTimeout(() => {
      if (petWin && !petWin.isDestroyed()) petWin.reload();
    }, 800);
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
      app.quit();
    }
  });
}
