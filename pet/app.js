/* 江风 Live2D 渲染桥（2026-11-13）
 *
 * 宿主：Electron 透明窗（main.js）
 * 模型参数全用上：
 *   ParamAngleX/Y/Z       鼠标跟随（Z 是物理输入：歪头 → 头发/耳朵/呆毛甩动）
 *   ParamEyeLOpen/ROpen   自控眨眼（不用内置，睡眠时可闭住）
 *   ParamEyeLSmile/RSmile 情绪=开心/害羞
 *   ParamEyeBallX/Y       视线跟随（比头快半拍）
 *   ParamMouthOpenY       字符级真口型开合（队列 + 升峰落包络 + 二阶阻尼）
 *   ParamMouthForm        情绪基础嘴型 + 字符级嘴角/圆唇形变叠加（clamp -1~+1）
 *   ParamCheek            情绪=害羞（脸红）
 *   ParamBodyAngleX       身体跟随（迟钝版）
 *   ParamBreath           呼吸正弦
 *   ParamHairFront/Side/Back、Param、Param2  物理已关闭，程序直接驱动
 *                         （稳态随头部角度滞后 + 随机波浪）
 *
 * 布局：离屏渲染测量人物真实包围盒 → 按宽度铺满、底部裁切（只到大腿）。
 */

// 嵌入模式（聊天主窗左侧立绘舞台：?embedded=1）与独立悬浮桌宠模式共用一套引擎
const EMBEDDED = new URLSearchParams(location.search).get('embedded') === '1';

// 独立桌宠顶部预留 22.5% 透明留白给气泡；内置圆角画框按精致比例居中+裙摆底边锚定（完整留裙、藏底端发尖、头顶与左右自然留白）
const CROP = EMBEDDED
  ? { widthRatio: 1.04, topPad: 0.08, bottomAnchor: 0.84 }
  : { widthRatio: 0.94, topPad: 0.225 };

const app = new PIXI.Application({
  backgroundAlpha: 0,
  antialias: true,
  resizeTo: window,
});
app.ticker.maxFPS = 60;
document.body.appendChild(app.view);

// WebGL 上下文丢失自愈（显卡切换/驱动重置/覆盖层冲突时防止变全透明幽灵窗，60s 内最多重载 3 次）
app.view.addEventListener('webglcontextlost', (e) => {
  e.preventDefault();
  try {
    const key = 'kawakaze_webgl_reloads';
    const now = Date.now();
    const list = JSON.parse(sessionStorage.getItem(key) || '[]').filter((t) => (now - t) < 60000);
    if (list.length >= 3) return;
    list.push(now);
    sessionStorage.setItem(key, JSON.stringify(list));
  } catch (_err) {}
  setTimeout(() => { try { location.reload(); } catch (_err) {} }, 600);
});

let model = null;
const state = {
  emotion: 'calm',      // calm / happy / touched / shy / angry / speechless / sad / curious / surprised / sleepy
  talking: false,
  sleeping: false,
  emoSetAt: 0,          // 最近一次非平静情绪的时间戳（秒），用于强表情自然回落
};

const clamp = (v, lo, hi) => Math.max(lo, Math.min(hi, v));
const mouse = { tx: 0, ty: 0, x: 0, y: 0 };
const hasGlobalCursor = !EMBEDDED && !!(window.__host && window.__host.onCursor);

if (!hasGlobalCursor) {
  window.addEventListener('mousemove', (e) => {
    mouse.tx = (e.clientX / Math.max(window.innerWidth, 1)) * 2 - 1;
    mouse.ty = (e.clientY / Math.max(window.innerHeight, 1)) * 2 - 1;
    if (EMBEDDED) {
      document.body.style.cursor = isHeadZoneAt(e.clientX, e.clientY) ? 'pointer' : 'default';
    }
  });
  window.addEventListener('mouseleave', () => {
    mouse.tx = 0; mouse.ty = 0;
    if (EMBEDDED) document.body.style.cursor = 'default';
  });
}

/* 拖动 + 摸头微反馈区分：移动 <5px 且耗时 <350ms 视为轻点（摸头不误触拖动） */
if (!EMBEDDED) {
  window.addEventListener('wheel', (e) => {
    e.preventDefault();
    try {
      if (window.__host && window.__host.wheelScale) {
        window.__host.wheelScale(e.deltaY < 0 ? 1 : -1);
      }
    } catch (err) {}
  }, { passive: false });
}

let dragging = false;
let dragOrigin = null;
window.addEventListener('mousedown', (e) => {
  if (e.button !== 0) return;
  dragging = true;
  dragOrigin = { x: e.clientX, y: e.clientY, t: performance.now(), moved: false };
  if (!EMBEDDED) {
    try {
      if (window.__host) window.__host.dragStart();
    } catch (err) {}
  }
});
window.addEventListener('mousemove', (e) => {
  if (dragging && dragOrigin && !dragOrigin.moved) {
    if (Math.hypot(e.clientX - dragOrigin.x, e.clientY - dragOrigin.y) >= 5) {
      dragOrigin.moved = true;
    }
  }
});
function finishDrag(e) {
  if (!dragging) return;
  dragging = false;
  if (!EMBEDDED) {
    try { if (window.__host) window.__host.dragEnd(); } catch (err) {}
  }
  if (dragOrigin && !dragOrigin.moved && e &&
      (performance.now() - dragOrigin.t) < 350 &&
      isHeadZoneAt(e.clientX, e.clientY)) {
    triggerHeadPat();
  }
  dragOrigin = null;
}
window.addEventListener('mouseup', (e) => finishDrag(e));
window.addEventListener('blur', () => finishDrag(null));

/* ---- 二阶弹簧阻尼物理（2026-11-26：头发/狐耳/呆毛惯性回弹，零每帧分配） ---- */
function makeSpring(k, d, lo, hi) {
  return { x: 0, v: 0, k, d, lo, hi };
}
function stepSpring(sp, target, dt, kick = 0) {
  const h = Math.min(Math.max(dt, 0.001), 0.04);  // 限幅防卡顿后弹簧发散
  const acc = (target - sp.x) * sp.k - sp.v * sp.d + kick;
  sp.v += acc * h;
  sp.x += sp.v * h;
  if (sp.x < sp.lo) { sp.x = sp.lo; if (sp.v < 0) sp.v *= -0.25; }
  else if (sp.x > sp.hi) { sp.x = sp.hi; if (sp.v > 0) sp.v *= -0.25; }
  return sp.x;
}
const springs = {
  hairFront: makeSpring(55, 6.0, -1, 1),     // 前发：轻快跟手
  hairSide:  makeSpring(42, 5.0, -1, 1),     // 侧发：略重拖尾
  hairBack:  makeSpring(28, 4.2, -1, 1),     // 后发：沉稳慢摆
  ear:       makeSpring(72, 6.2, -30, 30),   // 狐耳：清脆有弹性
  ahoge:     makeSpring(60, 4.6, -30, 30),   // 呆毛：最 Q 弹
};
const _prevHead = { ax: 0, az: 0, init: false };

/* ---- 狐耳/呆毛脉冲 + 摸头微反应（2026-11-26：直接给弹簧速度冲量） ---- */
const earImpulse = { t: -1, dur: 0.75, amp: 1.0 };
const _impBuf = { ear: 0, ahoge: 0 };
function triggerEarImpulse(amp = 1.0, dur = 0.75) {
  earImpulse.t = 0;
  earImpulse.dur = dur;
  earImpulse.amp = amp;
  // 真实速度冲量：激发弹簧自然过冲与余震回弹
  springs.ear.v += amp * 135;
  springs.ahoge.v += amp * 175;
  springs.hairFront.v += amp * 1.4;
}
function sampleEarImpulse(dt) {
  if (earImpulse.t < 0) { _impBuf.ear = 0; _impBuf.ahoge = 0; return _impBuf; }
  earImpulse.t += dt;
  const p = earImpulse.t / earImpulse.dur;
  if (p >= 1) { earImpulse.t = -1; _impBuf.ear = 0; _impBuf.ahoge = 0; return _impBuf; }
  const env = Math.sin(Math.PI * p) * Math.exp(-p * 1.4);
  const osc = Math.sin(p * Math.PI * 4.5);
  _impBuf.ear = earImpulse.amp * 13 * osc * env;
  _impBuf.ahoge = earImpulse.amp * 16 * Math.sin((p + 0.06) * Math.PI * 4.5) * env;
  return _impBuf;
}

const patReact = { until: 0, mode: 'shy' };
function triggerHeadPat() {
  const now = performance.now() / 1000;
  if (state.sleeping) {
    patReact.mode = 'sleepy';
    patReact.until = now + 1.6;
    triggerEarImpulse(0.65, 0.7);
  } else if (state.emotion === 'angry') {
    patReact.mode = 'grumpy';
    patReact.until = now + 2.0;
    triggerEarImpulse(1.1, 0.65);
  } else {
    patReact.mode = 'shy';
    patReact.until = now + 2.4;
    triggerEarImpulse(1.2, 0.85);
  }
}

/* ---- 窥屏眼神微动画（2026-11-26：约 1.4s 往旁边快速瞄一眼再收回，自动归零） ---- */
const peekGlance = { t: -1, dur: 1.4, dir: 1 };
const _peekBuf = { ax: 0, az: 0, ebx: 0, eby: 0 };
function triggerPeekGlance(dir) {
  if (state.sleeping) return;
  peekGlance.t = 0;
  peekGlance.dur = 1.4;
  if (dir === 1 || dir === -1) {
    peekGlance.dir = dir;
  } else {
    peekGlance.dir = (peekGlance.dir === -1) ? 1 : -1;
  }
  triggerEarImpulse(0.75, 0.7);
}
function samplePeekGlance(dt) {
  if (peekGlance.t < 0) {
    _peekBuf.ax = 0; _peekBuf.az = 0; _peekBuf.ebx = 0; _peekBuf.eby = 0;
    return _peekBuf;
  }
  peekGlance.t += dt;
  const p = peekGlance.t / peekGlance.dur;
  if (p >= 1) {
    peekGlance.t = -1;
    _peekBuf.ax = 0; _peekBuf.az = 0; _peekBuf.ebx = 0; _peekBuf.eby = 0;
    return _peekBuf;
  }
  // 0~0.20 快速瞄过去，0.20~0.68 停留打量（带极轻眼神微扫），0.68~1.0 平滑收回归零
  let env;
  if (p < 0.20) {
    env = Math.sin((p / 0.20) * Math.PI * 0.5);
  } else if (p < 0.68) {
    env = 1;
  } else {
    env = Math.cos(((p - 0.68) / 0.32) * Math.PI * 0.5);
  }
  const d = peekGlance.dir;
  const scan = (p >= 0.20 && p < 0.68)
    ? Math.sin(((p - 0.20) / 0.48) * Math.PI * 2) * 0.12
    : 0;
  _peekBuf.ebx = d * 0.78 * env;
  _peekBuf.eby = (0.16 + scan) * env;
  _peekBuf.ax  = d * 11.5 * env;
  _peekBuf.az  = d * 4.2 * env;
  return _peekBuf;
}

/* ---- 字符级双参数真口型队列引擎（2026-11-26：零 TTS，ParamMouthOpenY + ParamMouthForm） ---- */
const LIP_MAX_QUEUE = 320;
const _LIP_OPEN_SET    = '啊哈呀哇嘛啦吧嚓嘎哒哪他她它大家aeAE';
const _LIP_ROUND_SET   = '唔嗯哼哦喔呜么无不都多走口头手有又ouOU';
const _LIP_SPREAD_SET  = '一以你里起机几西奇喜iI';
const _LIP_SHORT_PAUSE = '，、；：,;—-~· ';
const _LIP_LONG_PAUSE  = '。！？?!\n';
const _LIP_SKIP_SET    = '\r\t"\'“”‘’「」『』()（）[]【】《》<>';

// 预分配环形队列：60fps 全程零对象分配、零数组移位
const lipQueue = new Array(LIP_MAX_QUEUE);
for (let i = 0; i < LIP_MAX_QUEUE; i++) {
  lipQueue[i] = { dur: 0, openY: 0, formDelta: 0, tiltZ: 0, earKick: 0, hold: 0 };
}

const lipState = {
  head: 0,
  tail: 0,
  count: 0,
  elapsed: 0,
  firedPulse: false,
  lastKind: '',
  streamSeen: false,
  smoothOpen: 0,
  velOpen: 0,
  smoothForm: 0,
  velForm: 0,
};

const lipMicro = {
  tiltZ: 0,     // 遇 ？/? 轻度歪头脉冲（度），平滑衰减叠进 az
  browKick: 0,  // 遇 ！/! 极轻挑眉脉冲，平滑衰减叠进 ParamBrowLY/RY
};

const _lipOut = { active: false, openY: 0, formDelta: 0 };

function _lipHash(code, salt) {
  const x = Math.imul((code ^ salt) >>> 0, 2654435761) >>> 0;
  return (x % 1000) / 1000;
}

function _enqueueLip(dur, openY, formDelta, tiltZ, earKick, hold) {
  if (lipState.count >= LIP_MAX_QUEUE) return null;
  const f = lipQueue[lipState.tail];
  f.dur = dur;
  f.openY = openY;
  f.formDelta = formDelta;
  f.tiltZ = tiltZ;
  f.earKick = earKick;
  f.hold = hold;
  lipState.tail = (lipState.tail + 1) % LIP_MAX_QUEUE;
  lipState.count += 1;
  return f;
}

function _peekLastLip() {
  if (lipState.count <= 0) return null;
  return lipQueue[(lipState.tail - 1 + LIP_MAX_QUEUE) % LIP_MAX_QUEUE];
}

function resetLipQueue() {
  lipState.head = 0;
  lipState.tail = 0;
  lipState.count = 0;
  lipState.elapsed = 0;
  lipState.firedPulse = false;
  lipState.lastKind = '';
}

function pushLipChunk(text) {
  const s = String(text || '');
  if (!s) return;
  if (state.talking) lipState.streamSeen = true;

  for (let i = 0; i < s.length; i++) {
    if (lipState.count >= LIP_MAX_QUEUE) break;
    const ch = s[i];
    const code = ch.charCodeAt(0);

    // 跳过 UTF-16 代理对（emoji 等）与静音包装符号
    if (code >= 0xD800 && code <= 0xDFFF) continue;
    if (_LIP_SKIP_SET.includes(ch)) continue;

    // 连续省略号合并（…… 或 ASCII .. / ...）→ 抿嘴思考态
    if (ch === '…' || (ch === '.' && (s[i + 1] === '.' || lipState.lastKind === 'dot_ellipsis'))) {
      const isAsciiDot = (ch === '.');
      if (isAsciiDot) {
        while (i + 1 < s.length && s[i + 1] === '.') i++;
      } else {
        while (i + 1 < s.length && s[i + 1] === '…') i++;
      }
      if (lipState.lastKind === 'ellipsis' || lipState.lastKind === 'dot_ellipsis') {
        continue;
      }
      _enqueueLip(0.280, 0.03, -0.16, 0, 0, 1);
      lipState.lastKind = isAsciiDot ? 'dot_ellipsis' : 'ellipsis';
      continue;
    }

    // 句末闭嘴停顿 270ms；？/? 附轻度歪头脉冲，！/! 附极轻狐耳/挑眉脉冲
    if (_LIP_LONG_PAUSE.includes(ch) || ch === '.') {
      const tiltZ = (ch === '？' || ch === '?') ? 2.2 : 0;
      const earKick = (ch === '！' || ch === '!') ? 0.48 : 0;
      if (lipState.lastKind === 'long_pause') {
        const prev = _peekLastLip();
        if (prev) {
          if (tiltZ && !prev.tiltZ) prev.tiltZ = tiltZ;
          if (earKick) prev.earKick = Math.min(0.75, prev.earKick + earKick * 0.5);
        }
        continue;
      }
      _enqueueLip(0.270, 0, 0, tiltZ, earKick, 0);
      lipState.lastKind = 'long_pause';
      continue;
    }

    // 句中闭嘴换气 155ms（连续空格或破折号合并）
    if (_LIP_SHORT_PAUSE.includes(ch)) {
      if (lipState.lastKind === 'short_pause' || lipState.lastKind === 'long_pause') {
        continue;
      }
      _enqueueLip(0.155, 0, 0, 0, 0, 0);
      lipState.lastKind = 'short_pause';
      continue;
    }

    // 字符到双参数 Viseme 近似映射
    const h1 = _lipHash(code, 0x9E3779B9);
    const h2 = _lipHash(code, 0x85EBCA6B);

    if (_LIP_OPEN_SET.includes(ch)) {
      lipState.lastKind = 'syllable';
      _enqueueLip(0.105 + h2 * 0.015, 0.68 + h1 * 0.18, 0.20, 0, 0, 0);
    } else if (_LIP_ROUND_SET.includes(ch)) {
      lipState.lastKind = 'syllable';
      _enqueueLip(0.100 + h2 * 0.015, 0.22 + h1 * 0.14, -0.32, 0, 0, 0);
    } else if (_LIP_SPREAD_SET.includes(ch)) {
      lipState.lastKind = 'syllable';
      _enqueueLip(0.095 + h2 * 0.015, 0.30 + h1 * 0.14, 0.26, 0, 0, 0);
    } else if (
      (code >= 0x4E00 && code <= 0x9FFF) ||
      (code >= 0x3400 && code <= 0x4DBF) ||
      (code >= 0x3040 && code <= 0x30FF) ||
      (code >= 0xAC00 && code <= 0xD7AF) ||
      (code >= 0x41 && code <= 0x5A) ||
      (code >= 0x61 && code <= 0x7A) ||
      (code >= 0x30 && code <= 0x39)
    ) {
      lipState.lastKind = 'syllable';
      const openY = 0.34 + h1 * 0.30;      // 0.34 ~ 0.64 确定性起伏
      const formDelta = -0.10 + h2 * 0.26; // -0.10 ~ +0.16 确定性形变
      const dur = 0.095 + h1 * 0.025;      // 95 ~ 120ms/字
      _enqueueLip(dur, openY, formDelta, 0, 0, 0);
    }
  }
}

function lipSpeedScale(count, talking) {
  let s = 1.0;
  if (count > 14) {
    if (count <= 40) s = 1.0 + (count - 14) * (0.35 / 26);
    else if (count <= 100) s = 1.35 + (count - 40) * (0.50 / 60);
    else s = Math.min(2.2, 1.85 + (count - 100) * (0.35 / 100));
  }
  if (!talking && count > 12) {
    s = Math.min(2.4, s * 1.15);
  }
  return s;
}

/* 温和兜底节律（仅在旧 main.js 桥接模式只传 talking=true 未传 pushLipChunk 时启用） */
const talkCadence = { phase: 'speak', left: 0.7 };
function sampleFallbackMouth(now, dt) {
  talkCadence.left -= dt;
  if (talkCadence.left <= 0) {
    if (talkCadence.phase === 'speak') {
      talkCadence.phase = 'pause';
      talkCadence.left = 0.18 + Math.random() * 0.22;
    } else {
      talkCadence.phase = 'speak';
      talkCadence.left = 0.45 + Math.random() * 0.85;
    }
  }
  if (talkCadence.phase === 'pause') return 0.02;
  return 0.08 + 0.40 * Math.abs(Math.sin(now * 11.8) * 0.6 + Math.sin(now * 6.8) * 0.4);
}

function stepLipSync(now, dt) {
  const h = Math.min(Math.max(dt, 0.001), 0.04);

  // 标点微表情脉冲平滑衰减
  lipMicro.tiltZ *= Math.exp(-h * 3.8);
  if (Math.abs(lipMicro.tiltZ) < 0.01) lipMicro.tiltZ = 0;
  lipMicro.browKick *= Math.exp(-h * 5.0);
  if (Math.abs(lipMicro.browKick) < 0.005) lipMicro.browKick = 0;

  let targetOpen = 0;
  let targetForm = 0;
  let active = false;

  if (lipState.count > 0) {
    active = true;
    const speed = lipSpeedScale(lipState.count, state.talking);
    let stepDt = h * speed;

    while (lipState.count > 0) {
      const f = lipQueue[lipState.head];
      if (!lipState.firedPulse) {
        lipState.firedPulse = true;
        if (f.tiltZ !== 0) {
          lipMicro.tiltZ = clamp(lipMicro.tiltZ + f.tiltZ, -5, 5);
        }
        if (f.earKick !== 0) {
          springs.ear.v += f.earKick * 95;
          springs.ahoge.v += f.earKick * 125;
          lipMicro.browKick = clamp(lipMicro.browKick + f.earKick * 0.38, 0, 0.45);
        }
      }
      const rem = f.dur - lipState.elapsed;
      if (stepDt < rem) {
        lipState.elapsed += stepDt;
        const p = f.dur > 0 ? clamp(lipState.elapsed / f.dur, 0, 1) : 1;
        let env;
        if (f.hold > 0) {
          if (p < 0.15) env = p / 0.15;
          else if (p > 0.80) env = (1 - p) / 0.20;
          else env = 1;
        } else {
          env = Math.sin(Math.PI * p);
        }
        targetOpen = f.openY * env;
        targetForm = f.formDelta * env;
        break;
      } else {
        stepDt -= rem;
        lipState.head = (lipState.head + 1) % LIP_MAX_QUEUE;
        lipState.count -= 1;
        lipState.elapsed = 0;
        lipState.firedPulse = false;
      }
    }
    if (lipState.count === 0) {
      lipState.lastKind = '';
      targetOpen = 0;
      targetForm = 0;
    }
  } else if (state.talking) {
    active = true;
    if (!lipState.streamSeen) {
      targetOpen = sampleFallbackMouth(now, h);
      targetForm = Math.sin(now * 5.2) * 0.08;
    } else {
      targetOpen = 0;
      targetForm = 0;
    }
  }

  // 解析型二阶临界阻尼平滑（无条件稳定，零对象分配）
  const omegaO = 72;
  const eO = Math.exp(-omegaO * h);
  const dxO = lipState.smoothOpen - targetOpen;
  const cO = lipState.velOpen + omegaO * dxO;
  lipState.smoothOpen = clamp(targetOpen + (dxO + cO * h) * eO, 0, 1);
  lipState.velOpen = (lipState.velOpen - omegaO * cO * h) * eO;

  const omegaF = 58;
  const eF = Math.exp(-omegaF * h);
  const dxF = lipState.smoothForm - targetForm;
  const cF = lipState.velForm + omegaF * dxF;
  lipState.smoothForm = clamp(targetForm + (dxF + cF * h) * eF, -1, 1);
  lipState.velForm = (lipState.velForm - omegaF * cF * h) * eF;

  if (!active && Math.abs(lipState.smoothOpen) < 0.002) {
    lipState.smoothOpen = 0;
    lipState.velOpen = 0;
  }
  if (!active && Math.abs(lipState.smoothForm) < 0.002) {
    lipState.smoothForm = 0;
    lipState.velForm = 0;
  }

  _lipOut.active = active;
  _lipOut.openY = lipState.smoothOpen;
  _lipOut.formDelta = lipState.smoothForm;
  return _lipOut;
}

/* 眨眼状态机（自控，睡眠时可直接闭住） */
const blink = { next: 2 + Math.random() * 4, t: -1, dur: 0.16 };

/* 头发摇摆状态机（2026-11-13 修正：直接驱动头发，不摇头）
 * 上一版通过给 ParamAngleZ 打脉冲去带动 physics3 的头发，结果整颗头在摇
 * ——那是摇头不是摇头发。本版关闭物理引擎，自己给
 *   ParamHairFront / ParamHairSide / ParamHairBack / Param(耳朵) / Param2(呆毛)
 * 写值：随机间隔 3~8s 触发一轮波浪，各层相位错开（前发领先、后发滞后），
 * 头保持不动。另外稳态叠加一层「随头部角度滞后偏移」(hairBase) 补回
 * 原本由物理提供的立体感。 */
const hairSwing = {
  next: 3 + Math.random() * 5,   // 距下次触发（秒）
  t: -1,                         // 触发进度（-1=空闲）
  dur: 2.2,                      // 单次波浪时长（秒）
  amp: 0.85,                     // 摆动幅度（前发 [-1,1] 量程）
};

const _hairBuf = {
  ParamHairFront: 0, ParamHairSide: 0, ParamHairBack: 0, Param: 0, Param2: 0,
};

function hairPose(dt) {
  /* 返回本轮各头发参数的叠加值（复用对象零 GC）；无摆动时返回 null。
     注意量程不同：HairFront/Side/Back 是 [-1,1]；
     Param(耳朵)/Param2(呆毛) 是 [-30,30]，所以乘数放大。 */
  hairSwing.next -= dt;
  if (hairSwing.next <= 0 && hairSwing.t < 0) {
    hairSwing.t = 0;
    hairSwing.next = 3 + Math.random() * 5;
    hairSwing.amp = 0.72 + Math.random() * 0.22;
  }
  if (hairSwing.t < 0) return null;
  hairSwing.t += dt;
  const p = hairSwing.t / hairSwing.dur;
  if (p >= 1) { hairSwing.t = -1; return null; }
  const env = Math.sin(Math.PI * p);            // 起-落包络，两端归零
  const w = (ph) => Math.sin((p * 2 - ph) * Math.PI * 2) * env;
  _hairBuf.ParamHairFront = hairSwing.amp * w(0);
  _hairBuf.ParamHairSide  = hairSwing.amp * 0.90 * w(0.10);
  _hairBuf.ParamHairBack  = hairSwing.amp * 0.75 * w(0.22);
  _hairBuf.Param          = hairSwing.amp * 7  * w(0.06);   // 耳朵 [-30,30]
  _hairBuf.Param2         = hairSwing.amp * 12 * w(-0.05);  // 呆毛 [-30,30]
  return _hairBuf;
}

function setP(id, v) {
  if (!model) return;
  try { model.internalModel.coreModel.setParameterValueById(id, v); } catch (e) {}
}

/* 离屏渲染测人物真实包围盒 + 构建 128x128 膨胀透明命中掩码（零 GPU 轮询开销） */
const _MEAS_S0 = 0.1, _MEAS_BW = 1024, _MEAS_BH = 1024, _HIT_N = 128;
let _meas = null;
let _hitMask = null;
function measureRender() {
  if (_meas) return _meas;
  if (!model) return null;
  let rt = null;
  const oldS = model.scale.x, oldSY = model.scale.y, oldX = model.x, oldY = model.y;
  try {
    const S0 = _MEAS_S0, BW = _MEAS_BW, BH = _MEAS_BH;
    rt = PIXI.RenderTexture.create({ width: BW, height: BH });
    model.scale.set(S0);
    model.x = BW / 2;
    model.y = BH / 2;
    app.renderer.render(model, { renderTexture: rt });
    const px = app.renderer.extract.pixels(rt);
    const rawMask = new Uint8Array(_HIT_N * _HIT_N);
    const cell = BW / _HIT_N;
    let minX = BW, maxX = -1, minY = BH, maxY = -1;
    for (let y = 0; y < BH; y++) {
      const hy = (y / cell) | 0;
      for (let x = 0; x < BW; x++) {
        if (px[(y * BW + x) * 4 + 3] > 10) {
          if (x < minX) minX = x;
          if (x > maxX) maxX = x;
          if (y < minY) minY = y;
          if (y > maxY) maxY = y;
          rawMask[hy * _HIT_N + ((x / cell) | 0)] = 1;
        }
      }
    }
    // 1 格膨胀（约 4px 缓冲，方便抓发丝/狐耳，不误穿透）
    const mask = new Uint8Array(_HIT_N * _HIT_N);
    for (let y = 0; y < _HIT_N; y++) {
      for (let x = 0; x < _HIT_N; x++) {
        if (!rawMask[y * _HIT_N + x]) continue;
        for (let dy = -1; dy <= 1; dy++) {
          const ny = y + dy;
          if (ny < 0 || ny >= _HIT_N) continue;
          for (let dx = -1; dx <= 1; dx++) {
            const nx = x + dx;
            if (nx >= 0 && nx < _HIT_N) mask[ny * _HIT_N + nx] = 1;
          }
        }
      }
    }
    _hitMask = mask;
    if (maxX < 0) return null;
    _meas = {
      x: (minX - BW / 2) / S0,
      y: (minY - BH / 2) / S0,
      w: (maxX - minX) / S0,
      h: (maxY - minY) / S0,
    };
    return _meas;
  } catch (e) {
    return null;
  } finally {
    try {
      model.scale.set(oldS, oldSY);
      model.x = oldX;
      model.y = oldY;
    } catch (_e) {}
    if (rt) {
      try { rt.destroy(true); } catch (_e) {}
    }
  }
}

function clientToModelLocal(cx, cy) {
  if (!model || !model.scale.x) return null;
  return {
    lx: (cx - model.x) / model.scale.x,
    ly: (cy - model.y) / model.scale.y,
  };
}

function isOpaqueAt(cx, cy) {
  if (!_hitMask) return true;
  const pt = clientToModelLocal(cx, cy);
  if (!pt) return true;
  // 轻量包围盒粗筛：落在模型真实包围盒之外直接判定透明
  if (_meas) {
    const pad = 40;
    if (pt.lx < _meas.x - pad || pt.lx > _meas.x + _meas.w + pad ||
        pt.ly < _meas.y - pad || pt.ly > _meas.y + _meas.h + pad) {
      return false;
    }
  }
  const rx = pt.lx * _MEAS_S0 + _MEAS_BW / 2;
  const ry = pt.ly * _MEAS_S0 + _MEAS_BH / 2;
  const hx = Math.floor(rx / (_MEAS_BW / _HIT_N));
  const hy = Math.floor(ry / (_MEAS_BH / _HIT_N));
  if (hx < 0 || hx >= _HIT_N || hy < 0 || hy >= _HIT_N) return false;
  return _hitMask[hy * _HIT_N + hx] === 1;
}

function isHeadZoneAt(cx, cy) {
  if (!_meas || !isOpaqueAt(cx, cy)) return false;
  const pt = clientToModelLocal(cx, cy);
  if (!pt) return false;
  const inY = pt.ly >= _meas.y && pt.ly <= _meas.y + _meas.h * 0.27;
  const inX = Math.abs(pt.lx - (_meas.x + _meas.w / 2)) <= _meas.w * 0.42;
  return inY && inX;
}

function isOverInteractiveUI(cx, cy) {
  const bar = document.getElementById('inputbar');
  if (bar && bar.classList.contains('open')) return true;
  const zone = document.getElementById('hotzone');
  if (zone && zone.style.display !== 'none') {
    const r = zone.getBoundingClientRect();
    if (cx >= r.left && cx <= r.right && cy >= r.top && cy <= r.bottom) return true;
  }
  return false;
}

let _lastPassX = null, _lastPassY = null, _lastPassInside = null, _lastIgnoreMouse = null;
function setHostIgnoreMouse(ignore) {
  const next = !!ignore;
  if (next === _lastIgnoreMouse) return;
  _lastIgnoreMouse = next;
  try { window.__host.setIgnoreMouse(next); } catch (_e) {}
}

function updateMousePassThrough(cx, cy, inside) {
  if (!window.__host || !window.__host.setIgnoreMouse) return;
  if (dragging) { setHostIgnoreMouse(false); return; }
  const bar = document.getElementById('inputbar');
  if (bar && bar.classList.contains('open')) {
    setHostIgnoreMouse(false);
    return;
  }
  if (!inside) {
    _lastPassInside = false;
    setHostIgnoreMouse(false);
    return;
  }
  // 光标未移动且状态未变时跳过重复命中采样
  if (_lastPassInside === true && cx === _lastPassX && cy === _lastPassY && _lastIgnoreMouse !== null) {
    return;
  }
  _lastPassX = cx;
  _lastPassY = cy;
  _lastPassInside = true;
  const hit = isOverInteractiveUI(cx, cy) || isOpaqueAt(cx, cy);
  setHostIgnoreMouse(!hit);
}

if (hasGlobalCursor) {
  window.__host.onCursor((c) => {
    updateMousePassThrough(c.x, c.y, c.inside);
    if (state.sleeping || c.idleMs > 9000) {
      mouse.tx = 0; mouse.ty = 0;
      return;
    }
    if (c.inside) {
      mouse.tx = clamp((c.x / Math.max(c.w, 1)) * 2 - 1, -1, 1);
      mouse.ty = clamp((c.y / Math.max(c.h, 1)) * 2 - 1, -1, 1);
    } else {
      // 窗口外：28% 幅度轻余光跟随（平时在旁边写代码她也会微微看过来）
      const dx = (c.x - c.w / 2) / Math.max(c.w * 1.4, 520);
      const dy = (c.y - c.h / 2) / Math.max(c.h * 1.4, 560);
      mouse.tx = clamp(dx, -1, 1) * 0.28;
      mouse.ty = clamp(dy, -1, 1) * 0.24;
    }
  });
}

function layout() {
  if (!model) return;
  const w = app.renderer.width, h = app.renderer.height;
  if (w < 20 || h < 20) return;
  const box = measureRender();
  if (!box) return;
  if (EMBEDDED) {
    const s = Math.min(
      (w * CROP.widthRatio) / box.w,
      (h * (1 - CROP.topPad)) / (box.h * CROP.bottomAnchor)
    );
    model.scale.set(s);
    model.x = w / 2 - (box.x + box.w / 2) * s;
    model.y = h - (box.y + box.h * CROP.bottomAnchor) * s;
  } else {
    const s = (w * CROP.widthRatio) / box.w;
    model.scale.set(s);
    model.x = w / 2 - (box.x + box.w / 2) * s;
    model.y = h * CROP.topPad - box.y * s;
  }
}

/* 10 档微表情静态目标表（零每帧分配；2026-11-26：引入狐耳、呆毛、眉毛参数） */
const _EMO_TARGETS = {
  calm:       { eyeOpen: 1,    mouthForm: 0,     mouthOpen: 0,    cheek: 0,    ear: 0,   ahoge: 0 },
  happy:      { eyeOpen: 0,    mouthForm: 1,     mouthOpen: 0.38, cheek: 0.55, angleY: 4,   ear: 9,   ahoge: 8,
                browLY: 0.35,  browRY: 0.35,  browLAngle: 0.2,  browRAngle: 0.2 },
  touched:    { eyeOpen: 0.45, mouthForm: 0.65,  mouthOpen: 0.16, cheek: 0.50, angleY: 2,   angleZ: 3,  ear: 5,  ahoge: 4,
                browLY: 0.2,   browRY: 0.2,   browLAngle: -0.25, browRAngle: -0.25 },
  shy:        { eyeOpen: 0.35, mouthForm: 0.5,   mouthOpen: 0.22, cheek: 1,    angleY: -6,  eyeBallY: 0.3, ear: -11, ahoge: -7,
                browLY: -0.15, browRY: -0.15, browLAngle: -0.35, browRAngle: -0.35 },
  angry:      { eyeOpen: 1,    mouthForm: -1,    mouthOpen: 0.45, angleY: -8,  angleZ: -4,  ear: -7,  ahoge: -4,
                browLY: -0.55, browRY: -0.55, browLAngle: -0.75, browRAngle: -0.75, browLForm: -0.6, browRForm: -0.6 },
  speechless: { eyeOpen: 0.56, mouthForm: -0.35, mouthOpen: 0.10, angleY: -3,  angleZ: -2,  eyeBallY: 0.18, ear: -5, ahoge: -3,
                browLY: -0.25, browRY: -0.25 },
  sad:        { eyeOpen: 0.85, mouthForm: -0.8,  mouthOpen: 0.18, angleY: -11, ear: -13,    ahoge: -9,
                browLY: -0.45, browRY: -0.45, browLAngle: -0.55, browRAngle: -0.55 },
  curious:    { eyeOpen: 1,    mouthForm: 0.15,  mouthOpen: 0.14, angleY: 3,   angleZ: 7.5, ear: 7,   ahoge: 11,
                browLY: 0.45,  browRY: -0.18, browLAngle: 0.25, browRAngle: -0.15 },
  surprised:  { eyeOpen: 1,    mouthForm: 0,     mouthOpen: 0.38, angleY: 5,   ear: 13,     ahoge: 15,
                browLY: 0.75,  browRY: 0.75,  browLAngle: 0.2,  browRAngle: 0.2 },
  sleepy:     { eyeOpen: 0.42, mouthForm: 0,     mouthOpen: 0.42, angleY: -6,  angleZ: 5,   ear: -9,  ahoge: -6,
                browLY: -0.2,  browRY: -0.2 },
};
function emotionTargets(emo) {
  return _EMO_TARGETS[emo] || _EMO_TARGETS.calm;
}

const _emoBuf = {
  eyeOpen: 1, mouthForm: 0, mouthOpen: 0, cheek: 0, angleY: 0, angleZ: 0,
  eyeBallY: 0, ear: 0, ahoge: 0, browLY: 0, browRY: 0, browLAngle: 0,
  browRAngle: 0, browLForm: 0, browRForm: 0,
};

const smooth = {};
function lerpTo(id, v, k = 0.15) {
  smooth[id] = (smooth[id] === undefined) ? v : smooth[id] + (v - smooth[id]) * k;
  return smooth[id];
}

function tick() {
  if (!model) return;
  const now = performance.now() / 1000;
  const dt = app.ticker.deltaMS / 1000;

  mouse.x += (mouse.tx - mouse.x) * 0.10;
  mouse.y += (mouse.ty - mouse.y) * 0.10;

  const idleZ = Math.sin(now * 0.55) * 2.2;          // 闲置歪头微晃
  const rawEmo = emotionTargets(state.emotion);
  // 强表情自然回落（2026-11-26）：说完话 12s 后眼睛睁开恢复眨眼，
  // 其余微表情在 12~28s 内缓慢松弛回平静，避免闭眼笑一直挂在桌面
  if ((state.talking || lipState.count > 0) && state.emotion !== 'calm') {
    state.emoSetAt = now;
  }
  let emoScale = 1.0;
  let relaxedEyes = false;
  if (state.emotion !== 'calm' && state.emotion !== 'sleepy' && state.emoSetAt > 0) {
    const age = now - state.emoSetAt;
    if (age > 12) {
      relaxedEyes = true;                            // 恢复自然眨眼
      emoScale = clamp(1 - (age - 12) / 16, 0, 1);
    }
  }
  const emo = _emoBuf;
  emo.eyeOpen    = relaxedEyes ? 1 : (rawEmo.eyeOpen !== undefined ? rawEmo.eyeOpen : 1);
  emo.mouthForm  = (rawEmo.mouthForm  || 0) * emoScale;
  emo.mouthOpen  = (rawEmo.mouthOpen  || 0) * emoScale;
  emo.cheek      = (rawEmo.cheek      || 0) * emoScale;
  emo.angleY     = (rawEmo.angleY     || 0) * emoScale;
  emo.angleZ     = (rawEmo.angleZ     || 0) * emoScale;
  emo.eyeBallY   = (rawEmo.eyeBallY   || 0) * emoScale;
  emo.ear        = (rawEmo.ear        || 0) * emoScale;
  emo.ahoge      = (rawEmo.ahoge      || 0) * emoScale;
  emo.browLY     = (rawEmo.browLY     || 0) * emoScale;
  emo.browRY     = (rawEmo.browRY     || 0) * emoScale;
  emo.browLAngle = (rawEmo.browLAngle || 0) * emoScale;
  emo.browRAngle = (rawEmo.browRAngle || 0) * emoScale;
  emo.browLForm  = (rawEmo.browLForm  || 0) * emoScale;
  emo.browRForm  = (rawEmo.browRForm  || 0) * emoScale;

  // 摸头顶狐耳临时微反应叠加（平滑淡出）
  if (now < patReact.until) {
    const k = clamp((patReact.until - now) / 0.8, 0, 1);
    if (patReact.mode === 'shy') {
      emo.cheek = Math.max(emo.cheek, 0.72 * k);
      emo.angleZ += 5.5 * k;
      emo.angleY -= 4 * k;
      emo.mouthForm = Math.max(emo.mouthForm, 0.35 * k);
      emo.eyeOpen = Math.min(emo.eyeOpen, 1 - 0.45 * k);
    } else if (patReact.mode === 'grumpy') {
      emo.angleZ -= 5 * k;
      emo.ear -= 10 * k;
      emo.browLY -= 0.35 * k;
      emo.browRY -= 0.35 * k;
    } else if (patReact.mode === 'sleepy') {
      emo.angleZ += 4 * k;
    }
  }

  const hair = hairPose(dt);                        // 头发波浪（直接驱动，不摇头）
  const imp = sampleEarImpulse(dt);                 // 狐耳/呆毛瞬态抖动脉冲
  const lip = stepLipSync(now, dt);                 // 字符级双参数真口型 + 标点微表情脉冲
  const pg = samplePeekGlance(dt);                  // 窥屏斜瞄微动画

  const ax = lerpTo('ax', clamp(mouse.x * 24 + pg.ax, -30, 30));
  const ay = lerpTo('ay', clamp(-mouse.y * 16 + emo.angleY, -30, 30));
  const az = lerpTo('az', clamp(mouse.x * 6 + idleZ + emo.angleZ + lipMicro.tiltZ + pg.az, -30, 30));
  setP('ParamAngleX', ax);
  setP('ParamAngleY', ay);
  setP('ParamAngleZ', az);
  setP('ParamEyeBallX', lerpTo('ebx', clamp(mouse.x * 0.92 + pg.ebx, -1, 1)));
  setP('ParamEyeBallY', lerpTo('eby', clamp(-mouse.y * 0.8 + emo.eyeBallY + pg.eby, -1, 1)));
  setP('ParamBodyAngleX', lerpTo('bx', mouse.x * 7, 0.05));
  setP('ParamBodyAngleY', 0);
  setP('ParamBodyAngleZ', 0);
  setP('ParamBreath', 0.5 + 0.5 * Math.sin(now * 2 * Math.PI / 4.2));

  // 眉毛参数（若模型未绑变形，setP 静默无副作用；叠加 ！/! 极轻挑眉微脉冲）
  setP('ParamBrowLY', lerpTo('bly', clamp(emo.browLY + lipMicro.browKick, -1, 1), 0.12));
  setP('ParamBrowRY', lerpTo('bry', clamp(emo.browRY + lipMicro.browKick, -1, 1), 0.12));
  setP('ParamBrowLAngle', lerpTo('bla', emo.browLAngle, 0.10));
  setP('ParamBrowRAngle', lerpTo('bra', emo.browRAngle, 0.10));
  setP('ParamBrowLForm', lerpTo('blf', emo.browLForm, 0.10));
  setP('ParamBrowRForm', lerpTo('brf', emo.browRForm, 0.10));

  /* 头发/狐耳/呆毛：二阶弹簧阻尼（头部角速度惯性甩动 + 情绪偏置 + 微风波浪） */
  const hdt = Math.min(Math.max(dt, 0.001), 0.04);
  if (!_prevHead.init) { _prevHead.ax = ax; _prevHead.az = az; _prevHead.init = true; }
  const velAx = clamp((ax - _prevHead.ax) / hdt, -180, 180);
  const velAz = clamp((az - _prevHead.az) / hdt, -120, 120);
  _prevHead.ax = ax;
  _prevHead.az = az;

  const axN = ax / 30;
  const azN = az / 30;
  const hfT = -axN * 0.45 + (hair ? hair.ParamHairFront * 0.65 : 0);
  const hsT = -axN * 0.50 + (hair ? hair.ParamHairSide  * 0.65 : 0);
  const hbT = -axN * 0.38 + (hair ? hair.ParamHairBack  * 0.65 : 0);
  const earT   = -axN * 4 - azN * 8  + emo.ear   + (hair ? hair.Param  * 0.6 : 0) + imp.ear * 0.35;
  const ahogeT = -axN * 7 - azN * 10 + emo.ahoge + (hair ? hair.Param2 * 0.6 : 0) + imp.ahoge * 0.35;

  setP('ParamHairFront', stepSpring(springs.hairFront, hfT, hdt, -velAx * 0.055));
  setP('ParamHairSide',  stepSpring(springs.hairSide,  hsT, hdt, -velAx * 0.070));
  setP('ParamHairBack',  stepSpring(springs.hairBack,  hbT, hdt, -velAx * 0.050));
  setP('Param',          stepSpring(springs.ear,       earT,   hdt, -velAx * 0.55 - velAz * 0.90));
  setP('Param2',         stepSpring(springs.ahoge,     ahogeT, hdt, -velAx * 0.95 - velAz * 1.25));

  // 嘴型形变：情绪基准 + 字符级口型形变叠加，严格限幅 [-1, 1] 保留开心月牙嘴/生气撇嘴
  const baseForm = lerpTo('mf', emo.mouthForm, 0.08);
  setP('ParamMouthForm', clamp(baseForm + lip.formDelta, -1, 1));
  setP('ParamCheek', lerpTo('ck', emo.cheek, 0.08));

  /* 眼睛：睡眠闭眼；情绪要求闭/半闭则缓动到目标；其余走自控眨眼 */
  let eyeOpen;
  const eyeTarget = emo.eyeOpen;
  if (state.sleeping) {
    eyeOpen = 0;
  } else if (eyeTarget < 0.95) {
    eyeOpen = lerpTo('eo', eyeTarget, 0.10);
  } else {
    blink.next -= dt;
    if (blink.next <= 0 && blink.t < 0) { blink.t = 0; blink.next = 2.2 + Math.random() * 4.5; }
    if (blink.t >= 0) {
      blink.t += dt;
      const p = blink.t / blink.dur;                  // 0→1 闭→睁
      eyeOpen = (p < 0.5) ? (1 - p * 2) : ((p - 0.5) * 2);
      if (blink.t >= blink.dur) { blink.t = -1; eyeOpen = 1; }
    } else {
      eyeOpen = 1;
    }
  }
  setP('ParamEyeLOpen', eyeOpen);
  setP('ParamEyeROpen', eyeOpen);

  /* 嘴开合：字符级口型队列优先；队列耗尽且 talking=false 时平滑合拢回 emo.mouthOpen */
  const baseOpen = emo.mouthOpen;
  if (lip.active) {
    const outOpen = clamp(lip.openY, 0, 1);
    smooth.mo = outOpen;
    setP('ParamMouthOpenY', outOpen);
  } else {
    setP('ParamMouthOpenY', lerpTo('mo', baseOpen, 0.15));
  }
}

async function boot() {
  try {
    model = await PIXI.live2d.Live2DModel.from('model/kawakaze.model3.json', {
      autoInteract: false,
    });
    /* 关掉内置眨眼/呼吸/物理：全部由上面的逻辑接管。
       physics 必须关：它每帧把 ParamHairFront/Side/Back、Param、Param2
       当输出覆盖掉，程序再写也没用。关掉后头发改由 tick() 直接驱动。 */
    try { model.internalModel.eyeBlink = undefined; } catch (e) {}
    try { model.internalModel.breath = undefined; } catch (e) {}
    try { model.internalModel.physics = null; } catch (e) {}
    app.stage.addChild(model);
    layout();
    /* resize 防抖：拖动/系统抖动时窗口尺寸可能连续变化，逐帧重排
       会闪；收集到稳定尺寸（150ms 不变）才重新布局 */
    let rz = null;
    window.addEventListener('resize', () => {
      clearTimeout(rz);
      rz = setTimeout(layout, 150);
    });
    app.ticker.add(tick);
    window.__ready = true;
    if (!EMBEDDED) {
      initChatUI();          // 独立桌宠模式：挂载黑泡/热区/输入条
    } else if (window.parent && window.parent !== window) {
      try {
        window.parent.postMessage({ type: 'stage_ready' }, location.origin);
      } catch (_e) {}
    }
  } catch (e) {
    document.title = 'ERR ' + e;
  }
}

/* ---- 对外接口（供江风本体调用 / 调试） ---- */
window.triggerPeekGlance = triggerPeekGlance;
window.setEmotion = (name) => {
  const next = name || 'calm';
  const changed = next !== state.emotion;
  state.emotion = next;
  state.emoSetAt = performance.now() / 1000;
  if (changed && (next === 'happy' || next === 'surprised' || next === 'curious')) {
    triggerEarImpulse(next === 'surprised' ? 1.25 : 0.95, 0.8);
  }
};
window.setTalking = (on) => {
  const next = !!on;
  const wasTalking = state.talking;
  state.talking = next;
  if (next) {
    state.emoSetAt = performance.now() / 1000;
    if (!wasTalking) {
      lipState.streamSeen = false;
      resetLipQueue();   // 进入新一轮说话时清掉旧气泡口型
    }
  }
};
window.resetLip = () => {
  resetLipQueue();
};
window.pushLipChunk = (text) => {
  pushLipChunk(text);
};
window.setSleeping = (on) => { state.sleeping = !!on; };

/* ---- 聊天控件（2026-11-15）：黑气泡 / 红热区 / 蓝输入条 ----
 * 需求原型（用户草图）：黑色=她的对话泡；红=透明热区，点击展开
 * 蓝色输入条直接打字；对话同步主窗口与黑泡。
 * 交互阻尼：热区/输入条上的 mousedown 与 wheel 不再触发拖动/缩放。 */
let _bubbleTimer = null;     // 黑泡淡出定时器
let _lastMsgSeq = 0;         // 消息去重（state 顶层 seq 涨≠新消息）

function initChatUI() {
  const wrap = document.createElement('div');
  wrap.innerHTML =
    '<div id="bubble"><div id="bubble-body"></div></div>' +
    '<div id="hotzone" title="点这里说话"></div>' +
    '<div id="inputbar">' +
    '  <input id="chatinput" type="text" maxlength="400" ' +
    '         placeholder="和她说点什么…">' +
    '  <button id="chatsend" title="发送">➤</button>' +
    '</div>';
  document.body.appendChild(wrap);
  const bar = document.getElementById('inputbar');
  const input = document.getElementById('chatinput');
  const zone = document.getElementById('hotzone');

  // 热区/输入条：阻止拖动与滚轮缩放（只在人物区域保留）
  [zone, bar].forEach((el) => {
    el.addEventListener('mousedown', (e) => e.stopPropagation());
    el.addEventListener('wheel', (e) => e.stopPropagation(),
                        { passive: true });
  });

  function openBar() {
    setHostIgnoreMouse(false);
    bar.classList.add('open');
    zone.style.display = 'none';
    setTimeout(() => input.focus(), 30);
  }
  function closeBar() {
    bar.classList.remove('open');
    zone.style.display = '';
    input.value = '';
    input.blur();
  }
  function send() {
    const text = input.value.trim();
    if (!text) { closeBar(); return; }
    try {
      if (window.__host && window.__host.chatSend) {
        window.__host.chatSend(text);   // main.js → bridge/input.json
      }
    } catch (e) {}
    closeBar();
  }
  zone.addEventListener('click', openBar);
  document.getElementById('chatsend').addEventListener('click', send);
  input.addEventListener('keydown', (e) => {
    if (e.isComposing || e.keyCode === 229) return;
    if (e.key === 'Enter') send();
    else if (e.key === 'Escape') closeBar();
  });
}

/* 宿主推送新消息气泡：
 * secs 来自 Python 侧 config [pet2] bubble_secs（默认 12）。
 * skipLip 为 true 时（流式对话已逐 chunk 推过口型）仅弹气泡不重复演第二遍。 */
window.onPetMsg = (text, msgSeq, secs, skipLip) => {
  if (!text || msgSeq <= _lastMsgSeq) return;   // 去重
  _lastMsgSeq = msgSeq;
  const b = document.getElementById('bubble');
  const body = document.getElementById('bubble-body') || b;
  if (!b) return;
  body.textContent = text;
  b.classList.add('show');
  body.scrollTop = 0;
  if (!skipLip && !state.talking) {
    window.resetLip();
    window.pushLipChunk(text);
  }
  if (_bubbleTimer) clearTimeout(_bubbleTimer);
  _bubbleTimer = setTimeout(() => b.classList.remove('show'),
                            Math.max(3, (secs || 12)) * 1000);
};

/* ---- 结构化宿主指令分发（Wave 5 #13） ---- */
const _ALLOWED_HOST_CMDS = new Set([
  'setEmotion', 'setTalking', 'resetLip', 'pushLipChunk', 'setSleeping',
  'triggerPeekGlance', 'onPetMsg', 'clearUnreadFold', 'showProp', 'hideProp',
]);
if (!EMBEDDED && window.__host && window.__host.onHostCmd) {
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

/* ---- 嵌入舞台宿主桥（仅 ?embedded=1 时接收父窗 chat.js 实时指令 + 省电暂停） ---- */
if (EMBEDDED) {
  window.addEventListener('message', (ev) => {
    if (ev.origin !== location.origin) return;
    const msg = ev.data;
    if (!msg || typeof msg !== 'object') return;
    if (msg.type === 'state') {
      if (msg.emotion) window.setEmotion(msg.emotion);
      if (typeof msg.talking === 'boolean') window.setTalking(msg.talking);
      if (typeof msg.sleeping === 'boolean') window.setSleeping(msg.sleeping);
    } else if (msg.type === 'lip_reset') {
      window.resetLip();
    } else if (msg.type === 'lip_chunk') {
      if (msg.text) window.pushLipChunk(msg.text);
    } else if (msg.type === 'peek_glance') {
      triggerPeekGlance(msg.dir);
    } else if (msg.type === 'cursor') {
      if (state.sleeping) {
        mouse.tx = 0; mouse.ty = 0;
      } else {
        mouse.tx = clamp(Number(msg.nx) || 0, -1, 1);
        mouse.ty = clamp(Number(msg.ny) || 0, -1, 1);
      }
    } else if (msg.type === 'pause') {
      if (msg.paused) {
        app.ticker.stop();
      } else {
        app.ticker.start();
        layout();
      }
    } else if (msg.type === 'relayout') {
      layout();
    }
  });
}

boot().catch((e) => { document.title = 'ERR ' + e; });