/* 江风（Kawakaze）· 2.5 头身 Q 版透明悬浮桌宠引擎（2026-11-28）
 * 移植自「碧蓝航线江风Q版形象设计」纯 Canvas 2D 软件平滑贝塞尔渲染器与弹簧物理，
 * 完整实现 unified.js 宿主协议（10 档微表情 / 流式字符真口型 / 窥屏斜瞄 / 睡眠枕头 /
 * 透明像素穿透 / 全屏拖动拎起摆锤物理 / 摸头微反馈与粒子 / 滚轮缩放 / 迷你输入条 / 未读折角）。
 */

const canvas = document.getElementById('pet-canvas');
const ctx = canvas.getContext('2d', { willReadFrequently: true });
const particlesEl = document.getElementById('particles');
const bubbleEl = document.getElementById('bubble');
const bubbleTagEl = document.getElementById('bubble-tag');
const bubbleBodyEl = document.getElementById('bubble-body');
const unreadFoldEl = document.getElementById('unread-fold');
const hotzoneEl = document.getElementById('hotzone');
const inputbarEl = document.getElementById('inputbar');
const chatinputEl = document.getElementById('chatinput');
const chatsendEl = document.getElementById('chatsend');
const ctxMenuEl = document.getElementById('ctx-menu');
const ctxPatrolBtn = document.getElementById('ctx-patrol');
const ctxPatBtn = document.getElementById('ctx-pat');
const ctxHideBubbleBtn = document.getElementById('ctx-hide-bubble');
const IS_ROOM_EMBED = new URLSearchParams(window.location.search).get('embed') === 'room';
let roomWalking = false;
if (IS_ROOM_EMBED) {
  [bubbleEl, unreadFoldEl, hotzoneEl, inputbarEl, ctxMenuEl, document.getElementById('prop-sticker')].forEach((el) => {
    if (el) el.style.display = 'none';
  });
}

// 逻辑渲染坐标系（人物稳稳居中在窗口下部 ~68% 区域，底部落脚 y=277，上方留出完整气泡区）
const LOGICAL_W = 220;
const LOGICAL_H = 300;
const CHAR_OX = 210;  // 原型绘图坐标中心 X
const CHAR_OY = 46;   // 人物整体相对逻辑画布向下偏移，落脚于 y ≈ 277（窗口 ~90% 高度）
const DEG = Math.PI / 180;
const clamp = (v, lo, hi) => Math.max(lo, Math.min(hi, v));

let canvasW = 280;
let canvasH = 380;
let dpr = 1;

function resizeCanvas() {
  canvasW = Math.max(140, Math.round(window.innerWidth || 280));
  canvasH = Math.max(180, Math.round(window.innerHeight || 380));
  dpr = Math.min(window.devicePixelRatio || 1, 2);
  canvas.width = Math.round(canvasW * dpr);
  canvas.height = Math.round(canvasH * dpr);
}
window.addEventListener('resize', resizeCanvas);
resizeCanvas();

/* ---------- 软件平滑贝塞尔细分绘制（免疫 GPU 折线失真） ---------- */
function traceSmoothPath(c, cmds) {
  const STEPS = 18;
  c.beginPath();
  let sx = 0, sy = 0;
  for (let idx = 0; idx < cmds.length; idx++) {
    const cmd = cmds[idx];
    const op = cmd[0];
    if (op === 'M') {
      sx = cmd[1]; sy = cmd[2];
      c.moveTo(sx, sy);
    } else if (op === 'L') {
      sx = cmd[1]; sy = cmd[2];
      c.lineTo(sx, sy);
    } else if (op === 'Q') {
      const cx = cmd[1], cy = cmd[2], ex = cmd[3], ey = cmd[4];
      for (let i = 1; i <= STEPS; i++) {
        const t = i / STEPS, u = 1 - t;
        c.lineTo(u * u * sx + 2 * u * t * cx + t * t * ex, u * u * sy + 2 * u * t * cy + t * t * ey);
      }
      sx = ex; sy = ey;
    } else if (op === 'C') {
      const c1x = cmd[1], c1y = cmd[2], c2x = cmd[3], c2y = cmd[4], ex = cmd[5], ey = cmd[6];
      for (let i = 1; i <= STEPS; i++) {
        const t = i / STEPS, u = 1 - t;
        const u2 = u * u, t2 = t * t;
        const x = u2 * u * sx + 3 * u2 * t * c1x + 3 * u * t2 * c2x + t2 * t * ex;
        const y = u2 * u * sy + 3 * u2 * t * c1y + 3 * u * t2 * c2y + t2 * t * ey;
        c.lineTo(x, y);
      }
      sx = ex; sy = ey;
    } else if (op === 'Z') {
      c.closePath();
    }
  }
}

function fillStrokeSmooth(c, cmds, fill, stroke, lineW = 1.35) {
  traceSmoothPath(c, cmds);
  if (fill) { c.fillStyle = fill; c.fill(); }
  if (stroke) {
    c.strokeStyle = stroke;
    c.lineWidth = lineW;
    c.lineJoin = 'round';
    c.lineCap = 'round';
    c.stroke();
  }
}

function strokeSmooth(c, cmds, stroke, lineW = 1.35) {
  traceSmoothPath(c, cmds);
  c.strokeStyle = stroke;
  c.lineWidth = lineW;
  c.lineJoin = 'round';
  c.lineCap = 'round';
  c.stroke();
}

function vGrad(c, y0, y1, stops) {
  const g = c.createLinearGradient(0, y0, 0, y1);
  for (let i = 0; i < stops.length; i++) g.addColorStop(stops[i][0], stops[i][1]);
  return g;
}

/* ---------- 10 档微表情预设（100% 对齐 companion/pet_bridge.py） ---------- */
const EMO_PRESETS = {
  calm:       { eye: 'open',   half: false, star: false, mouth: 'closed',     blush: 0.22, ear: 0,   ahoge: 0,   tilt: 0,   browMode: 'calm' },
  happy:      { eye: 'happy',  half: false, star: true,  mouth: 'happy-open', blush: 0.72, ear: 9,   ahoge: 8,   tilt: 2,   browMode: 'happy' },
  touched:    { eye: 'open',   half: true,  star: true,  mouth: 'smile',      blush: 0.65, ear: 5,   ahoge: 4,   tilt: 3,   browMode: 'touched' },
  shy:        { eye: 'open',   half: true,  star: false, mouth: 'smile',      blush: 1.00, ear: -11, ahoge: -7,  tilt: 4.5, browMode: 'shy' },
  angry:      { eye: 'open',   half: false, star: false, mouth: 'angry',      blush: 0.34, ear: -8,  ahoge: -4,  tilt: -4,  browMode: 'angry' },
  speechless: { eye: 'open',   half: true,  star: false, mouth: 'speechless', blush: 0.14, ear: -5,  ahoge: -3,  tilt: -2,  browMode: 'flat' },
  sad:        { eye: 'open',   half: true,  star: false, mouth: 'angry',      blush: 0.28, ear: -13, ahoge: -9,  tilt: -3,  browMode: 'sad' },
  curious:    { eye: 'open',   half: false, star: false, mouth: 'talk-mid',   blush: 0.24, ear: 7,   ahoge: 11,  tilt: 7.5, browMode: 'curious' },
  surprised:  { eye: 'open',   half: false, star: true,  mouth: 'surprised',  blush: 0.32, ear: 13,  ahoge: 15,  tilt: -1,  browMode: 'surprised' },
  sleepy:     { eye: 'closed', half: false, star: false, mouth: 'closed',     blush: 0.38, ear: -10, ahoge: -6,  tilt: 5,   browMode: 'sleepy' },
};

/* ---------- 二阶弹簧物理 ---------- */
function makeSpring(k, d, lo, hi) { return { x: 0, v: 0, k, d, lo, hi }; }
function stepSpring(sp, target, dt, kick = 0) {
  const h = Math.min(Math.max(dt, 0.001), 0.04);
  const acc = (target - sp.x) * sp.k - sp.v * sp.d + kick;
  sp.v += acc * h;
  sp.x += sp.v * h;
  if (sp.x < sp.lo) { sp.x = sp.lo; if (sp.v < 0) sp.v *= -0.25; }
  else if (sp.x > sp.hi) { sp.x = sp.hi; if (sp.v > 0) sp.v *= -0.25; }
  return sp.x;
}

const springs = {
  ear:      makeSpring(74, 6.2, -26, 26),
  ahoge:    makeSpring(62, 4.6, -28, 28),
  tail:     makeSpring(44, 4.8, -28, 28),
  bodyTilt: makeSpring(68, 5.8, -26, 26),
  headTilt: makeSpring(60, 6.5, -20, 20),
  dropY:    makeSpring(140, 12, -160, 40),
};

const state = {
  emotion: 'calm',
  displayEmo: 'calm',
  emoSetAt: 0,
  talking: false,
  sleeping: false,
  patrol: false,
  patUntil: 0,
  blinking: false,
  posX: 0,
  facing: 1,
  walkPhase: 0,
  dragging: false,
  dragMoved: false,
  dragDownAt: 0,
  dragStartClient: { x: 0, y: 0 },
  lastCursorX: null,
  lastCursorAt: 0,
};

const cursor = { tx: 0, ty: 0, x: 0, y: 0 };
const peekGlance = { t: -1, dur: 1.4, dir: 1 };
const hasGlobalCursor = !!(window.__host && window.__host.onCursor);

function kickEars(amp = 1.0) {
  springs.ear.v += amp * 135;
  springs.ahoge.v += amp * 175;
  springs.tail.v += amp * 95;
}

/* ---------- 流式字符级真口型队列（与 app.js 同源接口） ---------- */
const LIP_MAX_QUEUE = 320;
const _LIP_OPEN_SET    = '啊哈呀哇嘛啦吧嚓嘎哒哪他她它大家aeAE';
const _LIP_ROUND_SET   = '唔嗯哼哦喔呜么无不都多走口头手有又ouOU';
const _LIP_SPREAD_SET  = '一以你里起机几西奇喜iI';
const _LIP_SHORT_PAUSE = '，、；：,;—-~· ';
const _LIP_LONG_PAUSE  = '。！？?!\n';
const _LIP_SKIP_SET    = '\r\t"\'“”‘’「」『』()（）[]【】《》<>';

const lipState = {
  queue: [],
  elapsed: 0,
  fired: false,
  mouth: 'closed',
  streamSeen: false,
  lastKind: '',
};

function resetLipQueue() {
  lipState.queue.length = 0;
  lipState.elapsed = 0;
  lipState.fired = false;
  lipState.mouth = 'closed';
  lipState.lastKind = '';
}

function pushLipChunk(text) {
  const s = String(text || '');
  if (!s) return;
  if (state.talking) lipState.streamSeen = true;
  for (let i = 0; i < s.length; i++) {
    if (lipState.queue.length >= LIP_MAX_QUEUE) break;
    const ch = s[i];
    const code = ch.charCodeAt(0);
    if (code >= 0xD800 && code <= 0xDFFF) continue;
    if (_LIP_SKIP_SET.includes(ch)) continue;
    if (ch === '…' || (ch === '.' && (s[i + 1] === '.' || lipState.lastKind === 'dot_ellipsis'))) {
      const isAsciiDot = (ch === '.');
      if (isAsciiDot) { while (i + 1 < s.length && s[i + 1] === '.') i++; }
      else { while (i + 1 < s.length && s[i + 1] === '…') i++; }
      if (lipState.lastKind === 'ellipsis' || lipState.lastKind === 'dot_ellipsis') continue;
      lipState.queue.push({ dur: 0.24, mouth: 'closed', tilt: 0, ear: 0 });
      lipState.lastKind = isAsciiDot ? 'dot_ellipsis' : 'ellipsis';
      continue;
    }
    if (_LIP_LONG_PAUSE.includes(ch) || ch === '.') {
      const tilt = (ch === '？' || ch === '?') ? 5.0 : 0;
      const ear = (ch === '！' || ch === '!') ? 0.80 : 0;
      if (lipState.lastKind === 'long_pause') continue;
      lipState.queue.push({ dur: 0.24, mouth: 'closed', tilt, ear });
      lipState.lastKind = 'long_pause';
      continue;
    }
    if (_LIP_SHORT_PAUSE.includes(ch)) {
      if (lipState.lastKind === 'short_pause' || lipState.lastKind === 'long_pause') continue;
      lipState.queue.push({ dur: 0.14, mouth: 'closed', tilt: 0, ear: 0 });
      lipState.lastKind = 'short_pause';
      continue;
    }
    let mouth = 'talk-mid';
    let dur = 0.092;
    if (_LIP_OPEN_SET.includes(ch)) {
      mouth = 'talk-open'; dur = 0.105;
    } else if (_LIP_ROUND_SET.includes(ch) || _LIP_SPREAD_SET.includes(ch)) {
      mouth = 'talk-mid'; dur = 0.095;
    } else if (
      (code >= 0x4E00 && code <= 0x9FFF) ||
      (code >= 0x3400 && code <= 0x4DBF) ||
      (code >= 0x3040 && code <= 0x30FF) ||
      (code >= 0xAC00 && code <= 0xD7AF) ||
      (code >= 0x41 && code <= 0x5A) ||
      (code >= 0x61 && code <= 0x7A) ||
      (code >= 0x30 && code <= 0x39)
    ) {
      mouth = (code % 3 === 0) ? 'talk-open' : 'talk-mid';
      dur = 0.092;
    } else {
      continue;
    }
    lipState.lastKind = 'syllable';
    lipState.queue.push({ dur, mouth, tilt: 0, ear: 0 });
  }
}

function stepLipSync(now, dt) {
  if (lipState.queue.length === 0) {
    if (state.talking && !lipState.streamSeen) {
      const ph = Math.sin(now * 12.0);
      lipState.mouth = ph > 0.25 ? 'talk-open' : (ph > -0.45 ? 'talk-mid' : 'closed');
      return true;
    }
    return false;
  }
  const n = lipState.queue.length;
  const speed = n > 60 ? 1.85 : (n > 20 ? 1.35 : 1.0);
  lipState.elapsed += dt * speed;
  while (lipState.queue.length > 0) {
    const cur = lipState.queue[0];
    if (!lipState.fired) {
      lipState.fired = true;
      lipState.mouth = cur.mouth;
      if (cur.tilt) springs.headTilt.v += cur.tilt * 12;
      if (cur.ear) kickEars(cur.ear);
    }
    if (lipState.elapsed >= cur.dur) {
      lipState.elapsed -= cur.dur;
      lipState.queue.shift();
      lipState.fired = false;
    } else {
      break;
    }
  }
  return lipState.queue.length > 0;
}

/* ---------- 22 层 2.5 头身圆脸江风 Canvas 渲染器 ---------- */
function drawFoxTail(c, tailDeg) {
  c.save();
  c.translate(226, 222);
  c.rotate(tailDeg * DEG);
  c.translate(-226, -222);
  const tailGrad = vGrad(c, 168, 232, [[0, '#FFFFFF'], [0.74, '#EEF3F9'], [1, '#DCE4F0']]);
  const tailShape = [
    ['M', 224, 222],
    ['C', 244, 222, 268, 212, 275, 192],
    ['C', 278, 182, 273, 172, 266, 167],
    ['C', 278, 172, 285, 184, 284, 198],
    ['C', 281, 217, 258, 233, 226, 232],
    ['Z'],
  ];
  fillStrokeSmooth(c, tailShape, tailGrad, '#8596B0', 1.35);

  c.save();
  traceSmoothPath(c, tailShape);
  c.clip();
  const indigoGrad = vGrad(c, 166, 198, [[0, '#222B5B'], [1, '#141A3E']]);
  fillStrokeSmooth(c, [
    ['M', 265, 166], ['L', 287, 174], ['L', 285, 198], ['L', 272, 191],
    ['L', 269, 199], ['L', 261, 193], ['L', 256, 185], ['Z'],
  ], indigoGrad, '#1A214A', 1.0);
  c.restore();
  c.restore();
}

function drawBackHair(c) {
  const hairGrad = vGrad(c, 80, 240, [[0, '#B6C0D0'], [0.6, '#9AA7BE'], [1, '#8493AD']]);
  fillStrokeSmooth(c, [
    ['M', 165, 116],
    ['C', 156, 150, 155, 198, 162, 228],
    ['C', 167, 236, 174, 234, 178, 225],
    ['C', 183, 237, 192, 239, 199, 230],
    ['C', 204, 239, 216, 239, 221, 230],
    ['C', 228, 239, 237, 237, 242, 225],
    ['C', 246, 234, 253, 236, 258, 228],
    ['C', 265, 198, 264, 150, 255, 116],
    ['C', 246, 88, 231, 79, 210, 79],
    ['C', 189, 79, 174, 88, 165, 116],
    ['Z'],
  ], hairGrad, '#6E7F9B', 1.4);

  c.save();
  c.globalAlpha = 0.5;
  strokeSmooth(c, [['M', 171, 216], ['C', 173, 196, 175, 180, 177, 170]], '#6E7E98', 1.1);
  strokeSmooth(c, [['M', 249, 216], ['C', 247, 196, 245, 180, 243, 170]], '#6E7E98', 1.1);
  c.restore();
}

function drawLeg(c, isRight, legDeg) {
  const hipX = isRight ? 219.5 : 200.5;
  const hipY = 236;
  const dir = isRight ? 1 : -1;
  const skinGrad = vGrad(c, 234, 250, [[0, '#FFF9F6'], [1, '#F7DFD9']]);
  const navyGrad = vGrad(c, 245, 272, [[0, '#222B5B'], [1, '#141A3E']]);

  c.save();
  c.translate(hipX, hipY);
  c.rotate(legDeg * DEG);
  c.translate(-hipX, -hipY);

  const x1 = hipX - 4.3, x2 = hipX + 4.3;
  fillStrokeSmooth(c, [
    ['M', x1, 234], ['L', x2, 234], ['L', x2 - 0.4 * dir, 248], ['L', x1 - 0.3 * dir, 248], ['Z'],
  ], skinGrad, '#C8A09E', 1.25);

  fillStrokeSmooth(c, [
    ['M', x1 + 0.2, 245], ['L', x2 - 0.2, 245],
    ['L', x2 - 0.7, 268],
    ['C', x2 - 1.1, 271.5, x1 + 1.1, 271.5, x1 + 0.7, 268],
    ['Z'],
  ], navyGrad, '#1A214A', 1.25);

  strokeSmooth(c, [['M', x1 + 0.4, 245.8], ['L', x2 - 0.4, 245.8]], '#D9E2EE', 1.5);
  strokeSmooth(c, [['M', x1 + 0.8, 264.8], ['L', x2 - 0.8, 264.8]], '#D9E2EE', 1.3);

  fillStrokeSmooth(c, [
    ['M', x1 + 0.2, 268],
    ['C', x1 + 0.2, 265.2, x2 - 0.2, 265.2, x2 - 0.2, 268],
    ['L', x2 + 0.3, 273],
    ['C', x2 - 2.0, 275.2, x1 + 2.0, 275.2, x1 - 0.3, 273],
    ['Z'],
  ], '#13183A', '#1A214A', 1.25);
  strokeSmooth(c, [['M', x1 + 1.0, 273.4], ['Q', hipX, 275.5, x2 - 1.0, 273.4]], '#E14B5A', 1.7);
  c.restore();
}

function drawSkirt(c) {
  const skirtGrad = vGrad(c, 212, 242, [[0, '#222B5B'], [1, '#141A3E']]);
  fillStrokeSmooth(c, [
    ['M', 191, 212], ['L', 229, 212],
    ['L', 238, 239],
    ['C', 222, 243.5, 198, 243.5, 182, 239],
    ['Z'],
  ], skirtGrad, '#1A214A', 1.35);

  c.save();
  c.globalAlpha = 0.72;
  strokeSmooth(c, [['M', 196, 214], ['L', 191, 239]], '#384480', 1.15);
  strokeSmooth(c, [['M', 204, 214], ['L', 202.5, 240.5]], '#384480', 1.15);
  strokeSmooth(c, [['M', 216, 214], ['L', 217.5, 240.5]], '#384480', 1.15);
  strokeSmooth(c, [['M', 224, 214], ['L', 229, 239]], '#384480', 1.15);
  c.restore();
}

function drawTorsoAndCollar(c) {
  const skinGrad = vGrad(c, 198, 220, [[0, '#FFF9F6'], [1, '#F7DFD9']]);
  const whiteGrad = vGrad(c, 170, 238, [[0, '#FFFFFF'], [0.74, '#EEF3F9'], [1, '#DDE5F0']]);
  const navyGrad = vGrad(c, 170, 190, [[0, '#222B5B'], [1, '#141A3E']]);
  const cyanGrad = vGrad(c, 172, 208, [[0, '#5CE1FF'], [0.55, '#18C8FF'], [1, '#0EA5E9']]);

  fillStrokeSmooth(c, [['M', 192, 199], ['L', 228, 199], ['L', 227, 218], ['L', 193, 218], ['Z']], skinGrad, '#C8A09E', 1.15);
  fillStrokeSmooth(c, [
    ['M', 192, 171], ['L', 228, 171],
    ['C', 229, 182, 227.5, 191, 227, 200],
    ['L', 193, 200],
    ['C', 192.5, 191, 191, 182, 192, 171],
    ['Z'],
  ], whiteGrad, '#8596B0', 1.35);
  fillStrokeSmooth(c, [['M', 192, 200], ['L', 195.5, 200], ['L', 194, 217], ['L', 189.5, 215], ['Z']], whiteGrad, '#8596B0', 1.2);
  fillStrokeSmooth(c, [['M', 228, 200], ['L', 224.5, 200], ['L', 226, 217], ['L', 230.5, 215], ['Z']], whiteGrad, '#8596B0', 1.2);
  fillStrokeSmooth(c, [['M', 191.5, 197], ['L', 228.5, 197], ['L', 228.5, 201.4], ['L', 191.5, 201.4], ['Z']], navyGrad, '#1A214A', 1.05);
  fillStrokeSmooth(c, [['M', 208, 196.6], ['L', 212, 196.6], ['L', 212, 201.8], ['L', 208, 201.8], ['Z']], '#E2E8F0', '#64748B', 0.9);
  fillStrokeSmooth(c, [
    ['M', 200.5, 201.4], ['L', 219.5, 201.4],
    ['L', 221, 235],
    ['C', 214, 236.8, 206, 236.8, 199, 235],
    ['Z'],
  ], whiteGrad, '#8596B0', 1.35);
  c.save();
  c.globalAlpha = 0.55;
  strokeSmooth(c, [['M', 203, 203.5], ['L', 203, 232]], '#94A3B8', 0.95);
  strokeSmooth(c, [['M', 217, 203.5], ['L', 217, 232]], '#94A3B8', 0.95);
  c.restore();

  fillStrokeSmooth(c, [
    ['M', 193, 170], ['L', 210, 187.5], ['L', 227, 170],
    ['L', 220, 167], ['L', 210, 178], ['L', 200, 167], ['Z'],
  ], navyGrad, '#1A214A', 1.3);
  fillStrokeSmooth(c, [
    ['M', 197.5, 171.5], ['Q', 210, 183.5, 222.5, 171.5],
    ['L', 220.5, 177.2], ['Q', 210, 187.5, 199.5, 177.2], ['Z'],
  ], cyanGrad, '#0E6B94', 1.05);
  fillStrokeSmooth(c, [
    ['M', 207, 183], ['C', 200.5, 188.5, 198.5, 196.5, 202.8, 204.5],
    ['C', 206.5, 202.5, 209, 195.5, 209.8, 187.5], ['Z'],
  ], cyanGrad, '#0E6B94', 1.05);
  fillStrokeSmooth(c, [
    ['M', 213, 183], ['C', 219.5, 188.5, 221.5, 196.5, 217.2, 204.5],
    ['C', 213.5, 202.5, 211, 195.5, 210.2, 187.5], ['Z'],
  ], cyanGrad, '#0E6B94', 1.05);
  fillStrokeSmooth(c, [
    ['M', 210, 178], ['L', 214.6, 183], ['L', 210, 188], ['L', 205.4, 183], ['Z'],
  ], navyGrad, '#1A214A', 1.15);
}

function drawSleeve(c, isRight, sleeveDeg) {
  const pivX = isRight ? 228 : 192;
  const pivY = 178;
  const s = isRight ? 1 : -1;
  const px = (dx) => 210 + dx * s;
  const skinGrad = vGrad(c, 172, 215, [[0, '#FFF9F6'], [1, '#F7DFD9']]);
  const whiteGrad = vGrad(c, 178, 234, [[0, '#FFFFFF'], [0.74, '#EEF3F9'], [1, '#DDE5F0']]);
  const navyGrad = vGrad(c, 180, 215, [[0, '#222B5B'], [1, '#141A3E']]);

  c.save();
  c.translate(pivX, pivY);
  c.rotate(sleeveDeg * DEG);
  c.translate(-pivX, -pivY);

  fillStrokeSmooth(c, [
    ['M', px(17.5), 173], ['C', px(22.5), 174, px(25), 178, px(25), 182],
    ['L', px(18.5), 184], ['Z'],
  ], skinGrad, '#C8A09E', 1.2);

  fillStrokeSmooth(c, [
    ['M', px(35.5), 205],
    ['C', px(40), 215, px(39), 225, px(34.5), 233],
    ['L', px(31.5), 230],
    ['C', px(35), 223, px(35.5), 215, px(32), 206], ['Z'],
  ], '#F3F6FA', '#8596B0', 1.15);

  fillStrokeSmooth(c, [
    ['M', px(25.5), 180], ['L', px(18.5), 182],
    ['L', px(23.5), 213.5], ['L', px(39.5), 210],
    ['C', px(35.5), 195, px(30.5), 186, px(25.5), 180], ['Z'],
  ], whiteGrad, '#8596B0', 1.35);

  fillStrokeSmooth(c, [
    ['M', px(37), 209], ['L', px(27), 198], ['L', px(24.5), 212.5], ['Z'],
  ], navyGrad, '#1A214A', 1.15);

  c.save();
  c.setLineDash([2.8, 2.3]);
  strokeSmooth(c, [['M', px(35.5), 207], ['L', px(25.5), 185]], '#7E8FA8', 1.05);
  c.restore();

  fillStrokeSmooth(c, [
    ['M', px(27), 181.5], ['L', px(18.5), 179.5], ['L', px(20), 188], ['Z'],
  ], navyGrad, '#1A214A', 1.1);
  fillStrokeSmooth(c, [
    ['M', px(28.5), 184], ['L', px(24.2), 186.2], ['L', px(28.5), 188.5], ['Z'],
    ['M', px(20), 184], ['L', px(24.2), 186.2], ['L', px(20), 188.5], ['Z'],
  ], '#22D3FF', '#0E6B94', 1.0);
  c.beginPath();
  c.arc(px(24.2), 186.2, 1.6, 0, Math.PI * 2);
  c.fillStyle = '#7CE9FF';
  c.fill();
  c.strokeStyle = '#0E6B94';
  c.lineWidth = 0.9;
  c.stroke();

  c.beginPath();
  c.arc(px(29.5), 210.5, 4.1, 0, Math.PI * 2);
  c.fillStyle = skinGrad;
  c.fill();
  c.strokeStyle = '#C8A09E';
  c.lineWidth = 1.25;
  c.stroke();
  c.restore();
}

function drawSleepPillow(c) {
  fillStrokeSmooth(c, [
    ['M', 187, 179],
    ['C', 201, 184, 219, 183, 233, 178],
    ['C', 236, 195, 237, 214, 234, 229],
    ['C', 219, 225, 201, 226, 186, 230],
    ['C', 183, 214, 184, 195, 187, 179], ['Z'],
  ], '#F996A8', '#E46B84', 1.35);

  c.save();
  c.globalAlpha = 0.58;
  strokeSmooth(c, [['M', 195, 194], ['Q', 205, 199, 214, 192]], '#DF5772', 1.9);
  strokeSmooth(c, [['M', 204, 209], ['Q', 216, 214, 226, 207]], '#DF5772', 1.9);
  c.restore();

  const skinGrad = vGrad(c, 200, 212, [[0, '#FFF9F6'], [1, '#F7DFD9']]);
  [190, 230].forEach((hx, i) => {
    c.beginPath();
    c.arc(hx, 206 - i, 4.4, 0, Math.PI * 2);
    c.fillStyle = skinGrad;
    c.fill();
    c.strokeStyle = '#C8A09E';
    c.lineWidth = 1.25;
    c.stroke();
  });
}

function drawFoxEar(c, isRight, earDeg) {
  const pivX = isRight ? 238 : 182;
  const pivY = 95;
  const s = isRight ? 1 : -1;
  const px = (dx) => 210 + dx * s;
  const hairGrad = vGrad(c, 54, 102, [[0, '#FAFCFF'], [0.68, '#EAF0F8'], [1, '#D7E0EE']]);

  c.save();
  c.translate(pivX, pivY);
  c.rotate(earDeg * s * DEG);
  c.translate(-pivX, -pivY);

  const outerEar = [
    ['M', px(41), 102],
    ['C', px(44), 84, px(39), 66, px(32), 56],
    ['C', px(23), 63, px(16), 78, px(11), 92],
    ['Z'],
  ];
  fillStrokeSmooth(c, outerEar, hairGrad, '#7E8FA8', 1.38);

  c.save();
  traceSmoothPath(c, outerEar);
  c.clip();
  fillStrokeSmooth(c, [
    ['M', px(42), 68], ['L', px(32), 54], ['L', px(21), 68], ['Q', px(32), 65, px(42), 68], ['Z'],
  ], '#1E2654', null, 0);
  c.restore();

  fillStrokeSmooth(c, [
    ['M', px(36.5), 96],
    ['C', px(37.5), 84, px(35.5), 74, px(32), 69],
    ['C', px(26.5), 74.5, px(21.5), 83, px(18.5), 92.5], ['Z'],
  ], '#DCE3EE', '#9AA7BE', 0.9);
  c.save();
  c.globalAlpha = 0.88;
  fillStrokeSmooth(c, [
    ['M', px(34), 95],
    ['C', px(33.5), 88, px(30.5), 84, px(27.5), 87],
    ['C', px(25.5), 83.5, px(22.5), 86, px(21), 92.5], ['Z'],
  ], '#425072', null, 0);
  c.restore();
  c.restore();
}

function drawRoundChibiHead(c, now, earOut, ahogeOut, pxOff, pyOff, preset, lipActive, relaxedEyes) {
  const skinGrad = vGrad(c, 84, 168, [[0, '#FFF9F6'], [0.74, '#FCEEE9'], [1, '#F7DFD9']]);
  const frontHairGrad = vGrad(c, 77, 138, [[0, '#FAFCFF'], [0.68, '#EAF0F8'], [1, '#D7E0EE']]);

  drawFoxEar(c, false, earOut);
  drawFoxEar(c, true, earOut);

  // 圆润糯米团子小脸
  fillStrokeSmooth(c, [
    ['M', 167, 125],
    ['C', 167, 94, 185, 84, 210, 84],
    ['C', 235, 84, 253, 94, 253, 125],
    ['C', 253, 154, 236, 168, 210, 168],
    ['C', 184, 168, 167, 154, 167, 125],
    ['Z'],
  ], skinGrad, '#C8A09E', 1.4);

  // 柔焦腮红
  c.save();
  c.globalAlpha = preset.blush;
  [176, 244].forEach((bx) => {
    const rg = c.createRadialGradient(bx, 149, 1, bx, 149, 10.5);
    rg.addColorStop(0, 'rgba(251, 113, 133, 0.55)');
    rg.addColorStop(1, 'rgba(251, 113, 133, 0)');
    c.fillStyle = rg;
    c.beginPath();
    c.ellipse(bx, 149, 10.5, 5.8, 0, 0, Math.PI * 2);
    c.fill();
  });
  c.globalAlpha = preset.blush * 0.48;
  strokeSmooth(c, [['M', 171, 151.5], ['L', 173.5, 146.5], ['M', 175, 151.5], ['L', 177.5, 146.5], ['M', 179, 151.5], ['L', 181.5, 146.5]], '#F472B6', 1.1);
  strokeSmooth(c, [['M', 238.5, 151.5], ['L', 241, 146.5], ['M', 242.5, 151.5], ['L', 245, 146.5], ['M', 246.5, 151.5], ['L', 249, 146.5]], '#F472B6', 1.1);
  c.restore();

  // 苍蓝宝石眼睛（12s 后自动松弛睁眼恢复眨眼）
  const eyeXs = [190, 230];
  const ey = 136;
  const closedNow = state.sleeping || (!relaxedEyes && preset.eye === 'closed') || state.blinking;
  const happyNow = !state.sleeping && !relaxedEyes && preset.eye === 'happy';
  const halfNow = !state.sleeping && !relaxedEyes && preset.half;

  if (closedNow) {
    eyeXs.forEach((ex) => {
      strokeSmooth(c, [['M', ex - 10, ey + 1], ['Q', ex, ey + 6, ex + 10, ey + 1]], '#243052', 2.4);
    });
  } else if (happyNow) {
    eyeXs.forEach((ex) => {
      strokeSmooth(c, [['M', ex - 10, ey + 2], ['Q', ex, ey - 9, ex + 10, ey + 2]], '#243052', 2.7);
    });
  } else {
    const irisGrad = vGrad(c, ey - 11.5, ey + 11.5, [
      [0, '#132C63'], [0.32, '#0284C7'], [0.66, '#22D3EE'], [0.92, '#A5F3FC'], [1, '#ECFEFF'],
    ]);
    eyeXs.forEach((ex, i) => {
      const s = i === 0 ? -1 : 1;
      c.save();
      c.beginPath();
      c.ellipse(ex, ey, 11.6, 13.4, 0, 0, Math.PI * 2);
      c.fillStyle = '#FFFFFF';
      c.fill();
      c.clip();

      c.fillStyle = 'rgba(203, 217, 238, 0.55)';
      c.beginPath();
      c.ellipse(ex, ey - 9.2, 12.6, 6.5, 0, 0, Math.PI * 2);
      c.fill();

      const ix = ex + pxOff - s * 0.5;
      const iy = ey + pyOff + 0.4;
      c.beginPath();
      c.ellipse(ix, iy, 9.2, 11.0, 0, 0, Math.PI * 2);
      c.fillStyle = irisGrad;
      c.fill();
      c.strokeStyle = 'rgba(30, 64, 122, 0.45)';
      c.lineWidth = 0.7;
      c.stroke();

      c.beginPath();
      c.ellipse(ix, iy, 4.0, 5.0, 0, 0, Math.PI * 2);
      c.fillStyle = '#102554';
      c.fill();

      strokeSmooth(c, [['M', ix - 5.4, iy + 5.8], ['Q', ix, iy + 10.0, ix + 5.4, iy + 5.8]], '#CFFAFE', 1.9);

      c.fillStyle = '#FFFFFF';
      c.beginPath();
      c.arc(ix - 3.5, iy - 4.7, 3.0, 0, Math.PI * 2);
      c.fill();
      c.fillStyle = '#ECFEFF';
      c.beginPath();
      c.arc(ix + 3.6, iy + 4.1, 1.4, 0, Math.PI * 2);
      c.fill();

      if (preset.star) {
        fillStrokeSmooth(c, [
          ['M', ix, iy - 4.4], ['L', ix + 1.2, iy - 1.2], ['L', ix + 4.4, iy],
          ['L', ix + 1.2, iy + 1.2], ['L', ix, iy + 4.4], ['L', ix - 1.2, iy + 1.2],
          ['L', ix - 4.4, iy], ['L', ix - 1.2, iy - 1.2], ['Z'],
        ], 'rgba(255,255,255,0.92)', null, 0);
      }

      if (halfNow) {
        fillStrokeSmooth(c, [
          ['M', ex - 15, ey - 15], ['L', ex + 15, ey - 15],
          ['L', ex + 15, ey - 2], ['Q', ex, ey + 1.5, ex - 15, ey - 2], ['Z'],
        ], skinGrad, null, 0);
        strokeSmooth(c, [['M', ex - 12.5, ey - 1.8], ['Q', ex, ey + 1.5, ex + 12.5, ey - 1.8]], '#243052', 2.4);
      }
      c.restore();

      c.save();
      c.globalAlpha = 0.65;
      strokeSmooth(c, [['M', ex - 9, ey - 13.8], ['Q', ex, ey - 16.8, ex + 9, ey - 13.8]], '#C29A9A', 0.95);
      c.restore();

      fillStrokeSmooth(c, [
        ['M', ex - 12.6 * (s < 0 ? 1 : 0.85), ey - 4.4],
        ['C', ex - 7.2, ey - 14.6, ex + 7.2, ey - 14.6, ex + 12.6 * (s > 0 ? 1 : 0.85), ey - 4.4],
        ['C', ex + 7.2, ey - 10.6, ex - 7.2, ey - 10.6, ex - 12.6 * (s < 0 ? 1 : 0.85), ey - 4.4],
        ['Z'],
      ], '#243052', null, 0);
      strokeSmooth(c, [['M', ex + 11.4 * s, ey - 5.4], ['L', ex + 15.0 * s, ey - 8.4]], '#243052', 1.8);

      c.save();
      c.globalAlpha = 0.5;
      strokeSmooth(c, [['M', ex - 7, ey + 12.0], ['Q', ex, ey + 14.4, ex + 7, ey + 12.0]], '#94A3B8', 0.85);
      c.restore();
    });
  }

  // 眉毛
  const bm = state.sleeping ? 'sleepy' : preset.browMode;
  let bL, bR;
  if (bm === 'happy') {
    bL = [['M', 180, 116.5], ['Q', 190, 113, 199, 116.5]];
    bR = [['M', 221, 116.5], ['Q', 230, 113, 240, 116.5]];
  } else if (bm === 'touched' || bm === 'shy') {
    bL = [['M', 180, 120.5], ['Q', 190, 118.5, 199, 115.5]];
    bR = [['M', 221, 115.5], ['Q', 230, 118.5, 240, 120.5]];
  } else if (bm === 'angry') {
    bL = [['M', 180, 116.5], ['Q', 190, 120, 200, 123]];
    bR = [['M', 220, 123], ['Q', 230, 120, 240, 116.5]];
  } else if (bm === 'flat') {
    bL = [['M', 180, 120.5], ['L', 199, 120.5]];
    bR = [['M', 221, 120.5], ['L', 240, 120.5]];
  } else if (bm === 'sad') {
    bL = [['M', 180, 122], ['Q', 190, 119, 199, 116]];
    bR = [['M', 221, 116], ['Q', 230, 119, 240, 122]];
  } else if (bm === 'curious') {
    bL = [['M', 180, 115.5], ['Q', 190, 112, 199, 116.5]];
    bR = [['M', 221, 120.5], ['Q', 230, 118.5, 240, 121.5]];
  } else if (bm === 'surprised') {
    bL = [['M', 180, 113.5], ['Q', 190, 110, 199, 114.5]];
    bR = [['M', 221, 114.5], ['Q', 230, 110, 240, 113.5]];
  } else {
    bL = [['M', 180, 119], ['Q', 190, 116.5, 199, 119]];
    bR = [['M', 221, 119], ['Q', 230, 116.5, 240, 119]];
  }
  strokeSmooth(c, bL, '#64748B', 1.6);
  strokeSmooth(c, bR, '#64748B', 1.6);

  // 小鼻点
  c.beginPath();
  c.arc(210, 147.5, 1.15, 0, Math.PI * 2);
  c.fillStyle = '#D5A49E';
  c.fill();

  // 嘴型（支持情绪与流式口型同步）
  const m = lipActive ? lipState.mouth : (state.sleeping ? 'closed' : preset.mouth);
  if (m === 'closed') {
    strokeSmooth(c, [['M', 205.5, 156.5], ['Q', 210, 158.3, 214.5, 156.5]], '#634B56', 1.6);
  } else if (m === 'smile') {
    strokeSmooth(c, [['M', 204.5, 155.5], ['Q', 210, 160.5, 215.5, 155.5]], '#634B56', 1.6);
  } else if (m === 'happy-open') {
    fillStrokeSmooth(c, [
      ['M', 203.5, 154.5], ['Q', 210, 162, 216.5, 154.5],
      ['C', 215.5, 162, 204.5, 162, 203.5, 154.5], ['Z'],
    ], '#FB7185', '#634B56', 1.45);
  } else if (m === 'talk-mid') {
    c.beginPath();
    c.ellipse(210, 157, 3.1, 2.2, 0, 0, Math.PI * 2);
    c.fillStyle = '#FB7185';
    c.fill();
    c.strokeStyle = '#634B56';
    c.lineWidth = 1.45;
    c.stroke();
  } else if (m === 'talk-open') {
    c.beginPath();
    c.ellipse(210, 157.3, 3.4, 3.8, 0, 0, Math.PI * 2);
    c.fillStyle = '#FB7185';
    c.fill();
    c.strokeStyle = '#634B56';
    c.lineWidth = 1.45;
    c.stroke();
  } else if (m === 'angry') {
    strokeSmooth(c, [['M', 205, 158.5], ['Q', 210, 154.5, 215, 158.5]], '#634B56', 1.6);
  } else if (m === 'speechless') {
    strokeSmooth(c, [['M', 205, 157], ['L', 215, 157]], '#634B56', 1.6);
  } else if (m === 'surprised') {
    c.beginPath();
    c.arc(210, 157.3, 2.6, 0, Math.PI * 2);
    c.fillStyle = '#FB7185';
    c.fill();
    c.strokeStyle = '#634B56';
    c.lineWidth = 1.45;
    c.stroke();
  }

  // 两侧鬓发
  fillStrokeSmooth(c, [
    ['M', 167, 112],
    ['C', 161, 136, 160, 165, 165, 194],
    ['L', 170, 186], ['L', 173.5, 196],
    ['C', 174.5, 171, 172.5, 140, 176, 118], ['Z'],
  ], frontHairGrad, '#7E8FA8', 1.35);
  fillStrokeSmooth(c, [
    ['M', 253, 112],
    ['C', 259, 136, 260, 165, 255, 194],
    ['L', 250, 186], ['L', 246.5, 196],
    ['C', 245.5, 171, 247.5, 140, 244, 118], ['Z'],
  ], frontHairGrad, '#7E8FA8', 1.35);

  // 柔顺发顶与刘海
  fillStrokeSmooth(c, [
    ['M', 161, 124],
    ['C', 161, 93, 182, 78, 210, 78],
    ['C', 238, 78, 259, 93, 259, 124],
    ['C', 254, 123, 250, 118, 247.5, 113],
    ['C', 245.5, 120, 241, 124, 235.5, 125],
    ['C', 233, 118, 231, 113, 228, 108],
    ['C', 224, 118, 219, 124, 214, 125],
    ['C', 212, 121, 211, 117, 210, 113],
    ['C', 209, 117, 208, 121, 206, 125],
    ['C', 201, 124, 196, 118, 192, 108],
    ['C', 189, 113, 187, 118, 184.5, 125],
    ['C', 179, 124, 174.5, 120, 172.5, 113],
    ['C', 170, 118, 166, 123, 161, 124],
    ['Z'],
  ], frontHairGrad, '#7E8FA8', 1.4);

  c.save();
  c.globalAlpha = 0.65;
  strokeSmooth(c, [['M', 203.5, 105], ['C', 208, 111.5, 212.5, 116, 216.5, 119]], '#9AA8BE', 1.2);
  strokeSmooth(c, [['M', 216.5, 105], ['C', 212, 111.5, 207.5, 116, 203.5, 119]], '#9AA8BE', 1.2);
  c.restore();

  const glossGrad = c.createLinearGradient(176, 0, 244, 0);
  glossGrad.addColorStop(0, 'rgba(255,255,255,0)');
  glossGrad.addColorStop(0.32, 'rgba(255,255,255,0.88)');
  glossGrad.addColorStop(0.68, 'rgba(207,250,254,0.82)');
  glossGrad.addColorStop(1, 'rgba(255,255,255,0)');
  strokeSmooth(c, [['M', 178, 99], ['Q', 210, 90, 242, 99]], glossGrad, 4.2);

  // 呆毛
  c.save();
  c.translate(210, 78);
  c.rotate(ahogeOut * DEG);
  c.translate(-210, -78);
  fillStrokeSmooth(c, [
    ['M', 208.5, 79],
    ['C', 207, 65, 220, 57, 226, 66],
    ['C', 220, 64.5, 213.5, 70, 212, 79], ['Z'],
  ], frontHairGrad, '#7E8FA8', 1.35);
  c.restore();

  // 睡眠漂浮 Zzz
  if (state.sleeping) {
    const zt = (now * 0.55) % 1;
    c.save();
    c.font = 'bold 13px system-ui, sans-serif';
    c.fillStyle = '#22D3FF';
    c.globalAlpha = Math.sin(zt * Math.PI);
    c.fillText('Z', 252 + zt * 10, 98 - zt * 18);
    const zt2 = (zt + 0.5) % 1;
    c.font = 'bold 10px system-ui, sans-serif';
    c.fillStyle = '#94A3B8';
    c.globalAlpha = Math.sin(zt2 * Math.PI);
    c.fillText('z', 265 + zt2 * 9, 86 - zt2 * 16);
    c.restore();
  }
}

function renderFrame(now, lipActive, relaxedEyes) {
  ctx.save();
  ctx.setTransform(dpr, 0, 0, dpr, 0, 0);
  ctx.clearRect(0, 0, canvasW, canvasH);

  const scale = Math.min(canvasW / LOGICAL_W, canvasH / LOGICAL_H);
  const offX = canvasW / 2 - CHAR_OX * scale;
  const offY = (canvasH - LOGICAL_H * scale) / 2 + CHAR_OY * scale;
  ctx.translate(offX, offY);
  ctx.scale(scale, scale);

  const curY = springs.dropY.x;
  const walkBob = (state.patrol && !state.dragging && !state.sleeping)
    ? -Math.abs(Math.sin(state.walkPhase)) * 3.6 : 0;
  const breathY = Math.sin(now * (state.sleeping ? 1.5 : 2.3)) * (state.sleeping ? 1.4 : 1.7);

  // 脚底淡淡投影（被拎起拖走时渐隐）
  if (!state.dragging) {
    const liftRatio = clamp((-curY) / 70, 0, 1);
    ctx.save();
    ctx.fillStyle = `rgba(30, 38, 84, ${(0.14 * (1 - 0.85 * liftRatio)).toFixed(2)})`;
    ctx.beginPath();
    ctx.ellipse(210 + state.posX, 277, 32 * (1 - 0.5 * liftRatio), 4.8, 0, 0, Math.PI * 2);
    ctx.fill();
    ctx.restore();
  }

  // 窥屏眼神斜瞄通道
  let peekEb = 0;
  if (peekGlance.t >= 0) {
    const pr = peekGlance.t / peekGlance.dur;
    const env = pr < 0.2
      ? Math.sin((pr / 0.2) * Math.PI * 0.5)
      : (pr < 0.68 ? 1 : Math.cos(((pr - 0.68) / 0.32) * Math.PI * 0.5));
    peekEb = peekGlance.dir * 3.0 * env;
  }

  let lLegA = 0, rLegA = 0, lSlvA = 0, rSlvA = 0;
  if (state.dragging && state.dragMoved) {
    lLegA = Math.sin(now * 10.5) * 15 - springs.bodyTilt.x * 0.4;
    rLegA = -Math.sin(now * 10.5) * 15 - springs.bodyTilt.x * 0.4;
    lSlvA = 14 + Math.sin(now * 8) * 6;
    rSlvA = -14 - Math.sin(now * 8) * 6;
  } else if (state.patrol) {
    lLegA = Math.sin(state.walkPhase) * 16;
    rLegA = -Math.sin(state.walkPhase) * 16;
    lSlvA = -Math.sin(state.walkPhase) * 10;
    rSlvA = Math.sin(state.walkPhase) * 10;
  } else {
    lSlvA = Math.sin(now * 1.8) * 1.8;
    rSlvA = -Math.sin(now * 1.8) * 1.8;
  }

  const preset = EMO_PRESETS[state.displayEmo] || EMO_PRESETS.calm;
  const pxOff = state.sleeping ? 0 : (cursor.x * 2.4 * state.facing + peekEb);
  const pyOff = state.sleeping ? 0 : (cursor.y * 2.0);

  ctx.save();
  ctx.translate(state.posX, curY + walkBob + breathY);
  ctx.translate(210, 200);
  ctx.scale(state.facing, 1);
  ctx.rotate((springs.bodyTilt.x * state.facing) * DEG);
  ctx.translate(-210, -200);

  drawFoxTail(ctx, springs.tail.x);
  drawBackHair(ctx);
  drawLeg(ctx, false, lLegA);
  drawLeg(ctx, true, rLegA);
  drawSkirt(ctx);
  drawTorsoAndCollar(ctx);
  drawSleeve(ctx, false, lSlvA);
  drawSleeve(ctx, true, rSlvA);
  if (state.sleeping || state.displayEmo === 'sleepy') {
    drawSleepPillow(ctx);
  }

  const neckGrad = vGrad(ctx, 162, 174, [[0, '#FCEEE9'], [1, '#F7DFD9']]);
  fillStrokeSmooth(ctx, [
    ['M', 206, 162], ['L', 214, 162], ['L', 214, 174], ['L', 206, 174], ['Z'],
  ], neckGrad, '#C8A09E', 1.25);

  ctx.save();
  ctx.translate(210, 165);
  ctx.rotate(springs.headTilt.x * DEG);
  ctx.translate(-210, -165);
  drawRoundChibiHead(ctx, now, springs.ear.x, springs.ahoge.x, pxOff, pyOff, preset, lipActive, relaxedEyes);
  ctx.restore();

  ctx.restore();
  ctx.restore();
}

/* ---------- 像素级透明穿透 & UI 热区判定（轻量包围盒粗筛 + 坐标未变跳过回读） ---------- */
let _lastIgnoreState = null;
let _lastHitCx = null;
let _lastHitCy = null;
let _lastHitOpaque = false;
let _lastHitSampleAt = 0;
let _lastInsideState = false;

function setHostIgnoreMouse(ignore) {
  if (!window.__host || !window.__host.setIgnoreMouse) return;
  const next = !!ignore;
  if (next === _lastIgnoreState) return;
  _lastIgnoreState = next;
  try { window.__host.setIgnoreMouse(next); } catch (_e) {}
}

function isPointInRect(cx, cy, el) {
  if (!el) return false;
  const st = getComputedStyle(el);
  if (st.display === 'none' || st.visibility === 'hidden') return false;
  const r = el.getBoundingClientRect();
  return r.width > 0 && r.height > 0 && cx >= r.left && cx <= r.right && cy >= r.top && cy <= r.bottom;
}

function isOverInteractiveUI(cx, cy) {
  if (inputbarEl && inputbarEl.classList.contains('open')) return true;
  if (ctxMenuEl && ctxMenuEl.classList.contains('open')) return true;
  if (unreadFoldEl && unreadFoldEl.classList.contains('show') && isPointInRect(cx, cy, unreadFoldEl)) return true;
  if (isPointInRect(cx, cy, hotzoneEl)) return true;
  return false;
}

function isInsideCharacterCoarseBBox(cx, cy) {
  const scale = Math.min(canvasW / LOGICAL_W, canvasH / LOGICAL_H);
  const offX = canvasW / 2 - CHAR_OX * scale;
  const offY = (canvasH - LOGICAL_H * scale) / 2 + CHAR_OY * scale;
  const lx = (cx - offX) / Math.max(scale, 0.01) - state.posX;
  const ly = (cy - offY) / Math.max(scale, 0.01) - springs.dropY.x;
  // 含狐尾/发丝/耳尖/呼吸微摆的宽松逻辑包围盒（外围完全透明区直接免读 GPU 像素）
  return lx >= 132 && lx <= 298 && ly >= 42 && ly <= 292;
}

function isOpaqueAt(cx, cy) {
  if (!isInsideCharacterCoarseBBox(cx, cy)) {
    _lastHitCx = cx;
    _lastHitCy = cy;
    _lastHitOpaque = false;
    _lastHitSampleAt = performance.now();
    return false;
  }
  const now = performance.now();
  const moved = (_lastHitCx === null || _lastHitCy === null || Math.abs(cx - _lastHitCx) >= 1 || Math.abs(cy - _lastHitCy) >= 1);
  // 光标未移动且角色未在巡逻/拎起摆动时复用上次采样结果，避免 20Hz 同步 getImageData 抖动
  const dynamicMotion = state.patrol || state.dragging || Math.abs(springs.dropY.x) > 1;
  if (!moved && (!dynamicMotion || (now - _lastHitSampleAt) < 120)) {
    return _lastHitOpaque;
  }
  const px = Math.round(cx * dpr);
  const py = Math.round(cy * dpr);
  if (px < 0 || py < 0 || px >= canvas.width || py >= canvas.height) {
    _lastHitCx = cx; _lastHitCy = cy; _lastHitOpaque = false; _lastHitSampleAt = now;
    return false;
  }
  const r = Math.max(2, Math.round(4 * dpr));
  const x0 = clamp(px - r, 0, canvas.width - 1);
  const y0 = clamp(py - r, 0, canvas.height - 1);
  const x1 = clamp(px + r, 0, canvas.width - 1);
  const y1 = clamp(py + r, 0, canvas.height - 1);
  const sw = Math.max(1, x1 - x0 + 1);
  const sh = Math.max(1, y1 - y0 + 1);
  let opaque = false;
  try {
    // 单次小块采样替代 5 次同步 getImageData 调用
    const data = ctx.getImageData(x0, y0, sw, sh).data;
    const cxOff = px - x0, cyOff = py - y0;
    const checkPts = [
      [cxOff, cyOff],
      [0, cyOff],
      [sw - 1, cyOff],
      [cxOff, 0],
      [cxOff, sh - 1],
    ];
    for (let i = 0; i < checkPts.length; i++) {
      const idx = (checkPts[i][1] * sw + checkPts[i][0]) * 4 + 3;
      if (data[idx] > 14) {
        opaque = true;
        break;
      }
    }
  } catch (_e) {
    opaque = true;
  }
  _lastHitCx = cx;
  _lastHitCy = cy;
  _lastHitOpaque = opaque;
  _lastHitSampleAt = now;
  return opaque;
}

function updateMousePassThrough(cx, cy, inside) {
  if (!window.__host || !window.__host.setIgnoreMouse) return;
  if (state.dragging) { setHostIgnoreMouse(false); return; }
  if (inputbarEl && inputbarEl.classList.contains('open')) {
    setHostIgnoreMouse(false); return;
  }
  if (ctxMenuEl && ctxMenuEl.classList.contains('open')) {
    setHostIgnoreMouse(false); return;
  }
  if (!inside) {
    _lastInsideState = false;
    setHostIgnoreMouse(false);
    return;
  }
  if (!_lastInsideState) {
    _lastInsideState = true;
    _lastHitCx = null;
    _lastHitCy = null;
  }
  const hit = isOverInteractiveUI(cx, cy) || isOpaqueAt(cx, cy);
  setHostIgnoreMouse(!hit);
}

/* ---------- 交互：拖拽拎起摆锤 / 摸头粒子 / 滚轮缩放 / 右键菜单 ---------- */
function spawnParticles(clientX, clientY, isGrumpy) {
  if (!particlesEl) return;
  const syms = isGrumpy ? ['💢', '!', '✦'] : ['✦', '❄', '💙', '✨'];
  const cols = isGrumpy ? ['#fb7185', '#f43f5e', '#94a3b8'] : ['#22d3ee', '#7dd3fc', '#f472b6', '#e2e8f0'];
  for (let i = 0; i < 4; i++) {
    const el = document.createElement('span');
    el.className = 'particle-pop';
    el.textContent = syms[Math.floor(Math.random() * syms.length)];
    el.style.color = cols[Math.floor(Math.random() * cols.length)];
    el.style.left = `${clamp(clientX + (Math.random() * 34 - 17), 10, canvasW - 22)}px`;
    el.style.top = `${clamp(clientY + (Math.random() * 14 - 12), 16, canvasH - 22)}px`;
    particlesEl.appendChild(el);
    setTimeout(() => el.remove(), 920);
  }
}

function triggerHeadPat(clientX = canvasW * 0.5, clientY = canvasH * 0.42) {
  const now = performance.now() / 1000;
  if (state.sleeping) {
    kickEars(0.65);
    spawnParticles(clientX, clientY, false);
    state.patUntil = now + 1.6;
  } else if (state.emotion === 'angry') {
    kickEars(1.1);
    spawnParticles(clientX, clientY, true);
    state.patUntil = now + 1.8;
  } else {
    state.displayEmo = 'shy';
    kickEars(1.25);
    spawnParticles(clientX, clientY, false);
    state.patUntil = now + 2.2;
  }
  if (!IS_ROOM_EMBED && window.__host && window.__host.spaceTouch) {
    try {
      window.__host.spaceTouch('pat').then((res) => {
        if (res && res.flipped_to_ruffled) {
          state.displayEmo = 'angry';
          state.patUntil = (performance.now() / 1000) + 2.4;
          kickEars(1.15);
          spawnParticles(clientX, clientY, true);
        }
      }).catch(() => {});
    } catch (_e) {}
  }
}

window.addEventListener('wheel', (e) => {
  e.preventDefault();
  try {
    if (window.__host && window.__host.wheelScale) {
      window.__host.wheelScale(e.deltaY < 0 ? 1 : -1);
    }
  } catch (_e) {}
}, { passive: false });

canvas.addEventListener('mousedown', (e) => {
  if (e.button !== 0) return;
  closeCtxMenu();
  state.dragging = true;
  state.dragMoved = false;
  state.dragDownAt = performance.now();
  state.dragStartClient = { x: e.clientX, y: e.clientY };
  try {
    if (window.__host && window.__host.dragStart) window.__host.dragStart();
  } catch (_e) {}
});

window.addEventListener('mousemove', (e) => {
  if (!hasGlobalCursor) {
    cursor.tx = clamp((e.clientX / Math.max(canvasW, 1)) * 2 - 1, -1, 1);
    cursor.ty = clamp((e.clientY / Math.max(canvasH, 1)) * 2 - 1, -1, 1);
  }
  if (state.dragging && !state.dragMoved) {
    if (Math.hypot(e.clientX - state.dragStartClient.x, e.clientY - state.dragStartClient.y) >= 5) {
      state.dragMoved = true;
    }
  }
});

function finishDrag(e) {
  if (!state.dragging) return;
  const wasMoved = state.dragMoved;
  const dtClick = performance.now() - state.dragDownAt;
  state.dragging = false;
  try {
    if (window.__host && window.__host.dragEnd) window.__host.dragEnd();
  } catch (_e) {}
  if (!wasMoved && dtClick < 350 && e) {
    triggerHeadPat(e.clientX, e.clientY);
  } else if (wasMoved) {
    springs.dropY.x = -14;
    springs.dropY.v = 95;
    kickEars(0.75);
  }
}
window.addEventListener('mouseup', (e) => finishDrag(e));
window.addEventListener('blur', () => {
  finishDrag(null);
  closeCtxMenu();
});

if (hasGlobalCursor) {
  window.__host.onCursor((c) => {
    updateMousePassThrough(c.x, c.y, c.inside);
    if (state.dragging && state.dragMoved && state.lastCursorX !== null) {
      const vx = c.x - state.lastCursorX;
      springs.bodyTilt.v += clamp(-vx * 2.8, -22, 22);
    }
    state.lastCursorX = c.x;

    if (state.sleeping || c.idleMs > 9000) {
      cursor.tx = 0; cursor.ty = 0;
      return;
    }
    if (c.inside) {
      cursor.tx = clamp((c.x / Math.max(c.w, 1)) * 2 - 1, -1, 1);
      cursor.ty = clamp((c.y / Math.max(c.h, 1)) * 2 - 1, -1, 1);
    } else {
      const dx = (c.x - c.w / 2) / Math.max(c.w * 1.4, 520);
      const dy = (c.y - c.h / 2) / Math.max(c.h * 1.4, 560);
      cursor.tx = clamp(dx, -1, 1) * 0.28;
      cursor.ty = clamp(dy, -1, 1) * 0.24;
    }
  });
}

/* ---------- 气泡、未读折角、迷你输入条与右键菜单 ---------- */
let _bubbleTimer = null;
let _lastMsgSeq = 0;

function showUnreadFold() {
  if (unreadFoldEl) unreadFoldEl.classList.add('show');
}
function hideUnreadFold() {
  if (unreadFoldEl) unreadFoldEl.classList.remove('show');
}
window.clearUnreadFold = hideUnreadFold;

function closeCtxMenu() {
  if (ctxMenuEl) ctxMenuEl.classList.remove('open');
}

window.addEventListener('contextmenu', (e) => {
  e.preventDefault();
  if (!ctxMenuEl) return;
  if (ctxPatrolBtn) {
    ctxPatrolBtn.textContent = state.patrol ? '停下巡逻' : '开启巡逻';
  }
  const x = clamp(e.clientX, 8, Math.max(8, canvasW - 118));
  const y = clamp(e.clientY, 8, Math.max(8, canvasH - 108));
  ctxMenuEl.style.left = `${x}px`;
  ctxMenuEl.style.top = `${y}px`;
  ctxMenuEl.classList.add('open');
  setHostIgnoreMouse(false);
});

window.addEventListener('mousedown', (e) => {
  if (ctxMenuEl && ctxMenuEl.classList.contains('open') && !ctxMenuEl.contains(e.target)) {
    closeCtxMenu();
  }
});

if (ctxPatrolBtn) {
  ctxPatrolBtn.addEventListener('click', () => {
    state.patrol = !state.patrol;
    if (!state.patrol) { state.posX = 0; state.facing = 1; }
    closeCtxMenu();
  });
}
if (ctxPatBtn) {
  ctxPatBtn.addEventListener('click', () => {
    closeCtxMenu();
    triggerHeadPat(canvasW * 0.5, canvasH * 0.45);
  });
}
if (ctxHideBubbleBtn) {
  ctxHideBubbleBtn.addEventListener('click', () => {
    closeCtxMenu();
    if (_bubbleTimer) clearTimeout(_bubbleTimer);
    if (bubbleEl) bubbleEl.classList.remove('show');
  });
}

function initUI() {
  [hotzoneEl, inputbarEl, unreadFoldEl, ctxMenuEl].forEach((el) => {
    if (!el) return;
    el.addEventListener('mousedown', (e) => e.stopPropagation());
    el.addEventListener('wheel', (e) => e.stopPropagation(), { passive: true });
  });

  function openBar() {
    closeCtxMenu();
    setHostIgnoreMouse(false);
    inputbarEl.classList.add('open');
    hotzoneEl.style.display = 'none';
    setTimeout(() => chatinputEl.focus(), 30);
  }
  function closeBar() {
    inputbarEl.classList.remove('open');
    hotzoneEl.style.display = '';
    chatinputEl.value = '';
    chatinputEl.blur();
  }
  function send() {
    const text = chatinputEl.value.trim();
    if (!text) { closeBar(); return; }
    try {
      if (window.__host && window.__host.chatSend) {
        window.__host.chatSend(text);
      }
    } catch (_e) {}
    closeBar();
  }

  hotzoneEl.addEventListener('click', openBar);
  chatsendEl.addEventListener('click', send);
  chatinputEl.addEventListener('keydown', (e) => {
    if (e.isComposing || e.keyCode === 229) return;
    if (e.key === 'Enter') send();
    else if (e.key === 'Escape') closeBar();
  });

  if (unreadFoldEl) {
    unreadFoldEl.addEventListener('click', () => {
      hideUnreadFold();
      if (bubbleEl && bubbleBodyEl && bubbleBodyEl.textContent) {
        bubbleEl.classList.add('show');
        if (_bubbleTimer) clearTimeout(_bubbleTimer);
        _bubbleTimer = setTimeout(() => {
          bubbleEl.classList.remove('show');
        }, 12000);
      }
    });
  }
}
initUI();

/* ---------- 宿主同步接口（与 unified.js 100% 匹配） ---------- */
window.setEmotion = (name) => {
  const next = EMO_PRESETS[name] ? name : 'calm';
  const changed = next !== state.emotion;
  state.emotion = next;
  if (performance.now() / 1000 >= state.patUntil) {
    state.displayEmo = next;
  }
  state.emoSetAt = performance.now() / 1000;
  if (changed && (next === 'happy' || next === 'surprised' || next === 'curious')) {
    kickEars(next === 'surprised' ? 1.25 : 0.95);
  }
};

window.setTalking = (on) => {
  const next = !!on;
  const was = state.talking;
  state.talking = next;
  if (next) {
    state.emoSetAt = performance.now() / 1000;
    if (!was) {
      lipState.streamSeen = false;
      resetLipQueue();
    }
  }
};

window.resetLip = () => resetLipQueue();
window.pushLipChunk = (text) => pushLipChunk(text);
window.setSleeping = (on) => {
  state.sleeping = !!on;
  if (state.sleeping) state.patrol = false;
};
window.triggerPeekGlance = (dir) => {
  if (state.sleeping) return;
  peekGlance.t = 0;
  peekGlance.dur = 1.4;
  peekGlance.dir = (dir === 1 || dir === -1) ? dir : (peekGlance.dir === -1 ? 1 : -1);
  kickEars(0.75);
};

window.onPetMsg = (text, msgSeq, secs, skipLip, opts) => {
  if (!text || msgSeq <= _lastMsgSeq) return;
  _lastMsgSeq = msgSeq;
  const o = opts && typeof opts === 'object' ? opts : {};
  const isPeek = !!o.peeked;
  const markUnread = !!o.markUnread;
  if (bubbleTagEl) bubbleTagEl.classList.toggle('show', isPeek);
  hideUnreadFold();
  if (!bubbleEl) return;
  bubbleBodyEl.textContent = text;
  bubbleEl.classList.add('show');
  bubbleBodyEl.scrollTop = 0;
  if (isPeek) window.triggerPeekGlance();
  if (!skipLip && !state.talking) {
    resetLipQueue();
    pushLipChunk(text);
  }
  if (_bubbleTimer) clearTimeout(_bubbleTimer);
  _bubbleTimer = setTimeout(() => {
    bubbleEl.classList.remove('show');
    if (markUnread) showUnreadFold();
  }, Math.max(3, (secs || 12)) * 1000);
};

let _propTimer = null;
window.hideProp = () => {
  if (_propTimer) { clearTimeout(_propTimer); _propTimer = null; }
  const box = document.getElementById('prop-sticker');
  if (box) box.classList.remove('show', 'draw-anim');
};

const _SVG_ALLOWED_TAGS = new Set([
  'svg', 'g', 'defs', 'clippath', 'mask', 'pattern', 'symbol',
  'lineargradient', 'radialgradient', 'stop',
  'path', 'circle', 'ellipse', 'rect', 'line', 'polygon', 'polyline',
  'text', 'tspan', 'title', 'desc',
  'filter', 'fegaussianblur', 'fedropshadow', 'feoffset', 'fecolormatrix',
  'femerge', 'femergenode', 'feblend', 'feflood', 'fecomposite',
]);
const _SVG_ALLOWED_ATTRS = new Set([
  'id', 'class', 'viewbox', 'xmlns', 'width', 'height',
  'x', 'y', 'x1', 'y1', 'x2', 'y2', 'cx', 'cy', 'r', 'rx', 'ry', 'fx', 'fy', 'dx', 'dy',
  'd', 'points', 'transform',
  'fill', 'fill-opacity', 'fill-rule',
  'stroke', 'stroke-width', 'stroke-opacity', 'stroke-linecap', 'stroke-linejoin',
  'stroke-dasharray', 'stroke-dashoffset', 'stroke-miterlimit',
  'opacity', 'clip-path', 'clip-rule', 'mask', 'filter',
  'offset', 'stop-color', 'stop-opacity', 'gradientunits', 'gradienttransform', 'spreadmethod',
  'preserveaspectratio', 'patternunits', 'patterntransform', 'maskunits', 'clippathunits',
  'font-family', 'font-size', 'font-weight', 'font-style', 'text-anchor', 'dominant-baseline', 'letter-spacing',
  'pointer-events', 'visibility', 'display', 'style',
  'stddeviation', 'in', 'in2', 'result', 'mode', 'values', 'type', 'operator', 'flood-color', 'flood-opacity',
  'vector-effect', 'shape-rendering', 'paint-order', 'aria-label', 'aria-hidden', 'role',
]);
const _SVG_URL_ATTRS = new Set(['clip-path', 'mask', 'filter', 'fill', 'stroke']);

function sanitizeSvgStyle(val) {
  const s = String(val || '');
  if (!s) return '';
  if (/(?:expression\s*\(|javascript\s*:|vbscript\s*:|@import|behavior\s*:|-moz-binding)/i.test(s)) return '';
  if (/url\s*\(\s*['"]?\s*(?!#)/i.test(s)) return '';
  return s;
}

function sanitizeSvgElement(el) {
  if (!el || el.nodeType !== 1) return null;
  const tag = String(el.localName || el.nodeName || '').toLowerCase();
  if (!_SVG_ALLOWED_TAGS.has(tag)) return null;
  const attrs = Array.from(el.attributes || []);
  for (let i = 0; i < attrs.length; i++) {
    const attr = attrs[i];
    const name = String(attr.name || '');
    const lower = name.toLowerCase();
    const val = String(attr.value || '').trim();
    if (lower.startsWith('on')) {
      el.removeAttribute(name);
      continue;
    }
    if (lower === 'href' || lower === 'xlink:href') {
      if (!/^#[A-Za-z_][A-Za-z0-9_.:-]*$/.test(val)) el.removeAttribute(name);
      continue;
    }
    if (lower.startsWith('data-')) {
      if (!/^data-[a-z0-9_-]+$/i.test(lower)) el.removeAttribute(name);
      continue;
    }
    if (!_SVG_ALLOWED_ATTRS.has(lower)) {
      el.removeAttribute(name);
      continue;
    }
    if (lower === 'style') {
      const cleanStyle = sanitizeSvgStyle(val);
      if (cleanStyle) el.setAttribute(name, cleanStyle);
      else el.removeAttribute(name);
      continue;
    }
    if (_SVG_URL_ATTRS.has(lower) && /url\s*\(/i.test(val) && !/^url\(\s*['"]?#[A-Za-z_][A-Za-z0-9_.:-]*['"]?\s*\)$/i.test(val)) {
      el.removeAttribute(name);
    }
  }
  const children = Array.from(el.childNodes || []);
  for (let i = 0; i < children.length; i++) {
    const ch = children[i];
    if (ch.nodeType === 1) {
      if (!sanitizeSvgElement(ch)) ch.remove();
    } else if (ch.nodeType !== 3) {
      ch.remove();
    }
  }
  return el;
}

window.showProp = (payload) => {
  if (!payload || !payload.svg) return;
  const box = document.getElementById('prop-sticker');
  const svgWrap = document.getElementById('prop-sticker-svg');
  const labelEl = document.getElementById('prop-sticker-label');
  if (!box || !svgWrap || !labelEl) return;

  if (_propTimer) { clearTimeout(_propTimer); _propTimer = null; }
  svgWrap.replaceChildren();
  try {
    let rawSvg = String(payload.svg);
    if (!/\bxmlns\s*=/i.test(rawSvg)) {
      rawSvg = rawSvg.replace(/<svg\b/i, '<svg xmlns="http://www.w3.org/2000/svg"');
    }
    const doc = new DOMParser().parseFromString(rawSvg, 'image/svg+xml');
    const root = doc && doc.documentElement;
    if (!root || String(root.nodeName).toLowerCase() !== 'svg') return;
    if (!sanitizeSvgElement(root)) return;
    svgWrap.appendChild(document.importNode(root, true));
  } catch (_e) {
    return;
  }
  labelEl.textContent = String(payload.item_name || '').slice(0, 12);

  box.classList.remove('draw-anim');
  if (payload.animate_draw !== false) {
    svgWrap.querySelectorAll('path,circle,rect,ellipse,line').forEach((el) => {
      try {
        const len = typeof el.getTotalLength === 'function' ? Math.ceil(el.getTotalLength()) : 220;
        el.style.setProperty('--dash-len', String(Math.max(40, len)));
      } catch (_e) {}
    });
    void box.offsetWidth;
    box.classList.add('draw-anim');
  }
  box.classList.add('show');

  if (payload.pet_effect === 'eat_bounce') {
    springs.dropY.v = -85;
    kickEars(1.1);
    spawnParticles(canvasW * 0.5, canvasH * 0.42, false);
  } else if (payload.pet_effect === 'gentle_bob') {
    kickEars(0.55);
  }

  const dur = Math.max(5000, Number(payload.duration_ms || 90000));
  _propTimer = setTimeout(() => window.hideProp(), dur);
};

/* ---------- 自控眨眼与主动画循环 ---------- */
setInterval(() => {
  const p = EMO_PRESETS[state.displayEmo] || EMO_PRESETS.calm;
  if (state.sleeping || p.eye === 'closed' || p.eye === 'happy' || state.blinking) return;
  state.blinking = true;
  setTimeout(() => { state.blinking = false; }, 135);
}, 3600);

let lastT = performance.now() / 1000;
function tick() {
  const now = performance.now() / 1000;
  const dt = Math.min(0.05, Math.max(0.001, now - lastT));
  lastT = now;

  if (state.patUntil > 0 && now >= state.patUntil) {
    state.patUntil = 0;
    state.displayEmo = state.emotion;
  }

  const lipActive = stepLipSync(now, dt);
  if ((state.talking || lipActive) && state.emotion !== 'calm') {
    state.emoSetAt = now;
  }
  const relaxedEyes = (
    state.emotion !== 'calm' && state.emotion !== 'sleepy'
    && state.emoSetAt > 0 && (now - state.emoSetAt) > 12 && now >= state.patUntil
  );

  if (IS_ROOM_EMBED) {
    if (roomWalking && !state.sleeping) {
      state.walkPhase += dt * 8.0;
    } else {
      state.walkPhase = 0;
    }
    state.posX = 0;
  } else if (state.patrol && !state.dragging && !state.sleeping) {
    state.posX += state.facing * 26 * dt;
    if (state.posX > 34) { state.posX = 34; state.facing = -1; kickEars(0.5); }
    else if (state.posX < -34) { state.posX = -34; state.facing = 1; kickEars(0.5); }
    state.walkPhase += dt * 9.0;
  } else {
    state.walkPhase = 0;
    if (Math.abs(state.posX) > 0.2) {
      state.posX += (0 - state.posX) * Math.min(1, dt * 6);
    } else {
      state.posX = 0;
    }
  }

  if (!state.dragging) stepSpring(springs.dropY, 0, dt);

  if (peekGlance.t >= 0) {
    peekGlance.t += dt;
    if (peekGlance.t >= peekGlance.dur) peekGlance.t = -1;
  }

  cursor.x += (cursor.tx - cursor.x) * 0.12;
  cursor.y += (cursor.ty - cursor.y) * 0.12;

  const p = EMO_PRESETS[state.displayEmo] || EMO_PRESETS.calm;
  const targetBodyTilt = state.dragging ? 0 : (state.patrol ? state.facing * 2.2 : 0);
  stepSpring(springs.bodyTilt, targetBodyTilt, dt);

  let peekAx = 0;
  if (peekGlance.t >= 0) {
    const pr = peekGlance.t / peekGlance.dur;
    const env = pr < 0.2
      ? Math.sin((pr / 0.2) * Math.PI * 0.5)
      : (pr < 0.68 ? 1 : Math.cos(((pr - 0.68) / 0.32) * Math.PI * 0.5));
    peekAx = peekGlance.dir * 8 * env;
  }

  const hTarget = p.tilt + (state.sleeping ? 0 : cursor.x * 3.8 * state.facing) + peekAx + Math.sin(now * 0.9) * 1.1;
  stepSpring(springs.headTilt, hTarget, dt);
  stepSpring(springs.ear, p.ear - cursor.x * 2.5, dt);
  stepSpring(springs.ahoge, p.ahoge - cursor.x * 4 + Math.sin(now * 2.1) * 3.2, dt);
  stepSpring(springs.tail, Math.sin(now * (state.displayEmo === 'happy' ? 5.2 : 2.1)) * (state.displayEmo === 'happy' ? 14 : 7), dt);

  renderFrame(now, lipActive, relaxedEyes);
  requestAnimationFrame(tick);
}

/* ---------- 结构化宿主指令分发（Wave 5 #13：零 executeJavaScript） ---------- */
const _ALLOWED_HOST_CMDS = new Set([
  'setEmotion', 'setTalking', 'resetLip', 'pushLipChunk', 'setSleeping',
  'triggerPeekGlance', 'onPetMsg', 'clearUnreadFold', 'showProp', 'hideProp',
]);
if (!IS_ROOM_EMBED && window.__host && window.__host.onHostCmd) {
  window.__host.onHostCmd((msg) => {
    if (!msg || typeof msg !== 'object') return;
    const cmd = String(msg.cmd || '');
    if (!_ALLOWED_HOST_CMDS.has(cmd)) return;
    const fn = window[cmd];
    if (typeof fn === 'function') {
      try {
        fn.apply(window, Array.isArray(msg.args) ? msg.args : []);
      } catch (_e) {}
    }
  });
}

window.addEventListener('dragover', (e) => e.preventDefault());
window.addEventListener('drop', (e) => e.preventDefault());

if (IS_ROOM_EMBED) {
  window.addEventListener('message', (ev) => {
    const d = ev && ev.data;
    if (!d || d.type !== 'roomPose') return;
    if (typeof d.sleeping === 'boolean') state.sleeping = d.sleeping;
    if (typeof d.walking === 'boolean') roomWalking = d.walking;
    if (d.facing === 1 || d.facing === -1) state.facing = d.facing;
    if (typeof d.emotion === 'string' && d.emotion) {
      state.emotion = d.emotion;
      state.displayEmo = d.emotion;
    }
    if (d.hop) {
      springs.dropY.v = -65;
      kickEars(0.7);
    }
  });
}

window.__ready = true;
requestAnimationFrame(tick);
