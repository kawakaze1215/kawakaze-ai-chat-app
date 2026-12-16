(() => {
  'use strict';

  const MODEL_URL = 'model_inp/kawakaze_r4.inp';
  const URL_QS = new URLSearchParams(window.location.search);
  const EMBEDDED = URL_QS.get('embedded') === '1';

  const canvas = document.getElementById('stage-canvas');
  let gl = null;
  let camLoc = null;
  let cutLoc = null;
  let opacLoc = null;
  let attrPos = -1;
  let attrUv = -1;

  let model = null;
  let joints = [];
  let partNodes = [];
  let parentMap = new Map();
  let paramIdx = new Map();
  let jointBinds = new Map();
  let parts = [];
  let vals = [];
  let jMat = new Map();

  let rafId = 0;
  let paused = false;
  let stageReady = false;
  let relayoutTimer = null;
  let lastFrameMs = 0;

  // 当前布局与相机状态（无畸变等比自适应容器）
  const layout = {
    cssW: 300,
    cssH: 480,
    scale: 0.5,
    camX: 0,
    camY: 0,
    scaleX: 0.0033,
    scaleY: 0.002,
  };

  // 与 chat.js / app.js 严格对齐的状态机
  const state = {
    emotion: 'calm',
    talking: false,
    sleeping: false,
    emotionAt: 0,
  };

  let curLookX = 0;
  let curLookY = 0;
  let curEyeX = 0;
  let curEyeY = 0;
  let ptrX = 0;
  let ptrY = 0;
  let ptrAt = 0;
  const CUR_TIMEOUT = 1600;

  let nextBlinkAt = performance.now() + 2600;
  let blinkPhase = 0; // 0: 睁眼, 1: 闭合中, 2: 睁开中
  let blinkProg = 0;

  // 字符级 5 态 Viseme 真口型队列引擎（A 开口 / I 展唇 / U 嘟圆 / E 半展 / O 圆口）
  const LIP_MAX_QUEUE = 320;
  const LIP_OPEN_A      = '啊哈呀哇嘛啦吧嚓嘎哒哪他她它大家那啥把打拿怕发白来在海爱买快太开aeAE';
  const LIP_SPREAD_I    = '一以你里起机几西奇喜吃是时这知只字自七气给黑没谁美飞北每iI';
  const LIP_SPREAD_E    = '的了呢么得可哥河和喝车热这社恶色特客测乐饿eE';
  const LIP_ROUND_O     = '哦喔我多说做错坐过火活国果好早草老少高靠跑觉小笑要oO';
  const LIP_ROUND_U     = '唔嗯哼呜无不都走口头手有又去住出书木路绿女雨鱼去许句uU';
  const LIP_SHORT_PAUSE = '，、；：,;—-~· ';
  const LIP_LONG_PAUSE  = '。！？?!\n';
  const LIP_SKIP_SET    = '\r\t"\'“”‘’「」『』()（）[]【】《》<>';

  const lipQueue = new Array(LIP_MAX_QUEUE);
  for (let i = 0; i < LIP_MAX_QUEUE; i++) {
    lipQueue[i] = { dur: 0, openY: 0, formDelta: 0, sx: 1, sy: 1, tiltZ: 0, earKick: 0, hold: 0 };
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
    smoothSX: 1,
    velSX: 0,
    smoothSY: 1,
    velSY: 0,
  };
  const lipMicro = { tiltZ: 0, browKick: 0 };
  const talkCadence = { phase: 'speak', left: 0.7 };
  let curMouthOpen = 0;
  let curMouthForm = 0;
  let curMouthScaleX = 1;
  let curMouthScaleY = 1;

  // 情绪平滑参数当前值
  const emoCur = {
    headZ: 0,
    headX: 0,
    headY: 0,
    eyeL: 1,
    eyeR: 1,
    browLY: 0,
    browRY: 0,
    browLAngle: 0,
    browRAngle: 0,
    browLForm: 0,
    browRForm: 0,
    cheek: 0,
    mouthForm: 0,
    mouthSurp: 0,
    earL: 0.04,
    earR: 0.04,
  };

  // 摸头互动反馈（对齐 app.js：shy / grumpy / sleepy 三档模式）
  let patAt = 0;
  let patDur = 2.4;
  let patMode = 'shy';
  let patCooldown = 0;
  let ptrDown = null;
  let headHover = false;

  // 瞥视 / 侧瞄反馈（对齐 peek_glance）
  let glanceDir = 0;
  let glanceAt = -1;

  // 偶发温和挥手 + 三帧翻腕动作（用于 happy 等积极情绪切入，结束后精确归零）
  let waveAnim = null;
  let lastWaveTriggerAt = 0;

  // 物理弹簧（适配 .inp 的 [-1, 1] 参数区间）
  const springs = {
    hairFrontCenter: { x: 0, v: 0 },
    hairFrontL: { x: 0, v: 0 },
    hairFrontR: { x: 0, v: 0 },
    hairSideL: { x: 0, v: 0 },
    hairSideR: { x: 0, v: 0 },
    ahoge: { x: 0, v: 0 },
    hairBack: { x: 0, v: 0 },
    tail: { x: 0, v: 0 },
    skirt: { x: 0, v: 0 },
    earL: { x: 0, v: 0 },
    earR: { x: 0, v: 0 },
    sleeveL: { x: 0, v: 0 },
    sleeveR: { x: 0, v: 0 },
  };
  let earTwitchAt = 0;
  let earTwitchDur = 0.24;
  let earTwitchAmp = 0;
  let earTwitchSide = 0;
  let nextEarTwitch = performance.now() + 7200;

  // 注：kawakaze_r4.inp 中 ParamBrowLAngle/RAngle 正值=怒眉/皱眉，负值=柔和八字/害羞/委屈眉；ParamMouthForm 正值=微笑上扬，负值=撇嘴
  const EMO_TARGETS = {
    calm:       { headZ: 0,   headX: 0,  headY: 0,   eyeL: 1.00, eyeR: 1.00, browLY: 0.00,  browRY: 0.00,  browLAngle: 0.00,  browRAngle: 0.00,  browLForm: 0.00,  browRForm: 0.00,  cheek: 0.00, mouthForm: 0.00,  mouthSurp: 0.00, earL: 0.04,  earR: 0.04 },
    happy:      { headZ: 4,   headX: 0,  headY: 3,   eyeL: 0.92, eyeR: 0.92, browLY: 0.28,  browRY: 0.28,  browLAngle: -0.15, browRAngle: -0.15, browLForm: 0.68,  browRForm: 0.68,  cheek: 0.45, mouthForm: 0.92,  mouthSurp: 0.00, earL: 0.26,  earR: 0.26 },
    touched:    { headZ: 6,   headX: 2,  headY: -2,  eyeL: 0.88, eyeR: 0.88, browLY: 0.22,  browRY: 0.22,  browLAngle: -0.38, browRAngle: -0.38, browLForm: 0.50,  browRForm: 0.50,  cheek: 0.65, mouthForm: 0.78,  mouthSurp: 0.00, earL: -0.15, earR: -0.15 },
    shy:        { headZ: -7,  headX: -4, headY: -5,  eyeL: 0.90, eyeR: 0.90, browLY: 0.22,  browRY: 0.22,  browLAngle: -0.48, browRAngle: -0.48, browLForm: 0.45,  browRForm: 0.45,  cheek: 0.95, mouthForm: 0.65,  mouthSurp: 0.00, earL: -0.34, earR: -0.34 },
    angry:      { headZ: -3,  headX: 0,  headY: 3,   eyeL: 0.92, eyeR: 0.92, browLY: -0.34, browRY: -0.34, browLAngle: 0.75,  browRAngle: 0.75,  browLForm: -0.70, browRForm: -0.70, cheek: 0.00, mouthForm: -0.65, mouthSurp: 0.00, earL: 0.45,  earR: 0.45 },
    speechless: { headZ: 5,   headX: -2, headY: -1,  eyeL: 0.56, eyeR: 0.56, browLY: -0.14, browRY: -0.14, browLAngle: 0.00,  browRAngle: 0.00,  browLForm: -0.25, browRForm: -0.25, cheek: 0.00, mouthForm: -0.25, mouthSurp: 0.00, earL: -0.38, earR: -0.38 },
    sad:        { headZ: -4,  headX: 0,  headY: -10, eyeL: 0.76, eyeR: 0.76, browLY: -0.10, browRY: -0.10, browLAngle: -0.70, browRAngle: -0.70, browLForm: -0.25, browRForm: -0.25, cheek: 0.00, mouthForm: -0.55, mouthSurp: 0.00, earL: -0.58, earR: -0.58 },
    curious:    { headZ: 12,  headX: 4,  headY: 2,   eyeL: 1.00, eyeR: 0.96, browLY: 0.36,  browRY: 0.05,  browLAngle: -0.15, browRAngle: 0.08,  browLForm: 0.35,  browRForm: 0.12,  cheek: 0.00, mouthForm: 0.18,  mouthSurp: 0.00, earL: 0.46,  earR: -0.10 },
    surprised:  { headZ: 0,   headX: 0,  headY: 4,   eyeL: 1.00, eyeR: 1.00, browLY: 0.70,  browRY: 0.70,  browLAngle: -0.18, browRAngle: -0.18, browLForm: 0.55,  browRForm: 0.55,  cheek: 0.12, mouthForm: 0.05,  mouthSurp: 0.26, earL: 0.64,  earR: 0.64 },
    sleepy:     { headZ: 3,   headX: 0,  headY: -7,  eyeL: 0.44, eyeR: 0.44, browLY: -0.18, browRY: -0.18, browLAngle: -0.15, browRAngle: -0.15, browLForm: -0.10, browRForm: -0.10, cheek: 0.00, mouthForm: 0.00,  mouthSurp: 0.00, earL: -0.46, earR: -0.46 },
  };

  function clamp(v, lo, hi) {
    return v < lo ? lo : (v > hi ? hi : v);
  }

  function lerp(a, b, k) {
    return a + (b - a) * k;
  }

  function easeInOut(u) {
    const t = clamp(u, 0, 1);
    return t * t * (3 - 2 * t);
  }

  function stepSpring(sp, target, dt, k, damp) {
    const a = (target - sp.x) * k - sp.v * damp;
    sp.v += a * dt;
    sp.x += sp.v * dt;
    return sp.x;
  }

  function setParam(name, v) {
    const idx = paramIdx.get(name);
    if (idx === undefined) return;
    const p = model.param[idx];
    vals[idx] = clamp(v, p.min[0], p.max[0]);
  }

  function notifyParent(msg) {
    if (!EMBEDDED || !window.parent || window.parent === window) return;
    try {
      window.parent.postMessage(msg, window.location.origin);
    } catch (_e) {}
  }

  function applyCanvasLayout() {
    if (!canvas) return;
    const rect = canvas.getBoundingClientRect();
    const cssW = Math.max(120, Math.round(rect.width || window.innerWidth || 300));
    const cssH = Math.max(160, Math.round(rect.height || window.innerHeight || 480));
    const dpr = Math.max(1, Math.min(window.devicePixelRatio || 1, 2));
    const pxW = Math.max(2, Math.round(cssW * dpr));
    const pxH = Math.max(2, Math.round(cssH * dpr));

    if (canvas.width !== pxW || canvas.height !== pxH) {
      canvas.width = pxW;
      canvas.height = pxH;
    }
    if (gl) {
      gl.viewport(0, 0, pxW, pxH);
    }

    // 按竖向画框放大构图并锚定脚底贴地（消除过小与悬空感）
    const MODEL_TOP = -445;
    const MODEL_BOTTOM = 442;
    const MODEL_H = MODEL_BOTTOM - MODEL_TOP; // 887
    const TARGET_W = 425; // 适配待机自然垂臂后的视觉宽度，显著放大人物与脸部
    const aspect = cssH / Math.max(1, cssW);
    let scale;
    if (aspect >= 1.65) {
      // 修长竖框：完整展示全身并放大到占画框约 90% 高度，靴底稳踩底部地面
      scale = Math.min(cssW / TARGET_W, (cssH * 0.90) / MODEL_H);
    } else {
      // 较矮画框：保持立绘足够大，展示上半身至裙摆/大腿并自然落入底边
      scale = Math.min(cssW / TARGET_W, cssH / 620);
    }
    const visH = cssH / Math.max(0.05, scale);
    let camY;
    if (visH >= MODEL_H + 36) {
      // 全身可容纳：将靴底紧贴画框底边（仅留 ~1.2% 接地微距），彻底消除悬空感
      const bottomEdgeY = MODEL_BOTTOM + visH * 0.012;
      camY = bottomEdgeY - visH * 0.5;
    } else {
      // 窗口偏矮：优先保证头顶自然留白，下半身延展至底边裁切
      const topPad = Math.min(52, visH * 0.08);
      camY = MODEL_TOP - topPad + visH * 0.5;
    }

    layout.cssW = cssW;
    layout.cssH = cssH;
    layout.scale = scale;
    layout.camX = 0;
    layout.camY = camY;
    layout.scaleX = (2 * scale) / cssW;
    layout.scaleY = (2 * scale) / cssH;
  }

  function scheduleRelayout() {
    if (relayoutTimer) clearTimeout(relayoutTimer);
    relayoutTimer = setTimeout(() => {
      relayoutTimer = null;
      applyCanvasLayout();
    }, 90);
  }

  function clientToModel(clientX, clientY) {
    const rect = canvas.getBoundingClientRect();
    if (!rect.width || !rect.height) return { x: 0, y: 0 };
    const ndcX = ((clientX - rect.left) / rect.width) * 2 - 1;
    const ndcY = 1 - ((clientY - rect.top) / rect.height) * 2;
    return {
      x: layout.camX + ndcX / layout.scaleX,
      y: layout.camY - ndcY / layout.scaleY,
    };
  }

  function isHeadZoneAt(clientX, clientY) {
    const pt = clientToModel(clientX, clientY);
    return pt.x >= -90 && pt.x <= 90 && pt.y >= -460 && pt.y <= -245;
  }

  function triggerHeadPat(now) {
    if (now - patCooldown < 380) return;
    patCooldown = now;
    patAt = now;
    if (state.sleeping) {
      patMode = 'sleepy';
      patDur = 1.6;
      earTwitchAmp = 0.38;
    } else if (state.emotion === 'angry') {
      patMode = 'grumpy';
      patDur = 2.0;
      earTwitchAmp = 0.55;
    } else {
      patMode = 'shy';
      patDur = 2.4;
      earTwitchAmp = 0.62;
    }
    earTwitchAt = now;
    earTwitchDur = 0.38;
    earTwitchSide = Math.random() < 0.5 ? -1 : 1;
  }

  function patReact(now) {
    const empty = { active: false, squint: 0, tilt: 0, blush: 0, headY: 0, browY: 0, browAngle: 0, browForm: 0, mouthForm: 0, ear: 0 };
    if (!patAt) return empty;
    const e = (now - patAt) / 1000;
    if (e < 0 || e > patDur) return empty;
    // 0.15s 快速浮现 → 停留 → 最后 0.8s 平滑淡出（对齐 app.js）
    const fadeIn = Math.min(1, e / 0.15);
    const fadeOut = Math.min(1, (patDur - e) / 0.8);
    const fade = fadeIn * fadeOut;
    const wiggle = Math.sin(e * 11) * Math.exp(-e * 2.4);
    if (patMode === 'sleepy') {
      return { ...empty, active: true, tilt: 4.0 * fade };
    }
    if (patMode === 'grumpy') {
      return { ...empty, active: true, tilt: -5.0 * fade, browY: -0.32 * fade, browAngle: 0.45 * fade, ear: -0.35 * fade };
    }
    // 害羞模式：脸红 + 柔和八字眉 + 含蓄微笑嘴角 + 轻微柔敛眼神（绝不压成半眯死鱼眼）+ 害羞低头偏头 + 耳朵微伏
    return {
      active: true,
      squint: 0.14 * fade,
      tilt: 6.2 * fade + wiggle * 2.6,
      blush: 0.85 * fade,
      headY: -3.6 * fade,
      browY: 0.22 * fade,
      browAngle: -0.55 * fade,
      browForm: 0.42 * fade,
      mouthForm: 0.68 * fade,
      ear: -0.28 * fade,
    };
  }

  function sampleEarImpulse(now) {
    if (!earTwitchAt) return { L: 0, R: 0 };
    const e = (now - earTwitchAt) / 1000;
    if (e < 0 || e > earTwitchDur) return { L: 0, R: 0 };
    const k = e / earTwitchDur;
    const v = Math.sin(k * Math.PI) * Math.sin(k * Math.PI * 2.1) * earTwitchAmp;
    return {
      L: earTwitchSide <= 0 ? v : v * 0.45,
      R: earTwitchSide >= 0 ? v : v * 0.45,
    };
  }

  function samplePeekGlance(now) {
    if (glanceAt < 0) return { active: false, eyeX: 0, eyeY: 0, headX: 0, headZ: 0 };
    const e = (now - glanceAt) / 1000;
    if (e > 0.78) {
      glanceAt = -1;
      return { active: false, eyeX: 0, eyeY: 0, headX: 0, headZ: 0 };
    }
    const env = e < 0.12 ? (e / 0.12) : Math.max(0, 1 - (e - 0.12) / 0.66);
    const k = env * (2 - env);
    return {
      active: true,
      eyeX: glanceDir * 0.56 * k,
      eyeY: -0.05 * k,
      headX: glanceDir * 6.5 * k,
      headZ: glanceDir * 2.6 * k,
    };
  }

  function lipHash(code, salt) {
    const x = Math.imul((code ^ salt) >>> 0, 2654435761) >>> 0;
    return (x % 1000) / 1000;
  }

  function enqueueLip(dur, openY, formDelta, sx, sy, tiltZ, earKick, hold) {
    if (lipState.count >= LIP_MAX_QUEUE) return null;
    const f = lipQueue[lipState.tail];
    f.dur = dur;
    f.openY = openY;
    f.formDelta = formDelta;
    f.sx = sx;
    f.sy = sy;
    f.tiltZ = tiltZ;
    f.earKick = earKick;
    f.hold = hold;
    lipState.tail = (lipState.tail + 1) % LIP_MAX_QUEUE;
    lipState.count += 1;
    return f;
  }

  function peekLastLip() {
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
      if (code >= 0xD800 && code <= 0xDFFF) continue;
      if (LIP_SKIP_SET.includes(ch)) continue;

      if (ch === '…' || (ch === '.' && (s[i + 1] === '.' || lipState.lastKind === 'dot_ellipsis'))) {
        const isAsciiDot = (ch === '.');
        if (isAsciiDot) { while (i + 1 < s.length && s[i + 1] === '.') i++; }
        else { while (i + 1 < s.length && s[i + 1] === '…') i++; }
        if (lipState.lastKind === 'ellipsis' || lipState.lastKind === 'dot_ellipsis') continue;
        enqueueLip(0.280, 0.0, -0.14, 1.0, 1.0, 0, 0, 1);
        lipState.lastKind = isAsciiDot ? 'dot_ellipsis' : 'ellipsis';
        continue;
      }

      if (LIP_LONG_PAUSE.includes(ch) || ch === '.') {
        const tiltZ = (ch === '？' || ch === '?') ? 2.2 : 0;
        const earKick = (ch === '！' || ch === '!') ? 0.32 : 0;
        if (lipState.lastKind === 'long_pause') {
          const prev = peekLastLip();
          if (prev) {
            if (tiltZ && !prev.tiltZ) prev.tiltZ = tiltZ;
            if (earKick) prev.earKick = Math.min(0.55, prev.earKick + earKick * 0.5);
          }
          continue;
        }
        enqueueLip(0.270, 0, 0, 1.0, 1.0, tiltZ, earKick, 0);
        lipState.lastKind = 'long_pause';
        continue;
      }

      if (LIP_SHORT_PAUSE.includes(ch)) {
        if (lipState.lastKind === 'short_pause' || lipState.lastKind === 'long_pause') continue;
        enqueueLip(0.155, 0, 0, 1.0, 1.0, 0, 0, 0);
        lipState.lastKind = 'short_pause';
        continue;
      }

      const h1 = lipHash(code, 0x9E3779B9);
      const h2 = lipHash(code, 0x85EBCA6B);

      // 5 态 Viseme 明显口型差异（宽 sx × 高 sy × 唇弧 formDelta）：
      // A 大张圆润 / I 扁宽横展 / E 舒展微开 / O 聚拢圆口 / U 紧小嘟圆
      if (LIP_OPEN_A.includes(ch)) {
        lipState.lastKind = 'syllable';
        enqueueLip(0.112 + h2 * 0.018, 0.54 + h1 * 0.16, 0.32, 1.08, 1.08, 0, 0, 0);
      } else if (LIP_SPREAD_I.includes(ch)) {
        lipState.lastKind = 'syllable';
        enqueueLip(0.098 + h2 * 0.016, 0.28 + h1 * 0.10, 0.65, 1.34, 0.56, 0, 0, 0);
      } else if (LIP_SPREAD_E.includes(ch)) {
        lipState.lastKind = 'syllable';
        enqueueLip(0.102 + h2 * 0.016, 0.38 + h1 * 0.12, 0.45, 1.24, 0.76, 0, 0, 0);
      } else if (LIP_ROUND_O.includes(ch)) {
        lipState.lastKind = 'syllable';
        enqueueLip(0.108 + h2 * 0.018, 0.46 + h1 * 0.14, -0.15, 0.68, 1.06, 0, 0, 0);
      } else if (LIP_ROUND_U.includes(ch)) {
        lipState.lastKind = 'syllable';
        enqueueLip(0.102 + h2 * 0.016, 0.34 + h1 * 0.12, -0.28, 0.56, 0.94, 0, 0, 0);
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
        // 其余汉字按确定性哈希均匀落入 5 种元音口型，避免所有词都长一个样
        const bucket = Math.floor(h2 * 5);
        const dur = 0.098 + h1 * 0.024;
        if (bucket === 0) {
          enqueueLip(dur, 0.52 + h1 * 0.14, 0.30, 1.06, 1.06, 0, 0, 0); // A
        } else if (bucket === 1) {
          enqueueLip(dur, 0.28 + h1 * 0.10, 0.62, 1.32, 0.58, 0, 0, 0); // I
        } else if (bucket === 2) {
          enqueueLip(dur, 0.38 + h1 * 0.12, 0.42, 1.22, 0.78, 0, 0, 0); // E
        } else if (bucket === 3) {
          enqueueLip(dur, 0.44 + h1 * 0.14, -0.14, 0.68, 1.04, 0, 0, 0); // O
        } else {
          enqueueLip(dur, 0.32 + h1 * 0.12, -0.26, 0.58, 0.92, 0, 0, 0); // U
        }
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

  function sampleFallbackMouth(nowSec, dt) {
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
    if (talkCadence.phase === 'pause') return 0.0;
    return 0.04 + 0.34 * Math.abs(Math.sin(nowSec * 11.2) * 0.6 + Math.sin(nowSec * 6.4) * 0.4);
  }

  function stepLipSync(dt, nowMs, emoTarget) {
    const h = clamp(dt, 0.001, 0.04);
    const nowSec = nowMs * 0.001;

    lipMicro.tiltZ *= Math.exp(-h * 3.8);
    if (Math.abs(lipMicro.tiltZ) < 0.01) lipMicro.tiltZ = 0;
    lipMicro.browKick *= Math.exp(-h * 5.0);
    if (Math.abs(lipMicro.browKick) < 0.005) lipMicro.browKick = 0;

    let targetOpen = 0;
    let targetFormDelta = 0;
    let targetSX = 1.0;
    let targetSY = 1.0;
    let isSpeakingLip = false;

    if (lipState.count > 0) {
      isSpeakingLip = true;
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
            springs.earL.v += f.earKick * 3.2;
            springs.earR.v += f.earKick * 3.2;
            springs.ahoge.v += f.earKick * 4.5;
            lipMicro.browKick = clamp(lipMicro.browKick + f.earKick * 0.45, 0, 0.38);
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
          targetFormDelta = f.formDelta * env;
          targetSX = lerp(1.0, f.sx, Math.min(1, env * 1.15));
          targetSY = lerp(1.0, f.sy, Math.min(1, env * 1.15));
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
        targetFormDelta = 0;
        targetSX = 1.0;
        targetSY = 1.0;
      }
    } else if (state.talking) {
      isSpeakingLip = true;
      if (!lipState.streamSeen) {
        targetOpen = sampleFallbackMouth(nowSec, h);
        targetFormDelta = 0.12 + Math.sin(nowSec * 5.2) * 0.28;
        targetSX = 1.0 + 0.28 * Math.sin(nowSec * 6.3);
        targetSY = 0.90 - 0.18 * Math.sin(nowSec * 6.3);
      } else {
        targetOpen = 0;
        targetFormDelta = 0;
        targetSX = 1.0;
        targetSY = 1.0;
      }
    } else {
      targetOpen = emoTarget.mouthSurp || 0;
      targetFormDelta = 0;
      targetSX = emoTarget.mouthSurp > 0.1 ? 0.74 : 1.0;
      targetSY = emoTarget.mouthSurp > 0.1 ? 1.05 : 1.0;
    }

    // 临界阻尼平滑（与 app.js 一致）
    const omegaO = 68;
    const eO = Math.exp(-omegaO * h);
    const dxO = lipState.smoothOpen - targetOpen;
    const cO = lipState.velOpen + omegaO * dxO;
    lipState.smoothOpen = clamp(targetOpen + (dxO + cO * h) * eO, 0, 1);
    lipState.velOpen = (cO - omegaO * (dxO + cO * h)) * eO;

    const baseForm = (emoTarget.mouthForm || 0) + (isSpeakingLip && targetOpen > 0.06 ? 0.16 : 0);
    const desiredForm = clamp(baseForm + targetFormDelta, -1, 1);
    const omegaF = 44;
    const eF = Math.exp(-omegaF * h);
    const dxF = lipState.smoothForm - desiredForm;
    const cF = lipState.velForm + omegaF * dxF;
    lipState.smoothForm = clamp(desiredForm + (dxF + cF * h) * eF, -1, 1);
    lipState.velForm = (cF - omegaF * (dxF + cF * h)) * eF;

    const omegaS = 52;
    const eS = Math.exp(-omegaS * h);
    const dxSX = lipState.smoothSX - targetSX;
    const cSX = lipState.velSX + omegaS * dxSX;
    lipState.smoothSX = clamp(targetSX + (dxSX + cSX * h) * eS, 0.50, 1.42);
    lipState.velSX = (cSX - omegaS * (dxSX + cSX * h)) * eS;

    const dxSY = lipState.smoothSY - targetSY;
    const cSY = lipState.velSY + omegaS * dxSY;
    lipState.smoothSY = clamp(targetSY + (dxSY + cSY * h) * eS, 0.45, 1.25);
    lipState.velSY = (cSY - omegaS * (dxSY + cSY * h)) * eS;

    curMouthOpen = lipState.smoothOpen;
    curMouthForm = lipState.smoothForm;
    curMouthScaleX = lipState.smoothSX;
    curMouthScaleY = lipState.smoothSY;
  }

  function maybeTriggerHappyWave(prevEmo, nextEmo, now) {
    if (nextEmo === 'happy' && prevEmo !== 'happy' && !state.sleeping && !waveAnim) {
      if (now - lastWaveTriggerAt >= 14000) {
        lastWaveTriggerAt = now;
        waveAnim = {
          side: Math.random() < 0.72 ? 'R' : 'L',
          t0: now,
          dur: 1.75,
        };
      }
    }
    if (state.sleeping) {
      waveAnim = null;
    }
  }

  function updateSimulation(dt, now) {
    const t = now * 0.001;
    let rawEmo = state.emotion || 'calm';
    const sinceEmo = state.emotionAt ? (now - state.emotionAt) / 1000 : 0;
    if (!state.talking && sinceEmo > 28 && rawEmo !== 'calm' && rawEmo !== 'sleepy') {
      rawEmo = 'calm';
    }
    const relax = (!state.talking && sinceEmo > 12 && rawEmo !== 'calm' && rawEmo !== 'sleepy')
      ? Math.max(0.32, 1 - (sinceEmo - 12) / 16)
      : 1;

    const emo = state.sleeping ? EMO_TARGETS.sleepy : (EMO_TARGETS[rawEmo] || EMO_TARGETS.calm);
    const emoSpeed = 1 - Math.exp(-dt * 5.6);
    for (const key in emoCur) {
      const targetVal = (key === 'eyeL' || key === 'eyeR')
        ? lerp(1, emo[key], relax)
        : (emo[key] || 0) * relax;
      emoCur[key] = lerp(emoCur[key], targetVal, emoSpeed);
    }

    // 呼吸与接地全身重心联动
    const breath = 0.72 * Math.sin(t * 1.55);
    const bodyX = state.sleeping ? 0.6 * Math.sin(t * 0.5) : 2.6 * Math.sin(t * 0.58);
    const bodyZ = state.sleeping ? 0.4 * Math.sin(t * 0.5) : 2.2 * Math.sin(t * 0.58 - 0.35);
    const bodyY = state.sleeping ? -1.4 : 0.7 * Math.sin(t * 1.55 - 0.3);

    // 指针视线跟随
    const curFresh = !state.sleeping && (now - ptrAt < CUR_TIMEOUT);
    const idleSweep = state.sleeping ? 0 : Math.sin(t * 0.46) * 4.5 + Math.sin(t * 0.19) * 2.2;
    const pat = patReact(now);
    const glance = samplePeekGlance(now);

    let targetLookX = curFresh ? (ptrX * 22) : (emoCur.headX + idleSweep);
    let targetLookY = curFresh ? (ptrY * 18) : (emoCur.headY + Math.sin(t * 0.70) * 2.4);
    let targetEyeX = curFresh ? (ptrX * 0.85) : Math.sin(t * 0.46) * 0.12;
    let targetEyeY = curFresh ? (ptrY * 0.75) : 0;

    if (glance.active) {
      targetLookX += glance.headX;
      targetEyeX = glance.eyeX;
      targetEyeY = glance.eyeY;
    }
    if (pat.active) {
      targetLookY += pat.headY;
    }

    const lookK = 1 - Math.exp(-dt * (curFresh ? 10 : 4.2));
    curLookX = lerp(curLookX, clamp(targetLookX, -28, 28), lookK);
    curLookY = lerp(curLookY, clamp(targetLookY, -25, 25), lookK);
    curEyeX = lerp(curEyeX, clamp(targetEyeX, -1, 1), lookK);
    curEyeY = lerp(curEyeY, clamp(targetEyeY, -1, 1), lookK);

    let headZ = emoCur.headZ + (state.sleeping ? 1.5 * Math.sin(t * 0.45) : 4.2 * Math.sin(t * 0.72));
    if (pat.active) headZ += pat.tilt;
    if (glance.active) headZ += glance.headZ;
    if (state.talking) headZ += Math.sin(t * 2.3) * 1.4;
    headZ += lipMicro.tiltZ;

    // 眨眼状态机
    if (!state.sleeping) {
      if (blinkPhase === 0 && now >= nextBlinkAt) {
        blinkPhase = 1;
        blinkProg = 0;
      } else if (blinkPhase === 1) {
        blinkProg += dt / 0.085;
        if (blinkProg >= 1) {
          blinkPhase = 2;
          blinkProg = 0;
        }
      } else if (blinkPhase === 2) {
        blinkProg += dt / 0.115;
        if (blinkProg >= 1) {
          blinkPhase = 0;
          blinkProg = 0;
          nextBlinkAt = now + 2200 + Math.random() * 3400;
        }
      }
    } else {
      blinkPhase = 0;
      blinkProg = 0;
    }

    const blinkOpen = blinkPhase === 0
      ? 1
      : (blinkPhase === 1 ? (1 - easeInOut(blinkProg)) : easeInOut(blinkProg));
    let eyeL = state.sleeping ? 0.04 : Math.min(emoCur.eyeL, blinkOpen);
    let eyeR = state.sleeping ? 0.04 : Math.min(emoCur.eyeR, blinkOpen);
    if (pat.active) {
      eyeL *= (1 - pat.squint);
      eyeR *= (1 - pat.squint);
    }

    // 偶发耳朵微抖
    if (!state.sleeping && now >= nextEarTwitch) {
      earTwitchAt = now;
      earTwitchDur = 0.22 + Math.random() * 0.14;
      earTwitchAmp = 0.35 + Math.random() * 0.28;
      earTwitchSide = Math.random() < 0.72 ? (Math.random() < 0.5 ? -1 : 1) : 0;
      nextEarTwitch = now + 5200 + Math.random() * 6800;
    }
    const earImp = sampleEarImpulse(now);

    // 物理弹簧：三分刘海 / 侧鬓发 / 呆毛 / 后发 / 尾 / 裙摆 / 狐耳
    const inertia = clamp(-curLookX * 0.015 - headZ * 0.022, -0.55, 0.55);
    const breeze = 0.18 * Math.sin(t * 1.15);
    const frontC = stepSpring(springs.hairFrontCenter, 0.22 * Math.sin(t * 1.35 - 0.2) + inertia * 0.7, dt, 34, 6.2);
    const frontL = stepSpring(springs.hairFrontL, 0.25 * Math.sin(t * 1.28 - 0.65) + inertia * 0.85, dt, 30, 5.8);
    const frontR = stepSpring(springs.hairFrontR, 0.25 * Math.sin(t * 1.42 - 1.05) + inertia * 0.85, dt, 30, 5.8);
    const sideL = stepSpring(springs.hairSideL, 0.30 * Math.sin(t * 1.18 - 0.55) + inertia * 1.05, dt, 26, 5.4);
    const sideR = stepSpring(springs.hairSideR, 0.30 * Math.sin(t * 1.24 - 1.25) + inertia * 1.05, dt, 26, 5.4);
    const ahoge = stepSpring(springs.ahoge, 0.42 * Math.sin(t * 1.85 - 0.2) + inertia * 1.2, dt, 46, 5.2);
    const backH = stepSpring(springs.hairBack, 0.28 * Math.sin(t * 1.05 - 0.8) + inertia * 0.9 + breeze * 0.5, dt, 22, 5.0);
    const tailV = stepSpring(springs.tail, 0.44 * Math.sin(t * 1.05) + breeze, dt, 20, 4.6);
    const skirtV = stepSpring(springs.skirt, 0.18 * Math.sin(t * 1.15 - 0.6) - bodyX * 0.04, dt, 24, 5.5);
    const earLV = stepSpring(springs.earL, emoCur.earL + earImp.L + (pat.active ? pat.ear : 0) + 0.14 * Math.sin(t * 1.9), dt, 58, 7.5);
    const earRV = stepSpring(springs.earR, emoCur.earR + earImp.R + (pat.active ? pat.ear : 0) + 0.14 * Math.sin(t * 1.9 + 0.45), dt, 58, 7.5);

    // 口型步进
    stepLipSync(dt, now, emoCur);

    // 手臂与温和招手动画（待机自然微垂防张臂过宽，招手带 3 帧翻腕并严格归零）
    let armL = -0.55 + 0.04 * Math.sin(t * 0.9);
    let armR = -0.55 + 0.04 * Math.sin(t * 0.9 + 0.4);
    let elbowL = 0;
    let elbowR = 0;
    let handL = 0;
    let handR = 0;
    let turnL = 0;
    let turnR = 0;
    let sleeveTargetL = 0.12 * Math.sin(t * 1.15 - 0.4);
    let sleeveTargetR = 0.12 * Math.sin(t * 1.15 - 0.2);

    if (waveAnim) {
      const el = (now - waveAnim.t0) / 1000;
      if (el >= waveAnim.dur) {
        waveAnim = null;
      } else {
        let lift = 0;
        let wave = 0;
        let silk = 0;
        if (el < 0.35) {
          lift = easeInOut(el / 0.35);
          silk = -0.22 * lift;
        } else if (el < 1.35) {
          const u = (el - 0.35) / 1.0;
          lift = 1.0;
          wave = Math.sin(u * 2.5 * Math.PI * 2) * Math.sin(Math.min(1, u * 5) * Math.PI * 0.5);
          silk = 0.38 * Math.sin((u - 0.08) * 2.5 * Math.PI * 2);
        } else {
          const u = 1 - easeInOut((el - 1.35) / 0.40);
          lift = u;
          silk = 0.18 * u;
        }
        if (waveAnim.side === 'L') {
          armL = lerp(armL, 0.46, lift);
          elbowL = 0.82 * lift;
          handL = wave * 0.72;
          turnL = clamp(lift, 0, 1);
          sleeveTargetL += silk;
          headZ += -6.5 * lift;
        } else {
          armR = lerp(armR, 0.46, lift);
          elbowR = 0.82 * lift;
          handR = wave * 0.72;
          turnR = clamp(lift, 0, 1);
          sleeveTargetR += silk;
          headZ += 6.5 * lift;
        }
      }
    }

    const sleeveL = stepSpring(springs.sleeveL, sleeveTargetL, dt, 24, 5.2);
    const sleeveR = stepSpring(springs.sleeveR, sleeveTargetR, dt, 24, 5.2);

    // 写入 .inp 参数
    setParam('ParamAngleX', curLookX);
    setParam('ParamAngleY', curLookY);
    setParam('ParamAngleZ', headZ);
    setParam('ParamEyeBallX', curEyeX);
    setParam('ParamEyeBallY', curEyeY);
    setParam('ParamEyeLOpen', eyeL);
    setParam('ParamEyeROpen', eyeR);
    const patBrowY = pat.active ? pat.browY : 0;
    const patBrowA = pat.active ? pat.browAngle : 0;
    const patBrowF = pat.active ? pat.browForm : 0;
    const finalMouthForm = pat.active && pat.mouthForm > 0
      ? Math.max(curMouthForm, pat.mouthForm)
      : curMouthForm;

    setParam('ParamBrowLY', emoCur.browLY + patBrowY + lipMicro.browKick);
    setParam('ParamBrowRY', emoCur.browRY + patBrowY + lipMicro.browKick);
    setParam('ParamBrowLAngle', emoCur.browLAngle + patBrowA);
    setParam('ParamBrowRAngle', emoCur.browRAngle + patBrowA);
    setParam('ParamBrowLForm', emoCur.browLForm + patBrowF);
    setParam('ParamBrowRForm', emoCur.browRForm + patBrowF);
    setParam('ParamCheek', clamp(Math.max(emoCur.cheek, pat.active ? pat.blush : 0), 0, 1));
    setParam('ParamMouthOpenY', curMouthOpen);
    setParam('ParamMouthForm', finalMouthForm);

    setParam('ParamArmL', armL);
    setParam('ParamElbowL', elbowL);
    setParam('ParamHandL', handL);
    setParam('ParamHandTurnL', turnL);
    setParam('ParamSleeveL', sleeveL);

    setParam('ParamArmR', armR);
    setParam('ParamElbowR', elbowR);
    setParam('ParamHandR', handR);
    setParam('ParamHandTurnR', turnR);
    setParam('ParamSleeveR', sleeveR);

    setParam('ParamHairFrontCenter', frontC);
    setParam('ParamHairFrontL', frontL);
    setParam('ParamHairFrontR', frontR);
    setParam('ParamHairSideL', sideL);
    setParam('ParamHairSideR', sideR);
    setParam('ParamAhoge', ahoge);
    setParam('ParamHairFront', frontC);
    setParam('ParamHairSide', (sideL + sideR) * 0.5);
    setParam('ParamHairBack', backH);
    setParam('ParamEarL', earLV);
    setParam('ParamEarR', earRV);
    setParam('ParamTail', tailV);
    setParam('ParamSkirtSway', skirtV);

    setParam('ParamBodyAngleX', bodyX);
    setParam('ParamBodyAngleY', bodyY);
    setParam('ParamBodyAngleZ', bodyZ);
    setParam('ParamBreath', breath);
  }

  function bracket(pt, v, lo, hi) {
    const u = clamp((v - lo) / (hi - lo || 1), 0, 1);
    if (pt.length === 1) return [0, 0, 0];
    let j = 0;
    while (j + 2 < pt.length && pt[j + 1] <= u) j++;
    return [j, j + 1, clamp((u - pt[j]) / (pt[j + 1] - pt[j]), 0, 1)];
  }

  function drawPart(p) {
    gl.bindBuffer(gl.ARRAY_BUFFER, p.pos);
    gl.enableVertexAttribArray(attrPos);
    gl.vertexAttribPointer(attrPos, 2, gl.FLOAT, false, 0, 0);

    gl.bindBuffer(gl.ARRAY_BUFFER, p.uv);
    gl.enableVertexAttribArray(attrUv);
    gl.vertexAttribPointer(attrUv, 2, gl.FLOAT, false, 0, 0);

    gl.bindBuffer(gl.ELEMENT_ARRAY_BUFFER, p.ix);
    gl.bindTexture(gl.TEXTURE_2D, p.tex);
    gl.drawElements(gl.TRIANGLES, p.cnt, gl.UNSIGNED_SHORT, 0);
  }

  function render() {
    if (!gl || !model) return;
    jMat.clear();
    jMat.set(1, [0, 0, 0, 1, 0]);

    for (let ji = 0; ji < joints.length; ji++) {
      const j = joints[ji];
      let lx = j.transform.trans[0];
      let ly = j.transform.trans[1];
      let la = j.transform.rot[2];
      const binds = jointBinds.get(j.uuid) || [];
      for (let bi = 0; bi < binds.length; bi++) {
        const { pi, p, b } = binds[bi];
        const [l, r, k] = bracket(p.axis_points[0], vals[pi], p.min[0], p.max[0]);
        const z = b.values[l][0] + k * (b.values[r][0] - b.values[l][0]);
        if (b.param_name === 'transform.t.x') lx += z;
        else if (b.param_name === 'transform.t.y') ly += z;
        else if (b.param_name === 'transform.r.z') la += z;
      }
      const pMat = jMat.get(parentMap.get(j.uuid) || 1);
      const wx = pMat[0] + pMat[3] * lx - pMat[4] * ly;
      const wy = pMat[1] + pMat[4] * lx + pMat[3] * ly;
      const wa = pMat[2] + la;
      jMat.set(j.uuid, [wx, wy, wa, Math.cos(wa), Math.sin(wa)]);
    }

    gl.uniform4f(camLoc, layout.camX, layout.camY, layout.scaleX, layout.scaleY);
    gl.clearColor(0, 0, 0, 0);
    gl.clear(gl.COLOR_BUFFER_BIT);

    for (let pi = 0; pi < parts.length; pi++) {
      const p = parts[pi];
      p.work.set(p.base);
      let opacity = 1;

      for (let bi = 0; bi < p.bind.length; bi++) {
        const { pi: pIdx, p: par, type, grid } = p.bind[bi];
        const [l, r, k] = bracket(par.axis_points[0], vals[pIdx], par.min[0], par.max[0]);
        if (type === 'opacity') {
          opacity *= grid[l][0] + k * (grid[r][0] - grid[l][0]);
          continue;
        }
        if (type === 'deform') {
          const a = grid[l][0];
          const b = grid[r][0];
          for (let q = 0; q < a.length; q++) {
            p.work[q] += a[q] + k * (b[q] - a[q]);
          }
        }
      }

      if (opacity <= 0.001) continue;
      gl.uniform1f(opacLoc, opacity);

      // 实时 Viseme 嘴型宽高形变（围绕当前帧嘴部实时中心缩放，A/I/U/E/O 清晰可辨且转头零偏移）
      if (p.isOpenMouth && (Math.abs(curMouthScaleX - 1) > 0.002 || Math.abs(curMouthScaleY - 1) > 0.002)) {
        let minX = 1e9, maxX = -1e9, minY = 1e9, maxY = -1e9;
        for (let q = 0; q < p.work.length; q += 2) {
          const vx = p.work[q], vy = p.work[q + 1];
          if (vx < minX) minX = vx;
          if (vx > maxX) maxX = vx;
          if (vy < minY) minY = vy;
          if (vy > maxY) maxY = vy;
        }
        const mcx = (minX + maxX) * 0.5;
        const mcy = (minY + maxY) * 0.5;
        for (let q = 0; q < p.work.length; q += 2) {
          p.work[q] = mcx + (p.work[q] - mcx) * curMouthScaleX;
          p.work[q + 1] = mcy + (p.work[q + 1] - mcy) * curMouthScaleY;
        }
      }

      const pUid = parentMap.get(p.n.uuid) || 1;
      if (pUid !== 1) {
        const m = jMat.get(pUid);
        const dx = m[0], dy = m[1], co = m[3], si = m[4];
        for (let q = 0; q < p.work.length; q += 2) {
          const x = p.work[q];
          const y = p.work[q + 1];
          p.work[q] = dx + co * x - si * y;
          p.work[q + 1] = dy + si * x + co * y;
        }
      }

      gl.bindBuffer(gl.ARRAY_BUFFER, p.pos);
      gl.bufferData(gl.ARRAY_BUFFER, p.work, gl.DYNAMIC_DRAW);

      if (p.maskPart) {
        gl.enable(gl.STENCIL_TEST);
        gl.stencilMask(255);
        gl.clear(gl.STENCIL_BUFFER_BIT);
        gl.stencilFunc(gl.ALWAYS, 1, 255);
        gl.stencilOp(gl.KEEP, gl.KEEP, gl.REPLACE);
        gl.colorMask(false, false, false, false);
        gl.uniform1f(cutLoc, 0.35);
        drawPart(p.maskPart);
        gl.colorMask(true, true, true, true);
        gl.stencilFunc(gl.EQUAL, 1, 255);
        gl.stencilOp(gl.KEEP, gl.KEEP, gl.KEEP);
      }

      gl.uniform1f(cutLoc, 0);
      drawPart(p);
      if (p.maskPart) gl.disable(gl.STENCIL_TEST);
    }
  }

  function tick(now) {
    rafId = 0;
    if (paused) return;
    const dt = lastFrameMs ? clamp((now - lastFrameMs) / 1000, 0.001, 0.08) : 0.016;
    lastFrameMs = now;
    updateSimulation(dt, now);
    render();
    rafId = requestAnimationFrame(tick);
  }

  function startLoop() {
    if (paused || rafId || !stageReady) return;
    lastFrameMs = performance.now();
    rafId = requestAnimationFrame(tick);
  }

  function setPaused(nextPaused) {
    paused = !!nextPaused;
    if (paused) {
      if (rafId) {
        cancelAnimationFrame(rafId);
        rafId = 0;
      }
      lastFrameMs = 0;
    } else {
      startLoop();
    }
  }

  function bindInteractions() {
    window.addEventListener('resize', scheduleRelayout);

    window.addEventListener('pointermove', (e) => {
      const rect = canvas.getBoundingClientRect();
      if (!rect.width || !rect.height) return;
      const nx = clamp(((e.clientX - rect.left) / rect.width) * 2 - 1, -1, 1);
      const ny = clamp(1 - ((e.clientY - rect.top) / rect.height) * 2, -1, 1);
      ptrX = nx;
      ptrY = ny;
      ptrAt = performance.now();

      const overHead = isHeadZoneAt(e.clientX, e.clientY);
      if (overHead !== headHover) {
        headHover = overHead;
        canvas.style.cursor = overHead ? 'grab' : '';
      }
      if (ptrDown && overHead) {
        ptrDown.movePx += Math.hypot(e.clientX - ptrDown.lx, e.clientY - ptrDown.ly);
        ptrDown.lx = e.clientX;
        ptrDown.ly = e.clientY;
        if (ptrDown.movePx >= 8 && !ptrDown.fired) {
          ptrDown.fired = true;
          triggerHeadPat(performance.now());
        }
      }
    });

    window.addEventListener('pointerdown', (e) => {
      if (e.button !== 0) return;
      if (isHeadZoneAt(e.clientX, e.clientY)) {
        ptrDown = { sx: e.clientX, sy: e.clientY, lx: e.clientX, ly: e.clientY, movePx: 0, fired: false };
      }
    });

    window.addEventListener('pointerup', (e) => {
      if (ptrDown && !ptrDown.fired && ptrDown.movePx < 10 && isHeadZoneAt(e.clientX, e.clientY)) {
        triggerHeadPat(performance.now());
      }
      ptrDown = null;
    });

    window.addEventListener('pointercancel', () => {
      ptrDown = null;
    });

    window.addEventListener('pointerleave', () => {
      headHover = false;
      canvas.style.cursor = '';
    });

    window.addEventListener('message', (ev) => {
      if (ev.origin !== window.location.origin) return;
      const d = ev.data;
      if (!d || typeof d !== 'object') return;
      const now = performance.now();

      if (d.type === 'state') {
        const prevEmo = state.emotion;
        const nextEmo = (typeof d.emotion === 'string' && EMO_TARGETS[d.emotion]) ? d.emotion : 'calm';
        if (nextEmo !== prevEmo) {
          state.emotion = nextEmo;
          state.emotionAt = now;
          maybeTriggerHappyWave(prevEmo, nextEmo, now);
        }
        const wasTalking = state.talking;
        state.talking = !!d.talking;
        if (state.talking && !wasTalking) {
          lipState.streamSeen = false;
          resetLipQueue();
        }
        state.sleeping = !!d.sleeping;
      } else if (d.type === 'lip_reset') {
        resetLipQueue();
      } else if (d.type === 'lip_chunk') {
        pushLipChunk(d.text);
      } else if (d.type === 'peek_glance') {
        glanceDir = d.dir ? (d.dir > 0 ? 1 : -1) : (Math.random() < 0.5 ? -1 : 1);
        glanceAt = now;
      } else if (d.type === 'cursor') {
        ptrX = clamp(Number(d.nx) || 0, -1, 1);
        ptrY = clamp(Number(d.ny) || 0, -1, 1);
        ptrAt = now;
      } else if (d.type === 'pause') {
        setPaused(!!d.paused);
      } else if (d.type === 'relayout') {
        applyCanvasLayout();
      }
    });
  }

  function initWebGL() {
    gl = canvas.getContext('webgl', {
      alpha: true,
      stencil: true,
      antialias: true,
      premultipliedAlpha: true,
      preserveDrawingBuffer: false,
    });
    if (!gl) {
      throw new Error('WebGL context unavailable');
    }

    canvas.addEventListener('webglcontextlost', (ev) => {
      ev.preventDefault();
      if (rafId) {
        cancelAnimationFrame(rafId);
        rafId = 0;
      }
      try {
        const key = 'kawakaze_inp_ctx_lost';
        const now = Date.now();
        const prev = JSON.parse(sessionStorage.getItem(key) || '[]').filter((ts) => now - ts < 60000);
        if (prev.length < 3) {
          prev.push(now);
          sessionStorage.setItem(key, JSON.stringify(prev));
          setTimeout(() => window.location.reload(), 650);
          return;
        }
      } catch (_e) {}
      notifyParent({ type: 'stage_error', model: 'inp', reason: 'WebGL context lost' });
    });

    const prog = gl.createProgram();
    const compileShader = (type, src) => {
      const sh = gl.createShader(type);
      gl.shaderSource(sh, src);
      gl.compileShader(sh);
      if (!gl.getShaderParameter(sh, gl.COMPILE_STATUS)) {
        throw new Error(gl.getShaderInfoLog(sh) || 'Shader compile failed');
      }
      gl.attachShader(prog, sh);
    };

    compileShader(
      gl.VERTEX_SHADER,
      'attribute vec2 v,uv;uniform vec4 cam;varying vec2 t;void main(){gl_Position=vec4((v.x-cam.x)*cam.z,-(v.y-cam.y)*cam.w,0.,1.);t=uv;}'
    );
    compileShader(
      gl.FRAGMENT_SHADER,
      'precision mediump float;varying vec2 t;uniform sampler2D tex;uniform float cut,opac;void main(){vec4 color=texture2D(tex,t);if(color.a<cut)discard;gl_FragColor=color*opac;}'
    );
    gl.linkProgram(prog);
    if (!gl.getProgramParameter(prog, gl.LINK_STATUS)) {
      throw new Error(gl.getProgramInfoLog(prog) || 'Shader link failed');
    }
    gl.useProgram(prog);
    gl.enable(gl.BLEND);
    gl.blendFunc(gl.ONE, gl.ONE_MINUS_SRC_ALPHA);

    attrPos = gl.getAttribLocation(prog, 'v');
    attrUv = gl.getAttribLocation(prog, 'uv');
    camLoc = gl.getUniformLocation(prog, 'cam');
    cutLoc = gl.getUniformLocation(prog, 'cut');
    opacLoc = gl.getUniformLocation(prog, 'opac');
  }

  function makeStaticBuffer(target, typedArray) {
    const buf = gl.createBuffer();
    gl.bindBuffer(target, buf);
    gl.bufferData(target, typedArray, gl.STATIC_DRAW);
    return buf;
  }

  async function loadModel() {
    const res = await fetch(MODEL_URL, { cache: 'no-store' });
    if (!res.ok) {
      throw new Error('INP HTTP ' + res.status);
    }
    const buf = await res.arrayBuffer();
    if (buf.byteLength < 20) {
      throw new Error('INP file empty');
    }

    const header = new TextDecoder().decode(new Uint8Array(buf, 0, 8));
    if (!header.startsWith('TRNSRTS')) {
      throw new Error('Invalid INP header');
    }

    const dv = new DataView(buf);
    let at = 8;
    const u32 = () => {
      const v = dv.getUint32(at);
      at += 4;
      return v;
    };
    const sliceBytes = (n) => {
      const sub = buf.slice(at, at + n);
      at += n;
      return sub;
    };

    const jsonLen = u32();
    model = JSON.parse(new TextDecoder('utf-8').decode(sliceBytes(jsonLen)));
    at += 8; // skip TEX_SECT

    let texCount = u32();
    const imgs = [];
    while (texCount--) {
      const imgLen = u32();
      at += 1; // skip encoding byte
      const blob = new Blob([sliceBytes(imgLen)], { type: 'image/png' });
      imgs.push(await createImageBitmap(blob, { premultiplyAlpha: 'premultiply' }));
    }

    joints = [];
    partNodes = [];
    parentMap = new Map();
    const walk = (node, pUid) => {
      if (pUid !== null) parentMap.set(node.uuid, pUid);
      if (node.type === 'Node') {
        if (node.uuid !== 1) joints.push(node);
        const chs = node.children || [];
        for (let i = 0; i < chs.length; i++) walk(chs[i], node.uuid);
      } else if (node.type === 'Part') {
        partNodes.push(node);
      }
    };
    walk(model.nodes, null);

    paramIdx = new Map(model.param.map((p, i) => [p.name, i]));
    vals = model.param.map((p) => p.defaults[0]);
    jointBinds = new Map(
      joints.map((j) => [
        j.uuid,
        model.param.flatMap((p, pi) =>
          p.bindings.filter((b) => b.node === j.uuid).map((b) => ({ pi, p, b }))
        ),
      ])
    );

    parts = partNodes
      .slice()
      .sort((a, b) => b.zsort - a.zsort)
      .map((n) => {
        const m = n.mesh;
        const tex = gl.createTexture();
        gl.bindTexture(gl.TEXTURE_2D, tex);
        gl.texParameteri(gl.TEXTURE_2D, gl.TEXTURE_WRAP_S, gl.CLAMP_TO_EDGE);
        gl.texParameteri(gl.TEXTURE_2D, gl.TEXTURE_WRAP_T, gl.CLAMP_TO_EDGE);
        gl.texParameteri(gl.TEXTURE_2D, gl.TEXTURE_MIN_FILTER, gl.LINEAR);
        gl.texParameteri(gl.TEXTURE_2D, gl.TEXTURE_MAG_FILTER, gl.LINEAR);
        gl.texImage2D(gl.TEXTURE_2D, 0, gl.RGBA, gl.RGBA, gl.UNSIGNED_BYTE, imgs[n.textures[0]]);

        return {
          n,
          isOpenMouth: n.name.toLowerCase().replace(/\s+/g, ' ').trim() === 'mouth',
          tex,
          maskPart: null,
          base: new Float32Array(m.verts),
          work: new Float32Array(m.verts),
          pos: gl.createBuffer(),
          uv: makeStaticBuffer(gl.ARRAY_BUFFER, new Float32Array(m.uvs)),
          ix: makeStaticBuffer(gl.ELEMENT_ARRAY_BUFFER, new Uint16Array(m.indices)),
          cnt: m.indices.length,
          bind: model.param.flatMap((p, pi) =>
            p.bindings.filter((b) => b.node === n.uuid).map((b) => ({
              pi,
              p,
              type: b.param_name,
              grid: b.param_name === 'deform'
                ? b.values.map((row) => row.map((v) => new Float32Array(v.flat())))
                : b.values,
            }))
          ),
        };
      });

    const partByUuid = new Map(parts.map((p) => [p.n.uuid, p]));
    for (let i = 0; i < parts.length; i++) {
      const masks = parts[i].n.masks;
      if (masks && masks.length > 0) {
        parts[i].maskPart = partByUuid.get(masks[0].source) || null;
      }
    }
  }

  async function boot() {
    try {
      initWebGL();
      applyCanvasLayout();
      bindInteractions();
      await loadModel();
      stageReady = true;
      render();
      startLoop();
      notifyParent({ type: 'stage_ready', model: 'inp' });
    } catch (err) {
      const msg = (err && err.message) ? err.message : String(err);
      console.error('[stage_inp] boot error:', msg);
      notifyParent({ type: 'stage_error', model: 'inp', reason: msg });
    }
  }

  boot();
})();
