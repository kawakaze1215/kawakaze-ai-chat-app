/* 江风 · 合体版聊天主窗前端（方案 A，2026-11-26）
 * 保留 ui.py 全部流式字符状态机手感（思考省略号动画、句末封泡停顿、追帧加速），
 * 通过 Electron IPC 直连 core_daemon 的 <5ms SSE 事件流。
 */
const $ = (id) => document.getElementById(id);
const chatEl = $('chat');
const inp = $('inp');
const sendBtn = $('sendBtn');
const emoPill = $('emoPill');
const stateNote = $('stateNote');
const modeLabel = $('modeLabel');
const petBtn = $('petBtn');
const roomBtn = $('roomBtn');
const stageBtn = $('stageBtn');
const modelSwitchBtn = $('modelSwitchBtn');
const stagePane = $('stagePane');
const stageFrameWrap = $('stageFrameWrap');
const stageFrame = $('stageFrame');
const stageEmoPill = $('stageEmoPill');
const stageStateNote = $('stageStateNote');
const skyCanvas = $('skyCanvas');
const weatherBadge = $('weatherBadge');
const appRoot = document.querySelector('.app');
const mobileLink = $('mobileLink');
const keyLink = $('keyLink');
const debounceBar = $('debounceBar');
const debounceText = $('debounceText');
const flushBtn = $('flushBtn');
const imgBtn = $('imgBtn');
const imgFile = $('imgFile');
const imgPreviewBar = $('imgPreviewBar');
const imgPreviewThumb = $('imgPreviewThumb');
const imgPreviewName = $('imgPreviewName');
const imgPreviewClear = $('imgPreviewClear');
const dropOverlay = $('dropOverlay');
const lightbox = $('lightbox');
const lightboxImg = $('lightboxImg');

let busy = false;
let memData = null;
let evolveData = null;
let evolveBusy = false;
let evolveLoading = false;
let curTab = 'profiles';
let pendingImage = null;   // { dataUrl, name }
let hasKey = false;
let visionOn = false;
let visionMode = 'direct';

/* ---- 输入连发防抖合并（打字感知动态防抖：无续打 550ms 快发，续打延长至 debounceMs） ---- */
const SHORT_DEBOUNCE_MS = 550;
let debounceMs = 2200;
let pendingUserMsgs = [];
let debounceTimer = null;
// 已在本端乐观渲染并提交给 daemon 的合并文本（用于消费一次 source==='chat' 回显，防重复气泡）
const localEchoQueue = [];

/* ---- 流式字符状态机（#3 自然短泡节奏：智能合泡 + 最多 3 泡 + 标点引号防断落） ---- */
const SENT_ENDERS = new Set(['。', '！', '？', '～', '~']);
const STRONG_ENDERS = new Set(['！', '？', '～', '~']);
const CLOSING_PUNCT = new Set(['”', '’', '」', '』', '）', ')', '】', ']', '》', '。', '！', '？', '…', '～', '~']);
const MAX_TURN_BUBBLES = 3;
const THINK_DOTS = ['…', '……', '………'];
let pendingText = '';
let curBubble = null;
let curBubbleLen = 0;
let turnBubbleCount = 0;
let turnFinishing = false;
let pendingHerImage = '';
let nextBubbleAt = 0;
let thinkEl = null;
let thinkUntil = 0;
let thinkStarted = 0;
let thinkKeep = '';
let turnFirstRow = null;
let peekNoticeInserted = false;
const PEEK_SYSLINE_TEXT = '（她刚才悄悄瞄了一眼你的屏幕）';

function scrollBottom() {
  chatEl.scrollTop = chatEl.scrollHeight;
}

function showToast(msg) {
  const t = $('toast');
  t.textContent = msg;
  t.classList.add('show');
  setTimeout(() => t.classList.remove('show'), 2200);
}

const IMG_PREFIX_RE = /^\[img:([A-Za-z0-9._-]+)\](?:（图意：[\s\S]*?）)?(?:\n|$)/;

function openLightbox(src) {
  if (!lightbox || !lightboxImg) return;
  lightboxImg.src = src;
  lightbox.classList.add('open');
}

function splitHistoryParagraphs(raw) {
  const parts = String(raw || '')
    .split(/\n+/)
    .map((s) => s.trim())
    .filter(Boolean);
  if (parts.length <= MAX_TURN_BUBBLES) return parts;
  return parts.slice(0, MAX_TURN_BUBBLES - 1).concat([parts.slice(MAX_TURN_BUBBLES - 1).join('\n')]);
}

function appendBubble(role, text, ts) {
  const raw = String(text || '');
  const m = raw.match(IMG_PREFIX_RE);
  // 历史助手多段回复按换行拆成 1~3 个自然气泡（与实时流式节奏一致），时间戳挂在末泡
  if (role === 'assistant' && !m && raw.includes('\n')) {
    const segs = splitHistoryParagraphs(raw);
    if (segs.length > 1) {
      let lastB = null;
      for (let i = 0; i < segs.length; i++) {
        lastB = appendBubble(role, segs[i], i === segs.length - 1 ? ts : '');
      }
      return lastB;
    }
  }
  const row = document.createElement('div');
  row.className = 'msg-row ' + role;
  const b = document.createElement('div');
  b.className = 'bubble';
  if (m) {
    const imgSrc = '/local-image/' + encodeURIComponent(m[1]);
    const img = document.createElement('img');
    img.className = 'chat-img';
    img.src = imgSrc;
    img.alt = '图片';
    img.addEventListener('click', () => openLightbox(imgSrc));
    img.addEventListener('error', () => {
      const miss = document.createElement('div');
      miss.className = 'chat-caption';
      miss.textContent = '（图片未找到）';
      img.replaceWith(miss);
    });
    b.appendChild(img);
    const caption = raw.slice(m[0].length).trim();
    if (caption) {
      const cap = document.createElement('div');
      cap.className = 'chat-caption';
      cap.textContent = caption;
      b.appendChild(cap);
    }
  } else {
    b.textContent = raw;
  }
  row.appendChild(b);
  if (ts) {
    const mEl = document.createElement('div');
    mEl.className = 'meta';
    mEl.textContent = ts;
    row.appendChild(mEl);
  }
  chatEl.appendChild(row);
  scrollBottom();
  return b;
}

function appendHerImageBubble(filename, ts) {
  if (!filename) return;
  const imgSrc = '/local-image/' + encodeURIComponent(filename);
  const row = document.createElement('div');
  row.className = 'msg-row assistant';
  const b = document.createElement('div');
  b.className = 'bubble';
  const img = document.createElement('img');
  img.className = 'chat-img';
  img.src = imgSrc;
  img.alt = '江风发来的图片';
  img.addEventListener('click', () => openLightbox(imgSrc));
  img.addEventListener('error', () => {
    const miss = document.createElement('div');
    miss.className = 'chat-caption';
    miss.textContent = '（图片未找到）';
    img.replaceWith(miss);
  });
  b.appendChild(img);
  row.appendChild(b);
  if (ts) {
    const mEl = document.createElement('div');
    mEl.className = 'meta';
    mEl.textContent = ts;
    row.appendChild(mEl);
  }
  chatEl.appendChild(row);
  scrollBottom();
}

function appendSysline(text) {
  const d = document.createElement('div');
  d.className = 'sysline';
  d.textContent = text;
  chatEl.appendChild(d);
  scrollBottom();
}

function startHerBubble() {
  const row = document.createElement('div');
  row.className = 'msg-row assistant';
  const b = document.createElement('div');
  b.className = 'bubble';
  row.appendChild(b);
  chatEl.appendChild(row);
  curBubble = b;
  curBubbleLen = 0;
  turnBubbleCount += 1;
  scrollBottom();
}

function nowHM() {
  const now = new Date();
  return String(now.getHours()).padStart(2, '0') + ':' +
         String(now.getMinutes()).padStart(2, '0');
}

function finishHerBubble(withTime) {
  if (!curBubble) return;
  if (withTime) {
    const m = document.createElement('div');
    m.className = 'meta';
    m.textContent = nowHM();
    curBubble.parentElement.appendChild(m);
  }
  curBubble = null;
  curBubbleLen = 0;
  scrollBottom();
}

function shouldSplitAfter(ch) {
  if (turnBubbleCount >= MAX_TURN_BUBBLES) return false;
  // 后面紧跟右引号/括号/续标点时不拆，防止标点孤立成新泡
  const nextCh = pendingText ? pendingText[0] : '';
  if (nextCh && CLOSING_PUNCT.has(nextCh)) return false;
  // 强情绪句末（？/！/～）满 10 字可自然切泡；普通句号满 16 字才切（短句自动合泡）
  const minLen = STRONG_ENDERS.has(ch) ? 10 : 16;
  if (curBubbleLen < minLen) return false;
  // 只有确认后续仍有实质内容（或尚未收尾）才提前封泡，避免尾句空等
  if (turnFinishing && !pendingText.trim()) return false;
  return true;
}

function clearThinking() {
  if (thinkEl) {
    thinkEl.remove();
    thinkEl = null;
  }
  thinkUntil = 0;
}

function swallowEllipsis() {
  const stripped = pendingText.replace(/^[\n \u3000]+/, '');
  if (!stripped || stripped[0] !== '…') return false;
  const m = pendingText.match(/^[\n \u3000]*[…\u22EF]+[\n \u3000]*/);
  if (!m) return false;
  const rest = pendingText.slice(m[0].length);
  const n = Math.max(1, (m[0].match(/…/g) || []).length);
  const now = performance.now() / 1000;
  thinkStarted = now;
  thinkUntil = now + Math.min(0.8 * n, 2.4);
  if (!rest.trim()) {
    pendingText = '';
    thinkKeep = '…'.repeat(Math.min(n, 3));
  } else {
    pendingText = rest;
    thinkKeep = '';
  }
  return true;
}

function streamTick() {
  const now = performance.now() / 1000;
  if (thinkUntil > 0) {
    if (now < thinkUntil) {
      const phase = Math.floor((now - thinkStarted) / 0.26) % 3;
      if (!thinkEl) {
        thinkEl = document.createElement('div');
        thinkEl.className = 'thinking';
        chatEl.appendChild(thinkEl);
      }
      thinkEl.textContent = THINK_DOTS[phase];
      scrollBottom();
      return;
    }
    clearThinking();
    if (thinkKeep) {
      startHerBubble();
      curBubble.textContent = thinkKeep;
      curBubbleLen = thinkKeep.length;
      finishHerBubble(turnFinishing && !pendingText);
      thinkKeep = '';
      nextBubbleAt = now + 0.5;
      return;
    }
  }
  if (!pendingText) {
    if (turnFinishing) {
      clearThinking();
      if (curBubble) {
        finishHerBubble(true);
      } else if (turnBubbleCount > 0) {
        // 若上一泡在流中间已封但尚未挂时间戳，把时间戳补在最后一只助手气泡上
        const rows = chatEl.querySelectorAll('.msg-row.assistant');
        const lastRow = rows.length ? rows[rows.length - 1] : null;
        if (lastRow && !lastRow.querySelector('.meta')) {
          const m = document.createElement('div');
          m.className = 'meta';
          m.textContent = nowHM();
          lastRow.appendChild(m);
          scrollBottom();
        }
      }
      if (pendingHerImage) {
        const imgFile = pendingHerImage;
        pendingHerImage = '';
        appendHerImageBubble(imgFile, nowHM());
      }
      turnBubbleCount = 0;
      turnFinishing = false;
      setBusy(false);
    }
    return;
  }
  let budget = Math.max(1, Math.floor(pendingText.length / 10));
  while (budget > 0 && pendingText) {
    const ch = pendingText[0];
    if (ch === '\n') {
      pendingText = pendingText.slice(1);
      if (curBubble) {
        if (turnBubbleCount < MAX_TURN_BUBBLES && curBubbleLen >= 2) {
          finishHerBubble(false);
          nextBubbleAt = now + 0.42;
          return;
        }
        // 已到 3 泡上限：改为泡内换行，绝不刷屏
        if (!curBubble.textContent.endsWith('\n')) {
          curBubble.textContent += '\n';
          curBubbleLen += 1;
        }
      }
      continue;
    }
    if (!curBubble) {
      if (now < nextBubbleAt) return;
      if (swallowEllipsis()) return;
      const stripped = pendingText.replace(/^[\n \u3000]+/, '');
      if (stripped.length !== pendingText.length) {
        pendingText = stripped;
        if (!stripped) continue;
        continue;
      }
      startHerBubble();
    }
    pendingText = pendingText.slice(1);
    curBubble.textContent += ch;
    curBubbleLen += 1;
    budget -= 1;
    scrollBottom();
    if (SENT_ENDERS.has(ch) && shouldSplitAfter(ch)) {
      const pause = Math.min(0.42 + curBubbleLen * 0.025, 0.95);
      finishHerBubble(false);
      nextBubbleAt = now + pause;
      return;
    }
  }
}
setInterval(streamTick, 45);

/* ---- 状态刷新 ---- */
function setBusy(on) {
  busy = !!on;
  sendBtn.disabled = busy || !hasKey;
  if (imgBtn) imgBtn.disabled = busy || !hasKey || !visionOn;
  if (pendingUserMsgs.length > 0) {
    if (busy) {
      if (debounceTimer) {
        clearTimeout(debounceTimer);
        debounceTimer = null;
      }
      updateDebounceBar();
    } else if (!debounceTimer) {
      resetDebounceTimer(Boolean(inp && inp.value && inp.value.trim()));
    }
  }
}

function updateHeaderState(d) {
  if (d.emotion) {
    emoPill.textContent = d.emotion;
    if (stageEmoPill) stageEmoPill.textContent = d.emotion;
  }
  if (d.state_text !== undefined) {
    const rawState = d.fsm_state === 'THINKING' ? '在想措辞…'
      : d.fsm_state === 'TALKING' ? '在说话…'
      : d.fsm_state === 'SLEEP' ? '睡着了'
      : (d.state_text || '平静');
    const topLabel = (d.fsm_state === 'THINKING' || d.fsm_state === 'TALKING' || d.fsm_state === 'SLEEP' || !d.state_text)
      ? rawState
      : ('此刻：' + d.state_text);
    stateNote.textContent = topLabel;
    stateNote.title = topLabel;
    if (stageStateNote) {
      stageStateNote.textContent = rawState;
      stageStateNote.title = rawState;
    }
  }
}

function updatePetButton(on) {
  if (!petBtn) return;
  petBtn.textContent = on ? '桌宠：开' : '桌宠：关';
  petBtn.classList.toggle('on', !!on);
}

/* ---- 内置 Live2D 立绘舞台桥接（表情 / 真口型 / 窥屏斜瞄 / 跨区余光 / 省电休眠） ---- */
let stageOn = (() => {
  try { return localStorage.getItem('kawakaze_stage_on') !== '0'; }
  catch (_e) { return true; }
})();
const STAGE_MODEL_KEY = 'kawakaze_stage_model';
const STAGE_MODELS = {
  cubism: {
    src: 'index.html?embedded=1',
    label: '模型：原版',
    title: '当前：原版 Cubism 4 模型（点击切换为自制模型）',
    probe: 'model/kawakaze.model3.json',
  },
  inp: {
    src: 'stage_inp.html?embedded=1',
    label: '模型：自制',
    title: '当前：自制 46 层模型（点击切换为原版模型）',
    probe: 'model_inp/kawakaze_r4.inp',
  },
};
let stageModelMode = (() => {
  try { return localStorage.getItem(STAGE_MODEL_KEY) === 'inp' ? 'inp' : 'cubism'; }
  catch (_e) { return 'cubism'; }
})();
let stageReady = false;
let stageLoadTimer = null;
let stageFallbackUsed = false;
let stageStreamedLip = false;
const latestStageState = { emotion: 'calm', talking: false, sleeping: false };

function updateModelSwitchButton() {
  if (!modelSwitchBtn) return;
  const cfg = STAGE_MODELS[stageModelMode] || STAGE_MODELS.cubism;
  modelSwitchBtn.textContent = cfg.label;
  modelSwitchBtn.title = cfg.title;
  modelSwitchBtn.classList.toggle('on', stageModelMode === 'inp');
}

function fallbackStageModel(failedMode, reason) {
  if (stageFallbackUsed) {
    showToast('立绘模型加载失败：' + (reason || '请检查模型文件'));
    return;
  }
  stageFallbackUsed = true;
  const alt = failedMode === 'inp' ? 'cubism' : 'inp';
  const failedName = failedMode === 'inp' ? '自制模型' : '原版模型';
  const altName = alt === 'inp' ? '自制模型' : '原版模型';
  showToast(failedName + '不可用（' + (reason || '加载失败') + '），已切回' + altName);
  setStageModel(alt, { expandIfClosed: false, persist: true, resetFallback: false });
}

async function setStageModel(mode, opts = {}) {
  const nextMode = (mode === 'inp') ? 'inp' : 'cubism';
  if (opts.resetFallback !== false) stageFallbackUsed = false;
  stageModelMode = nextMode;
  if (opts.persist !== false) {
    try { localStorage.setItem(STAGE_MODEL_KEY, nextMode); } catch (_e) {}
  }
  updateModelSwitchButton();
  if (opts.expandIfClosed && !stageOn) {
    applyStageVisibility(true, true);
  }
  stageReady = false;
  if (stageLoadTimer) {
    clearTimeout(stageLoadTimer);
    stageLoadTimer = null;
  }
  const cfg = STAGE_MODELS[nextMode];
  try {
    const probeRes = await fetch(cfg.probe, { method: 'HEAD', cache: 'no-store' });
    if (!probeRes.ok) {
      if (stageModelMode === nextMode) fallbackStageModel(nextMode, '模型文件缺失');
      return;
    }
  } catch (_e) {
    if (stageModelMode === nextMode) fallbackStageModel(nextMode, '模型资源不可达');
    return;
  }
  if (stageModelMode !== nextMode) return;
  if (stageFrame) {
    stageFrame.src = cfg.src;
  }
  stageLoadTimer = setTimeout(() => {
    stageLoadTimer = null;
    if (!stageReady && stageModelMode === nextMode) {
      fallbackStageModel(nextMode, '加载超时');
    }
  }, 10000);
}

function postToStage(msg) {
  if (!stageFrame || !stageFrame.contentWindow) return;
  try {
    stageFrame.contentWindow.postMessage(msg, location.origin);
  } catch (_e) {}
}

function syncStageState(d) {
  if (!d) return;
  if (d.live2d_emotion) latestStageState.emotion = d.live2d_emotion;
  if (typeof d.talking === 'boolean') latestStageState.talking = d.talking;
  if (typeof d.sleeping === 'boolean') latestStageState.sleeping = d.sleeping;
  if (stageReady) {
    postToStage({
      type: 'state',
      emotion: latestStageState.emotion,
      talking: latestStageState.talking,
      sleeping: latestStageState.sleeping,
    });
  }
}

function applyStageVisibility(on, resizeWin) {
  stageOn = !!on;
  try { localStorage.setItem('kawakaze_stage_on', stageOn ? '1' : '0'); } catch (_e) {}
  if (appRoot) appRoot.classList.toggle('stage-collapsed', !stageOn);
  if (stageBtn) {
    stageBtn.textContent = stageOn ? '立绘：开' : '立绘：关';
    stageBtn.classList.toggle('on', stageOn);
  }
  if (resizeWin && window.kawakaze && window.kawakaze.setStageMode) {
    window.kawakaze.setStageMode(stageOn);
  }
  postToStage({ type: 'pause', paused: !stageOn || document.hidden });
  syncSkyRunning();
  if (stageOn) {
    setTimeout(() => postToStage({ type: 'relayout' }), 180);
  }
}

window.addEventListener('message', (ev) => {
  if (ev.origin !== location.origin) return;
  if (!ev.data || typeof ev.data !== 'object') return;
  if (ev.data.type === 'stage_ready') {
    if (stageLoadTimer) {
      clearTimeout(stageLoadTimer);
      stageLoadTimer = null;
    }
    stageReady = true;
    stageFallbackUsed = false;
    syncStageState(latestStageState);
    postToStage({ type: 'pause', paused: !stageOn || document.hidden });
    setTimeout(() => postToStage({ type: 'relayout' }), 80);
  } else if (ev.data.type === 'stage_error') {
    if (stageLoadTimer) {
      clearTimeout(stageLoadTimer);
      stageLoadTimer = null;
    }
    fallbackStageModel(stageModelMode, ev.data.reason || '初始化失败');
  }
});

setStageModel(stageModelMode, { expandIfClosed: false, persist: false });

document.addEventListener('visibilitychange', () => {
  postToStage({ type: 'pause', paused: !stageOn || document.hidden });
  syncSkyRunning();
});

/* ---- 画框动态天空与天气可视化（时间弧线日月 + 星点 + 软云 + 雨丝 + 飘雪 + 柔雾） ---- */
const SKY_PREVIEWS = [
  null,
  { label: '试看 · 晨晴', hour: 7.5,  kind: 'clear',  desc: '晨晴' },
  { label: '试看 · 午晴', hour: 12.5, kind: 'clear',  desc: '午晴' },
  { label: '试看 · 黄昏多云', hour: 17.75, kind: 'cloudy', desc: '多云' },
  { label: '试看 · 下雨', hour: 15.0, kind: 'rain',   desc: '小雨' },
  { label: '试看 · 雪夜', hour: 22.0, kind: 'snow',   desc: '小雪' },
];
let skyPreviewIdx = 0;
let liveWeather = null;
let skyRafId = 0;
let skyLastTs = 0;
let skyThemeKey = '';
let skyFlashAlpha = 0;
let skyNextFlashIn = 6;

const skyClouds = [
  { x: 0.14, y: 0.10, s: 0.92, v: 0.008, a: 0.72 },
  { x: 0.56, y: 0.07, s: 1.08, v: 0.0055, a: 0.62 },
  { x: 0.84, y: 0.15, s: 0.80, v: 0.010, a: 0.54 },
  { x: 0.36, y: 0.17, s: 0.96, v: 0.0068, a: 0.50 },
  { x: 0.72, y: 0.21, s: 0.75, v: 0.009, a: 0.44 },
];
const skyStars = Array.from({ length: 14 }, (_, i) => ({
  x: ((i * 73 + 19) % 88 + 6) / 100,
  y: ((i * 41 + 11) % 24 + 4) / 100,
  r: (i % 3 === 0) ? 1.55 : 1.05,
  ph: i * 1.37,
}));
const skyDrops = Array.from({ length: 42 }, (_, i) => ({
  x: ((i * 53 + 7) % 100) / 100,
  y: ((i * 29 + 13) % 100) / 100,
  len: 10 + (i % 4) * 3.5,
  v: 0.72 + (i % 5) * 0.11,
  a: 0.24 + (i % 3) * 0.09,
}));
const skyFlakes = Array.from({ length: 24 }, (_, i) => ({
  x: ((i * 61 + 17) % 100) / 100,
  y: ((i * 37 + 5) % 100) / 100,
  r: 1.4 + (i % 3) * 0.75,
  v: 0.07 + (i % 4) * 0.022,
  ph: i * 0.9,
}));

function getSkyEffectiveState() {
  const pv = SKY_PREVIEWS[skyPreviewIdx];
  const now = new Date();
  const realHour = now.getHours() + now.getMinutes() / 60;
  const hour = pv ? pv.hour : realHour;
  const kind = pv ? pv.kind : ((liveWeather && liveWeather.kind) || 'clear');
  const desc = pv ? pv.desc : ((liveWeather && liveWeather.desc) || '');
  let phase = 'night';
  if (hour >= 5.5 && hour < 8.5) phase = 'dawn';
  else if (hour >= 8.5 && hour < 16.8) phase = 'day';
  else if (hour >= 16.8 && hour < 19.2) phase = 'dusk';
  return { hour, phase, kind, desc, pv };
}

function skyEmoji(kind, phase) {
  if (kind === 'storm') return '⛈️';
  if (kind === 'rain') return '🌧️';
  if (kind === 'snow') return '❄️';
  if (kind === 'fog') return '🌫️';
  if (kind === 'overcast' || kind === 'cloudy') return phase === 'night' ? '☁️' : '⛅';
  if (phase === 'night') return '🌙';
  if (phase === 'dawn') return '🌅';
  if (phase === 'dusk') return '🌇';
  return '☀️';
}

function updateWeatherUI() {
  const st = getSkyEffectiveState();
  if (stageFrameWrap) {
    const isOvercast = st.kind === 'overcast' || st.kind === 'rain' || st.kind === 'storm';
    const nextKey = 'sky-' + st.phase + (isOvercast ? ' sky-overcast' : '');
    if (nextKey !== skyThemeKey) {
      skyThemeKey = nextKey;
      stageFrameWrap.classList.remove('sky-dawn', 'sky-day', 'sky-dusk', 'sky-night', 'sky-overcast');
      stageFrameWrap.classList.add('sky-' + st.phase);
      if (isOvercast) stageFrameWrap.classList.add('sky-overcast');
    }
  }
  if (weatherBadge) {
    const icon = skyEmoji(st.kind, st.phase);
    if (st.pv) {
      weatherBadge.textContent = icon + ' ' + st.pv.label;
    } else if (liveWeather && liveWeather.desc) {
      const city = liveWeather.city ? (liveWeather.city + ' · ') : '';
      const t = (typeof liveWeather.temp === 'number') ? (' ' + Math.round(liveWeather.temp) + '°') : '';
      weatherBadge.textContent = icon + ' ' + city + liveWeather.desc + t;
    } else {
      const pTxt = st.phase === 'dawn' ? '清晨'
        : st.phase === 'day' ? '白天'
        : st.phase === 'dusk' ? '傍晚' : '夜晚';
      weatherBadge.textContent = icon + ' ' + pTxt;
    }
  }
}

function setWeatherData(w) {
  if (!w || typeof w !== 'object') return;
  liveWeather = w;
  updateWeatherUI();
}

function drawSoftCloud(ctx, cx, cy, scale, alpha, darkTint) {
  ctx.save();
  ctx.translate(cx, cy);
  ctx.scale(scale, scale);
  ctx.fillStyle = darkTint
    ? ('rgba(182, 202, 218, ' + alpha + ')')
    : ('rgba(255, 255, 255, ' + alpha + ')');
  ctx.beginPath();
  ctx.arc(-18, 3, 12, 0, Math.PI * 2);
  ctx.arc(-2, -4, 16, 0, Math.PI * 2);
  ctx.arc(16, 1, 13, 0, Math.PI * 2);
  ctx.arc(2, 6, 14, 0, Math.PI * 2);
  ctx.fill();
  ctx.restore();
}

function renderSkyFrame(ts) {
  if (!stageOn || document.hidden || !skyCanvas || !stageFrameWrap) {
    skyRafId = 0;
    return;
  }
  const dt = skyLastTs ? Math.min(0.05, Math.max(0.001, (ts - skyLastTs) / 1000)) : 0.016;
  skyLastTs = ts;

  const rect = stageFrameWrap.getBoundingClientRect();
  const w = Math.max(1, Math.round(rect.width));
  const h = Math.max(1, Math.round(rect.height));
  const dpr = Math.min(window.devicePixelRatio || 1, 2);
  if (skyCanvas.width !== Math.round(w * dpr) || skyCanvas.height !== Math.round(h * dpr)) {
    skyCanvas.width = Math.round(w * dpr);
    skyCanvas.height = Math.round(h * dpr);
  }
  const ctx = skyCanvas.getContext('2d');
  if (!ctx) return;
  ctx.setTransform(dpr, 0, 0, dpr, 0, 0);
  ctx.clearRect(0, 0, w, h);

  const st = getSkyEffectiveState();
  updateWeatherUI();
  const tSec = ts / 1000;
  const heavyCloud = st.kind === 'overcast' || st.kind === 'rain' || st.kind === 'storm';

  // 1) 夜晚星点
  if (st.phase === 'night' && !heavyCloud) {
    const starFade = st.kind === 'cloudy' ? 0.45 : 0.9;
    for (const s of skyStars) {
      const tw = (0.35 + 0.65 * (0.5 + 0.5 * Math.sin(tSec * 1.4 + s.ph))) * starFade;
      ctx.fillStyle = 'rgba(236, 246, 255, ' + tw.toFixed(3) + ')';
      ctx.beginPath();
      ctx.arc(s.x * w, s.y * h, s.r, 0, Math.PI * 2);
      ctx.fill();
    }
  }

  // 2) 日 / 月弧线轨迹（东左升 -> 正中顶 -> 西右落，留于头顶天区绝不挡脸）
  const bodyVis = st.kind === 'overcast' ? 0.22
    : (st.kind === 'rain' || st.kind === 'storm') ? 0.12
    : st.kind === 'fog' ? 0.35
    : st.kind === 'cloudy' ? 0.72 : 1.0;

  if (st.phase === 'night') {
    const nightProg = st.hour >= 19 ? (st.hour - 19) / 11 : (st.hour + 5) / 11;
    const p = Math.max(0.05, Math.min(0.95, nightProg));
    const mx = w * (0.16 + 0.68 * p);
    const my = h * (0.19 - Math.sin(Math.PI * p) * 0.095);
    ctx.save();
    ctx.globalAlpha = bodyVis;
    const mg = ctx.createRadialGradient(mx, my, 4, mx, my, 38);
    mg.addColorStop(0, 'rgba(240, 246, 255, 0.55)');
    mg.addColorStop(1, 'rgba(200, 224, 255, 0)');
    ctx.fillStyle = mg;
    ctx.beginPath();
    ctx.arc(mx, my, 38, 0, Math.PI * 2);
    ctx.fill();
    // 柔和弯月（直接用月牙路径绘制，不破坏底层星点）
    ctx.fillStyle = '#f6f8ff';
    ctx.beginPath();
    ctx.arc(mx, my, 12.5, -0.45 * Math.PI, 0.85 * Math.PI, false);
    ctx.arc(mx + 5.2, my - 3.6, 10.2, 0.78 * Math.PI, -0.42 * Math.PI, true);
    ctx.closePath();
    ctx.fill();
    ctx.restore();
  } else {
    const p = Math.max(0.04, Math.min(0.96, (st.hour - 5.5) / 13.7));
    const sx = w * (0.14 + 0.72 * p);
    const sy = h * (0.205 - Math.sin(Math.PI * p) * 0.115);
    ctx.save();
    ctx.globalAlpha = bodyVis;
    const warm = (st.phase === 'dawn' || st.phase === 'dusk');
    const sg = ctx.createRadialGradient(sx, sy, 6, sx, sy, 52);
    sg.addColorStop(0, warm ? 'rgba(255, 226, 178, 0.88)' : 'rgba(255, 250, 225, 0.92)');
    sg.addColorStop(0.42, warm ? 'rgba(255, 198, 146, 0.36)' : 'rgba(255, 240, 196, 0.34)');
    sg.addColorStop(1, 'rgba(255, 240, 200, 0)');
    ctx.fillStyle = sg;
    ctx.beginPath();
    ctx.arc(sx, sy, 52, 0, Math.PI * 2);
    ctx.fill();
    ctx.fillStyle = warm ? 'rgba(255, 214, 152, 0.94)' : 'rgba(255, 248, 212, 0.96)';
    ctx.beginPath();
    ctx.arc(sx, sy, 13.5, 0, Math.PI * 2);
    ctx.fill();
    ctx.restore();
  }

  // 3) 软云层
  const cloudCount = st.kind === 'clear' ? 0
    : st.kind === 'cloudy' ? 3
    : (st.kind === 'fog' ? 2 : 5);
  const darkCloud = st.phase === 'night' || st.kind === 'rain' || st.kind === 'storm';
  for (let i = 0; i < cloudCount; i++) {
    const c = skyClouds[i];
    c.x += c.v * dt;
    if (c.x > 1.24) c.x = -0.24;
    const ca = c.a * (st.phase === 'night' ? 0.42 : 0.78);
    drawSoftCloud(ctx, c.x * w, c.y * h, c.s, ca, darkCloud);
  }

  // 4) 雾气带
  if (st.kind === 'fog') {
    for (let i = 0; i < 3; i++) {
      const fx = ((tSec * (8 + i * 3) + i * 110) % (w + 180)) - 90;
      const fy = h * (0.28 + i * 0.22);
      const fg = ctx.createRadialGradient(fx, fy, 10, fx, fy, 115);
      fg.addColorStop(0, 'rgba(244, 250, 255, 0.28)');
      fg.addColorStop(1, 'rgba(244, 250, 255, 0)');
      ctx.fillStyle = fg;
      ctx.beginPath();
      ctx.ellipse(fx, fy, 120, 34, 0, 0, Math.PI * 2);
      ctx.fill();
    }
  }

  // 5) 下雨 / 雷阵雨丝
  if (st.kind === 'rain' || st.kind === 'storm') {
    const count = st.kind === 'storm' ? 42 : 28;
    ctx.lineCap = 'round';
    ctx.lineWidth = 1.15;
    for (let i = 0; i < count; i++) {
      const d = skyDrops[i];
      d.y += d.v * dt;
      d.x -= d.v * 0.15 * dt;
      if (d.y > 1.05) { d.y = -0.05; d.x = ((i * 53 + tSec * 19) % 100) / 100; }
      if (d.x < -0.05) d.x += 1.1;
      const x0 = d.x * w, y0 = d.y * h;
      ctx.strokeStyle = st.phase === 'night'
        ? ('rgba(195, 226, 255, ' + (d.a * 0.85) + ')')
        : ('rgba(120, 175, 205, ' + d.a + ')');
      ctx.beginPath();
      ctx.moveTo(x0, y0);
      ctx.lineTo(x0 - d.len * 0.22, y0 + d.len);
      ctx.stroke();
    }
    if (st.kind === 'storm') {
      skyNextFlashIn -= dt;
      if (skyNextFlashIn <= 0) {
        skyFlashAlpha = 0.22;
        skyNextFlashIn = 6 + Math.random() * 8;
      }
      if (skyFlashAlpha > 0.005) {
        ctx.fillStyle = 'rgba(235, 246, 255, ' + skyFlashAlpha.toFixed(3) + ')';
        ctx.fillRect(0, 0, w, h);
        skyFlashAlpha *= Math.exp(-dt * 9);
      }
    }
  }

  // 6) 飘雪
  if (st.kind === 'snow') {
    for (const f of skyFlakes) {
      f.y += f.v * dt;
      if (f.y > 1.04) f.y = -0.04;
      const fx = (f.x + Math.sin(tSec * 1.1 + f.ph) * 0.025) * w;
      const fy = f.y * h;
      ctx.fillStyle = 'rgba(255, 255, 255, 0.78)';
      ctx.beginPath();
      ctx.arc(fx, fy, f.r, 0, Math.PI * 2);
      ctx.fill();
    }
  }

  skyRafId = requestAnimationFrame(renderSkyFrame);
}

function syncSkyRunning() {
  const shouldRun = !!(stageOn && !document.hidden && skyCanvas);
  if (shouldRun && !skyRafId) {
    skyLastTs = 0;
    updateWeatherUI();
    skyRafId = requestAnimationFrame(renderSkyFrame);
  } else if (!shouldRun && skyRafId) {
    cancelAnimationFrame(skyRafId);
    skyRafId = 0;
  }
}

if (weatherBadge) {
  weatherBadge.addEventListener('click', () => {
    skyPreviewIdx = (skyPreviewIdx + 1) % SKY_PREVIEWS.length;
    updateWeatherUI();
    const pv = SKY_PREVIEWS[skyPreviewIdx];
    showToast(pv ? ('天色预览：' + pv.label) : '已恢复当地实时天气与时间');
  });
  weatherBadge.addEventListener('contextmenu', async (e) => {
    e.preventDefault();
    skyPreviewIdx = 0;
    updateWeatherUI();
    if (window.kawakaze && window.kawakaze.refreshWeather) {
      const r = await window.kawakaze.refreshWeather();
      if (r && r.ok && r.weather) {
        setWeatherData(r.weather);
        showToast('已刷新：' + r.weather.city + ' · ' + r.weather.desc + ' ' + Math.round(r.weather.temp) + '°C');
      } else {
        showToast((r && r.error) || '天气刷新失败');
      }
    }
  });
}

// 鼠标在右侧聊天区移动时，左侧江风也会平滑轻转余光看过来（约 30fps 节流）
let lastStageCursorAt = 0;
document.addEventListener('mousemove', (e) => {
  const hostBox = stageFrameWrap || stagePane;
  if (!stageOn || !stageReady || !hostBox || document.hidden) return;
  const now = performance.now();
  if (now - lastStageCursorAt < 33) return;
  lastStageCursorAt = now;
  const r = hostBox.getBoundingClientRect();
  if (r.width < 10 || r.height < 10) return;
  const cx = r.left + r.width * 0.5;
  const cy = r.top + r.height * 0.36;
  const dx = (e.clientX - cx) / Math.max(r.width * 1.25, 260);
  const dy = (e.clientY - cy) / Math.max(r.height * 0.85, 280);
  postToStage({
    type: 'cursor',
    nx: Math.max(-1, Math.min(1, dx * 0.85)),
    ny: Math.max(-1, Math.min(1, dy * 0.75)),
  });
});
document.addEventListener('mouseleave', () => {
  if (stageOn && stageReady) postToStage({ type: 'cursor', nx: 0, ny: 0 });
});

// 初始化内置立绘显隐状态
applyStageVisibility(stageOn, false);

/* ---- 接收核心大脑实时事件 ---- */
let peekNoticeShown = false;
function handleDaemonEvent(ev) {
  const { event, data } = ev;
  if (window.KawakazeStore) window.KawakazeStore.applyDaemonEvent(ev);
  if (event === 'embed_backfill' && data) {
    renderBackfillProgress(data);
    if (!data.running && $('keyMask') && $('keyMask').classList.contains('open')) {
      refreshProvidersStatus();
    }
    return;
  }
  if (event === 'game_state' && data) {
    const anyRun = (typeof data.any_running === 'boolean')
      ? data.any_running
      : !!(data.state && data.state.running);
    updateGameButton(anyRun);
    return;
  }
  if (event === 'hello') {
    stageStreamedLip = false;
    // 核心自动重启重连后若不再 busy，清理可能中断的半截流式状态；历史气泡由 applyInit 的 inited 门控幂等保护
    if (data && !data.busy) {
      pendingText = '';
      clearThinking();
      if (curBubble) finishHerBubble(true);
      pendingHerImage = '';
      turnBubbleCount = 0;
      turnFinishing = false;
    }
    applyInit(data);
    syncStageState(data);
  } else if (event === 'peek_notice') {
    peekNoticeShown = true;
    postToStage({ type: 'peek_glance', dir: 1 });
    const appNote = (data && data.app) ? ('（' + data.app + '）') : '';
    appendSysline('（她刚才悄悄瞄了一眼你的屏幕' + appNote + '）');
  } else if (event === 'user_msg') {
    peekNoticeShown = false;
    stageStreamedLip = false;
    const src = data && data.source;
    const content = (data && data.content) || '';
    if (src === 'chat' && consumeLocalEcho(content)) {
      setBusy(true);
    } else {
      appendBubble('user', content, (data.ts || '').slice(11, 16));
      setBusy(true);
    }
  } else if (event === 'chunk') {
    const piece = (data && data.text) || '';
    pendingText += piece;
    if (piece && stageOn && stageReady) {
      if (!stageStreamedLip) {
        stageStreamedLip = true;
        postToStage({ type: 'lip_reset' });
      }
      postToStage({ type: 'lip_chunk', text: piece });
    }
  } else if (event === 'her_done') {
    stageStreamedLip = false;
    if (data && data.peeked && !peekNoticeShown) {
      appendSysline('（她刚才悄悄瞄了一眼你的屏幕）');
    }
    peekNoticeShown = false;
    turnFinishing = true;
    if (data && data.image_file) {
      if (!pendingText && !curBubble && thinkUntil <= 0) {
        appendHerImageBubble(data.image_file, nowHM());
      } else {
        pendingHerImage = data.image_file;
      }
    }
    updateHeaderState(data);
    syncStageState({ live2d_emotion: data && data.live2d_emotion, talking: false });
  } else if (event === 'proactive') {
    if (data && data.peeked) {
      postToStage({ type: 'peek_glance', dir: 1 });
    }
    if (data && data.peeked && !peekNoticeShown) {
      const appNote = data.peek_app ? ('（' + data.peek_app + '）') : '';
      appendSysline('（她刚才悄悄瞄了一眼你的屏幕' + appNote + '）');
    }
    peekNoticeShown = false;
    if (data && data.image_file) {
      appendHerImageBubble(data.image_file, '');
    }
    // 独立创建新气泡，绝不覆盖/破坏正在流式输出的 curBubble 与 pendingText
    const proText = String((data && data.content) || '').trim();
    if (proText) {
      appendBubble('assistant', proText, nowHM());
    }
    updateHeaderState(data);
    syncStageState({ live2d_emotion: data && data.live2d_emotion, talking: false });
    if (proText && stageOn && stageReady && !stageStreamedLip) {
      postToStage({ type: 'lip_reset' });
      postToStage({ type: 'lip_chunk', text: proText });
    }
  } else if (event === 'sysline') {
    if (data.kind === 'err') {
      stageStreamedLip = false;
      pendingText = '';
      clearThinking();
      if (curBubble) finishHerBubble(true);
      pendingHerImage = '';
      turnBubbleCount = 0;
      turnFinishing = false;
      setBusy(false);
    }
    if (data.text) appendSysline(data.text);
  } else if (event === 'pet_state') {
    updateHeaderState(data);
    syncStageState(data);
  } else if (event === 'weather') {
    setWeatherData(data);
  } else if (event === 'meta') {
    applyKeyState(data);
  }
}

function applyKeyState(d) {
  if (!d) return;
  if (typeof d.has_key === 'boolean') hasKey = d.has_key;
  if (typeof d.vision_on === 'boolean') visionOn = d.vision_on;
  if (d.vision_mode) visionMode = d.vision_mode;
  if (d.mode) modeLabel.textContent = d.mode;
  keyLink.style.display = 'inline';
  keyLink.textContent = hasKey ? 'API 设置' : '配置 API Key';

  if (imgBtn) {
    imgBtn.style.display = visionOn ? '' : 'none';
    imgBtn.disabled = busy || !hasKey || !visionOn;
    imgBtn.title = visionOn
      ? ('发图给江风（' + visionMode + ' 模式，支持 Ctrl+V 贴图或拖图）')
      : '未填写火山方舟 API Key，看图功能已禁用';
  }
  if (!visionOn && pendingImage) {
    clearPendingImage();
  }
  inp.disabled = !hasKey;
  sendBtn.disabled = busy || !hasKey;
  if (!hasKey) {
    inp.placeholder = '请先填写 DeepSeek API Key 才能开始聊天…';
  } else {
    inp.placeholder = visionOn
      ? '说点什么…（Ctrl+V 贴图 / Enter 发送）'
      : '说点什么…（Enter 发送）';
  }
}

function openKeyModal() {
  const errEl = $('keyErr');
  const keyInp = $('keyInp');
  const vInp = $('visionKeyInp');
  const clearRow = $('clearVisionRow');
  const clearChk = $('clearVisionChk');
  const cancelBtn = $('keyCancel');
  const tagEl = $('visionStatusTag');
  if (errEl) { errEl.textContent = ''; errEl.style.display = 'none'; }
  if (keyInp) {
    keyInp.value = '';
    keyInp.placeholder = hasKey ? '已配置（留空保持不变）' : 'sk-...（必填，用于对话与记忆）';
  }
  if (vInp) {
    vInp.value = '';
    vInp.placeholder = visionOn ? '已配置（留空保持不变）' : 'ark-...（选填，不填则禁用看图）';
  }
  if (tagEl) tagEl.textContent = visionOn ? '已启用 · 看图' : '选填 · 未启用';
  if (clearRow) clearRow.style.display = visionOn ? 'flex' : 'none';
  if (clearChk) clearChk.checked = false;
  if (cancelBtn) cancelBtn.style.display = hasKey ? '' : 'none';
  $('keyMask').classList.add('open');
  refreshProvidersStatus();
  if (!hasKey && keyInp) keyInp.focus();
  else if (vInp && !visionOn) vInp.focus();
  else if (keyInp) keyInp.focus();
}

let inited = false;
function applyInit(d) {
  if (!d || !d.ok) return;
  if (typeof d.debounce_ms === 'number' && Number.isFinite(d.debounce_ms)) {
    debounceMs = d.debounce_ms;
  }
  applyKeyState(d);
  updateHeaderState(d);
  if (d.weather) setWeatherData(d.weather);
  mobileLink.style.display = d.mobile_url ? 'inline' : 'none';
  if ($('maintBtn')) $('maintBtn').style.display = d.dev_mode ? '' : 'none';
  setBusy(!!d.busy);
  if (!inited) {
    inited = true;
    chatEl.innerHTML = '';
    for (const m of (d.messages || [])) {
      appendBubble(m.role, m.content, (m.ts || '').slice(11, 16));
    }
    if (!d.has_key) openKeyModal();
  }
}

/* ---- 发送、连发防抖合并与输入框自适应 ---- */
function normalizeEchoText(s) {
  return String(s === null || s === undefined ? '' : s)
    .replace(/\r\n?/g, '\n')
    .trim()
    .slice(0, 4000);
}

function consumeLocalEcho(content) {
  const key = normalizeEchoText(content);
  const idx = localEchoQueue.indexOf(key);
  if (idx !== -1) {
    localEchoQueue.splice(idx, 1);
    return true;
  }
  return false;
}

function removeLocalEcho(content) {
  const key = normalizeEchoText(content);
  const idx = localEchoQueue.lastIndexOf(key);
  if (idx !== -1) localEchoQueue.splice(idx, 1);
}

function updateDebounceBar() {
  if (!pendingUserMsgs.length) {
    debounceBar.classList.remove('show');
    return;
  }
  debounceBar.classList.add('show');
  if (busy) {
    debounceText.textContent = '她在回复中，待会儿再发出…';
    flushBtn.disabled = true;
  } else {
    const n = pendingUserMsgs.length;
    debounceText.textContent = n > 1
      ? ('正在等你补充…（已连发 ' + n + ' 条）')
      : '正在等你补充…';
    flushBtn.disabled = false;
  }
}

function clearPendingDebounce() {
  if (debounceTimer) {
    clearTimeout(debounceTimer);
    debounceTimer = null;
  }
  pendingUserMsgs = [];
  updateDebounceBar();
}

function resetDebounceTimer(extended = false) {
  if (debounceTimer) {
    clearTimeout(debounceTimer);
    debounceTimer = null;
  }
  if (!pendingUserMsgs.length || busy) {
    updateDebounceBar();
    return;
  }
  updateDebounceBar();
  const maxWait = Math.max(0, debounceMs);
  const waitMs = extended ? maxWait : Math.min(maxWait, SHORT_DEBOUNCE_MS);
  debounceTimer = setTimeout(() => {
    debounceTimer = null;
    flushPendingUserMsgs();
  }, waitMs);
}

/* ---- 看图附件：Ctrl+V 贴截图 / 拖图 / 选图 + 前端压缩 ---- */
function clearPendingImage() {
  pendingImage = null;
  if (imgPreviewBar) imgPreviewBar.classList.remove('show');
  if (imgPreviewThumb) imgPreviewThumb.src = '';
  if (imgFile) imgFile.value = '';
}

function setPendingImage(dataUrl, name) {
  pendingImage = { dataUrl, name: name || '截图.jpg' };
  if (imgPreviewThumb) imgPreviewThumb.src = dataUrl;
  if (imgPreviewName) imgPreviewName.textContent = pendingImage.name;
  if (imgPreviewBar) imgPreviewBar.classList.add('show');
  if (!visionOn) {
    showToast('提示：请先点底部「API 设置」填火山方舟 API Key 才能让江风看图');
  }
  inp.focus();
}

const MAX_RAW_IMAGE_BYTES = 15 * 1024 * 1024;
const MAX_IMAGE_DATAURL_CHARS = 21 * 1024 * 1024;

function compressImageFile(file) {
  return new Promise((resolve, reject) => {
    const reader = new FileReader();
    reader.onerror = () => reject(new Error('读取图片失败'));
    reader.onload = () => {
      const rawUrl = String(reader.result || '');
      const fallbackOrReject = () => {
        if ((file && file.size > MAX_RAW_IMAGE_BYTES) || rawUrl.length > MAX_IMAGE_DATAURL_CHARS) {
          reject(new Error('图片超过 15MB 上限，无法发送'));
          return;
        }
        resolve(rawUrl);
      };
      const img = new Image();
      img.onerror = fallbackOrReject;
      img.onload = () => {
        try {
          const maxSide = 1280;
          let w = img.naturalWidth || img.width;
          let h = img.naturalHeight || img.height;
          if (Math.max(w, h) > maxSide) {
            const r = maxSide / Math.max(w, h);
            w = Math.max(1, Math.round(w * r));
            h = Math.max(1, Math.round(h * r));
          }
          const cv = document.createElement('canvas');
          cv.width = w;
          cv.height = h;
          const ctx = cv.getContext('2d');
          ctx.fillStyle = '#ffffff';
          ctx.fillRect(0, 0, w, h);
          ctx.drawImage(img, 0, 0, w, h);
          const outUrl = cv.toDataURL('image/jpeg', 0.86);
          if (outUrl.length > MAX_IMAGE_DATAURL_CHARS) {
            reject(new Error('压缩后图片仍超过 15MB 上限，无法发送'));
            return;
          }
          resolve(outUrl);
        } catch (_e) {
          fallbackOrReject();
        }
      };
      img.src = rawUrl;
    };
    reader.readAsDataURL(file);
  });
}

async function attachImageFile(file) {
  if (!file || !String(file.type || '').startsWith('image/')) return;
  if (!visionOn) {
    showToast('未填写火山 API Key，看图功能已禁用（可在底部「API 设置」补填）');
    return;
  }
  try {
    const dataUrl = await compressImageFile(file);
    if (!dataUrl || !dataUrl.startsWith('data:image/') || dataUrl.length > MAX_IMAGE_DATAURL_CHARS) {
      showToast('图片超过 15MB 上限，无法发送');
      return;
    }
    setPendingImage(dataUrl, file.name || '剪贴板截图.jpg');
  } catch (err) {
    showToast((err && err.message) || '图片读取失败');
  }
}

if (imgBtn && imgFile) {
  imgBtn.addEventListener('click', () => {
    if (busy || !hasKey || !visionOn) return;
    imgFile.click();
  });
  imgFile.addEventListener('change', () => {
    if (imgFile.files && imgFile.files[0]) attachImageFile(imgFile.files[0]);
  });
}
if (imgPreviewClear) {
  imgPreviewClear.addEventListener('click', clearPendingImage);
}
window.addEventListener('paste', (e) => {
  const items = e.clipboardData && e.clipboardData.items;
  if (!items) return;
  for (let i = 0; i < items.length; i++) {
    if (items[i].type && items[i].type.startsWith('image/')) {
      const f = items[i].getAsFile();
      if (f) {
        e.preventDefault();
        attachImageFile(f);
        return;
      }
    }
  }
});
let dragDepth = 0;
window.addEventListener('dragenter', (e) => {
  e.preventDefault();
  if (!visionOn) return;
  if (e.dataTransfer && Array.from(e.dataTransfer.types || []).includes('Files')) {
    dragDepth += 1;
    if (dropOverlay) dropOverlay.classList.add('show');
  }
});
window.addEventListener('dragover', (e) => {
  e.preventDefault();
});
window.addEventListener('dragleave', () => {
  dragDepth = Math.max(0, dragDepth - 1);
  if (dragDepth === 0 && dropOverlay) dropOverlay.classList.remove('show');
});
window.addEventListener('drop', (e) => {
  e.preventDefault();
  dragDepth = 0;
  if (dropOverlay) dropOverlay.classList.remove('show');
  const files = e.dataTransfer && e.dataTransfer.files;
  if (files && files.length) {
    for (let i = 0; i < files.length; i++) {
      if (files[i].type && files[i].type.startsWith('image/')) {
        attachImageFile(files[i]);
        break;
      }
    }
  }
});
if (lightbox) {
  lightbox.addEventListener('click', () => lightbox.classList.remove('open'));
}

async function sendToDaemon(text, isOptimistic, imageDataUrl) {
  const normalized = normalizeEchoText(text);
  if (!normalized && !imageDataUrl) return false;
  if (isOptimistic && !imageDataUrl) localEchoQueue.push(normalized);
  setBusy(true);
  try {
    const payload = imageDataUrl ? { text: normalized, image: imageDataUrl } : normalized;
    const res = await window.kawakaze.send(payload);
    if (!res || !res.ok) {
      if (isOptimistic && !imageDataUrl) removeLocalEcho(normalized);
      setBusy(false);
      const reason = (res && res.error) ? ('：' + res.error) : '';
      showToast('发送失败' + reason);
      appendSysline('（消息发送失败' + reason + '）');
      return false;
    }
    return true;
  } catch (_e) {
    if (isOptimistic && !imageDataUrl) removeLocalEcho(normalized);
    setBusy(false);
    showToast('发送失败：连接核心异常');
    appendSysline('（消息发送失败：连接核心异常，请稍后重试）');
    return false;
  }
}

async function flushPendingUserMsgs() {
  if (debounceTimer) {
    clearTimeout(debounceTimer);
    debounceTimer = null;
  }
  if (!pendingUserMsgs.length || busy) {
    updateDebounceBar();
    return;
  }
  const merged = pendingUserMsgs.join('\n').trim();
  pendingUserMsgs = [];
  updateDebounceBar();
  if (!merged) return;
  const ok = await sendToDaemon(merged, true);
  if (!ok) {
    inp.value = inp.value ? (merged + '\n' + inp.value) : merged;
    fitInput();
  }
}

function fitInput() {
  inp.style.height = 'auto';
  const nextH = Math.min(inp.scrollHeight, 120);
  inp.style.height = nextH + 'px';
  inp.style.overflowY = inp.scrollHeight > 120 ? 'auto' : 'hidden';
}
inp.addEventListener('input', () => {
  fitInput();
  if (pendingUserMsgs.length > 0 && !busy) {
    resetDebounceTimer(true);
  }
});
inp.addEventListener('compositionupdate', () => {
  if (pendingUserMsgs.length > 0 && !busy) {
    resetDebounceTimer(true);
  }
});
inp.addEventListener('keydown', (e) => {
  const isTypingKey = (
    e.isComposing
    || e.keyCode === 229
    || (
      !e.ctrlKey && !e.altKey && !e.metaKey
      && e.key !== 'Enter' && e.key !== 'Escape' && e.key !== 'Tab'
      && e.key !== 'Shift' && e.key !== 'Control' && e.key !== 'Alt'
      && e.key !== 'Meta' && e.key !== 'CapsLock'
    )
  );
  if (isTypingKey && pendingUserMsgs.length > 0 && !busy) {
    resetDebounceTimer(true);
  }
  if (e.isComposing || e.keyCode === 229) return;
  if (e.key === 'Enter' && !e.shiftKey) {
    e.preventDefault();
    doSend({ immediate: e.ctrlKey });
  }
});
sendBtn.addEventListener('click', () => doSend({ immediate: false }));
flushBtn.addEventListener('click', () => flushPendingUserMsgs());

async function doSend(opts) {
  const immediate = !!(opts && opts.immediate);
  if (busy) return;
  if (!hasKey) {
    openKeyModal();
    return;
  }
  const text = inp.value.trim();

  // 带图片发送：始终立即直发（如有防抖队列文本一并拼上）
  if (pendingImage) {
    const imgToSend = pendingImage;
    let combined = text;
    if (pendingUserMsgs.length > 0) {
      const prev = pendingUserMsgs.join('\n').trim();
      combined = combined ? (prev + '\n' + combined) : prev;
      clearPendingDebounce();
    }
    inp.value = '';
    fitInput();
    clearPendingImage();
    const ok = await sendToDaemon(combined, false, imgToSend.dataUrl);
    if (!ok) {
      // 发送失败恢复图片预览与输入，防截图丢失
      setPendingImage(imgToSend.dataUrl, imgToSend.name);
      if (combined) { inp.value = combined; fitInput(); }
    }
    return;
  }

  if (!text) {
    if (immediate && pendingUserMsgs.length > 0) {
      await flushPendingUserMsgs();
    }
    return;
  }
  inp.value = '';
  fitInput();

  const skipDebounce = immediate || debounceMs <= 0 || text.startsWith('特批');
  if (skipDebounce) {
    if (pendingUserMsgs.length > 0) {
      appendBubble('user', text, nowHM());
      pendingUserMsgs.push(text);
      await flushPendingUserMsgs();
    } else {
      const ok = await sendToDaemon(text, false);
      if (!ok) {
        inp.value = inp.value ? (text + '\n' + inp.value) : text;
        fitInput();
      }
    }
    return;
  }

  // 打字感知动态防抖：先入 550ms 短窗口，未续打直发，检测到输入自动延长至 debounceMs
  appendBubble('user', text, nowHM());
  pendingUserMsgs.push(text);
  resetDebounceTimer(false);
}

/* ---- 记忆库抽屉 ---- */
let writingDiary = false;

const ARC_SLOT_LABELS = {
  morning: '上午',
  afternoon: '下午',
  evening: '晚上',
};

const ARC_STATUS_META = {
  done: { label: '已过', rowCls: 'arc-done', badgeCls: 'arc-badge-done' },
  doing: { label: '这会儿', rowCls: 'arc-doing', badgeCls: 'arc-badge-doing' },
  pending: { label: '待做', rowCls: 'arc-pending', badgeCls: 'arc-badge-pending' },
};

function buildDailyArcCard(arc) {
  if (!arc || !Array.isArray(arc.items) || !arc.items.length) return null;
  const card = document.createElement('div');
  card.className = 'arc-card';

  const head = document.createElement('div');
  head.className = 'arc-head';
  const title = document.createElement('span');
  title.className = 'arc-title';
  title.textContent = '今日安排';
  head.appendChild(title);
  if (arc.date) {
    const dt = document.createElement('span');
    dt.className = 'arc-date';
    dt.textContent = String(arc.date);
    head.appendChild(dt);
  }
  card.appendChild(head);

  const listEl = document.createElement('div');
  listEl.className = 'arc-list';
  for (const it of arc.items) {
    if (!it || typeof it !== 'object') continue;
    const st = ARC_STATUS_META[it.status] || ARC_STATUS_META.pending;
    const row = document.createElement('div');
    row.className = 'arc-row ' + st.rowCls;

    const slotEl = document.createElement('span');
    slotEl.className = 'arc-slot';
    slotEl.textContent = ARC_SLOT_LABELS[it.slot] || String(it.slot || '');
    row.appendChild(slotEl);

    const mainEl = document.createElement('div');
    mainEl.className = 'arc-main';
    const planEl = document.createElement('div');
    planEl.className = 'arc-plan';
    planEl.textContent = String(it.plan || '');
    mainEl.appendChild(planEl);
    const noteText = String(it.note || '').trim();
    if (noteText) {
      const noteEl = document.createElement('div');
      noteEl.className = 'arc-note';
      noteEl.textContent = noteText;
      mainEl.appendChild(noteEl);
    }
    row.appendChild(mainEl);

    const badge = document.createElement('span');
    badge.className = 'arc-badge ' + st.badgeCls;
    badge.textContent = st.label;
    row.appendChild(badge);

    listEl.appendChild(row);
  }
  if (!listEl.childNodes.length) return null;
  card.appendChild(listEl);
  return card;
}

async function handleWriteDiary() {
  if (writingDiary) return;
  writingDiary = true;
  renderMemory();
  try {
    const res = await window.kawakaze.writeDiary();
    if (res && res.ok) {
      try {
        memData = await window.kawakaze.getMemory();
      } catch (_e) {
        if (memData && res.entry) {
          memData.diary_has_today = true;
          memData.diaries = [res.entry].concat(Array.isArray(memData.diaries) ? memData.diaries : []);
        }
      }
      showToast('今天的日记写好了');
    } else {
      const errMsg = (res && res.error) ? String(res.error) : '写日记失败，请稍后再试';
      showToast(errMsg);
    }
  } catch (_e) {
    showToast('写日记失败：连接核心异常');
  } finally {
    writingDiary = false;
    renderMemory();
  }
}

function renderDiaryTab(body) {
  const diaryOn = memData.diary_on !== false;
  const hasToday = !!memData.diary_has_today;

  if (diaryOn) {
    const bar = document.createElement('div');
    bar.className = 'diary-bar';

    const hint = document.createElement('span');
    hint.className = 'diary-bar-hint';
    hint.textContent = hasToday ? '今天的这一页已经落笔' : '每晚 23 点后会自动记一笔';
    bar.appendChild(hint);

    if (!hasToday) {
      const btn = document.createElement('button');
      btn.type = 'button';
      btn.className = 'diary-write-btn';
      btn.disabled = writingDiary;
      btn.textContent = writingDiary ? '正在写…' : '写今日日记';
      btn.addEventListener('click', handleWriteDiary);
      bar.appendChild(btn);
    } else {
      const tag = document.createElement('span');
      tag.className = 'diary-today-tag';
      tag.textContent = '今日已记';
      bar.appendChild(tag);
    }
    body.appendChild(bar);
  }

  const list = Array.isArray(memData.diaries) ? memData.diaries : [];
  if (!list.length) {
    const empty = document.createElement('div');
    empty.className = 'card diary-empty';
    empty.textContent = diaryOn
      ? '还没有日记，每晚 23 点后她会自己记一笔。'
      : '还没有日记。';
    body.appendChild(empty);
    return;
  }

  for (const entry of list) {
    if (!entry || typeof entry !== 'object') continue;
    const card = document.createElement('div');
    card.className = 'diary-card';

    const head = document.createElement('div');
    head.className = 'diary-head';

    const dateWrap = document.createElement('div');
    dateWrap.className = 'diary-date-wrap';
    const dateEl = document.createElement('span');
    dateEl.className = 'diary-date';
    dateEl.textContent = String(entry.date || '');
    dateWrap.appendChild(dateEl);
    if (entry.weekday) {
      const wdEl = document.createElement('span');
      wdEl.className = 'diary-weekday';
      wdEl.textContent = String(entry.weekday);
      dateWrap.appendChild(wdEl);
    }
    head.appendChild(dateWrap);

    if (entry.mood) {
      const moodEl = document.createElement('span');
      moodEl.className = 'diary-mood';
      moodEl.textContent = String(entry.mood);
      head.appendChild(moodEl);
    }
    card.appendChild(head);

    const titleText = String(entry.title || '').trim();
    if (titleText) {
      const titleEl = document.createElement('div');
      titleEl.className = 'diary-title';
      titleEl.textContent = titleText;
      card.appendChild(titleEl);
    }

    const contentEl = document.createElement('div');
    contentEl.className = 'diary-content';
    contentEl.textContent = String(entry.content || '');
    card.appendChild(contentEl);

    const imgs = Array.isArray(entry.images)
      ? entry.images.filter((fn) => {
          if (typeof fn !== 'string') return false;
          const s = fn.trim();
          return /^[A-Za-z0-9._-]+$/.test(s) && !s.includes('..');
        })
      : [];
    if (imgs.length) {
      const imgWrap = document.createElement('div');
      imgWrap.className = 'diary-imgs';
      for (const fname of imgs) {
        const imgSrc = '/local-image/' + encodeURIComponent(fname.trim());
        const img = document.createElement('img');
        img.className = 'diary-thumb';
        img.src = imgSrc;
        img.alt = '日记配图';
        img.loading = 'lazy';
        img.addEventListener('click', () => openLightbox(imgSrc));
        img.addEventListener('error', () => {
          img.remove();
          if (!imgWrap.children.length) imgWrap.remove();
        });
        imgWrap.appendChild(img);
      }
      card.appendChild(imgWrap);
    }

    const msgCount = Number(entry.msg_count) || 0;
    if (msgCount > 0) {
      const foot = document.createElement('div');
      foot.className = 'diary-foot';
      foot.textContent = '聊了 ' + msgCount + ' 句';
      card.appendChild(foot);
    }

    body.appendChild(card);
  }
}

async function fetchEvolveData(silent) {
  if (!window.kawakaze || !window.kawakaze.getEvolve) return;
  evolveLoading = true;
  if (!silent && curTab === 'evolve') renderMemory();
  try {
    const res = await window.kawakaze.getEvolve();
    if (res && res.ok) {
      evolveData = res;
    } else if (!evolveData) {
      evolveData = res || { ok: false };
    }
  } catch (_e) {
    if (!evolveData) evolveData = { ok: false, error: '连接核心异常' };
  } finally {
    evolveLoading = false;
    if (curTab === 'evolve') renderMemory();
  }
}

async function handleRunEvolve() {
  if (evolveBusy || !window.kawakaze || !window.kawakaze.runEvolve) return;
  evolveBusy = true;
  renderMemory();
  try {
    const res = await window.kawakaze.runEvolve({ bootstrap: false, force: true });
    if (res && res.payload && res.payload.ok) {
      evolveData = res.payload;
    } else if (window.kawakaze.getEvolve) {
      try {
        const fresh = await window.kawakaze.getEvolve();
        if (fresh && fresh.ok) evolveData = fresh;
      } catch (_e) {}
    }
    if (res && res.ok) {
      const r = res.result || {};
      if (r.changed) {
        const n = Number(r.ops_applied) || 0;
        showToast(n > 0 ? ('关系札记已更新（变动 ' + n + ' 处）') : '关系札记已更新');
      } else {
        showToast('复盘完成，暂时没有新变动');
      }
    } else {
      showToast((res && res.error) ? String(res.error) : '复盘失败，请稍后再试');
    }
  } catch (_e) {
    showToast('复盘失败：连接核心异常');
  } finally {
    evolveBusy = false;
    renderMemory();
  }
}

async function handleRollbackEvolve() {
  if (evolveBusy || !window.kawakaze || !window.kawakaze.rollbackEvolve) return;
  evolveBusy = true;
  renderMemory();
  try {
    const res = await window.kawakaze.rollbackEvolve();
    if (res && res.payload && res.payload.ok) {
      evolveData = res.payload;
    } else if (window.kawakaze.getEvolve) {
      try {
        const fresh = await window.kawakaze.getEvolve();
        if (fresh && fresh.ok) evolveData = fresh;
      } catch (_e) {}
    }
    if (res && res.ok) {
      showToast('已回滚到上一版关系札记');
    } else {
      showToast((res && res.error) ? String(res.error) : '没有可回滚的历史版本');
    }
  } catch (_e) {
    showToast('回滚失败：连接核心异常');
  } finally {
    evolveBusy = false;
    renderMemory();
  }
}

async function handleDropEvolveItem(section, itemId) {
  if (evolveBusy || !section || !itemId || !window.kawakaze || !window.kawakaze.dropEvolveItem) return;
  evolveBusy = true;
  renderMemory();
  try {
    const res = await window.kawakaze.dropEvolveItem(section, itemId);
    if (res && res.payload && res.payload.ok) {
      evolveData = res.payload;
    } else if (window.kawakaze.getEvolve) {
      try {
        const fresh = await window.kawakaze.getEvolve();
        if (fresh && fresh.ok) evolveData = fresh;
      } catch (_e) {}
    }
    if (res && res.ok) {
      showToast(res.changed === false ? '这条记录已经不在了' : '已删去这条关系札记');
    } else {
      showToast((res && res.error) ? String(res.error) : '删除失败，请稍后再试');
    }
  } catch (_e) {
    showToast('删除失败：连接核心异常');
  } finally {
    evolveBusy = false;
    renderMemory();
  }
}

function renderEvolveListSection(body, title, sectionKey, items) {
  const sec = document.createElement('div');
  sec.className = 'evolve-section';

  const head = document.createElement('div');
  head.className = 'evolve-sec-head';
  const titleEl = document.createElement('span');
  titleEl.className = 'evolve-sec-title';
  titleEl.textContent = title;
  head.appendChild(titleEl);
  const cntEl = document.createElement('span');
  cntEl.className = 'evolve-sec-count';
  cntEl.textContent = String(items.length) + ' 条';
  head.appendChild(cntEl);
  sec.appendChild(head);

  if (!items.length) {
    const empty = document.createElement('div');
    empty.className = 'evolve-sec-empty';
    empty.textContent = '（暂无）';
    sec.appendChild(empty);
    body.appendChild(sec);
    return;
  }

  for (const it of items) {
    if (!it || typeof it !== 'object') continue;
    const textVal = String(it.text || it.content || '').trim();
    if (!textVal) continue;
    const itemId = String(it.id || '').trim();

    const row = document.createElement('div');
    row.className = 'evolve-item';

    const main = document.createElement('div');
    main.className = 'evolve-item-main';
    const txtEl = document.createElement('div');
    txtEl.className = 'evolve-item-text';
    txtEl.textContent = textVal;
    main.appendChild(txtEl);

    const subParts = [];
    const sinceStr = String(it.since || '').trim();
    const whyStr = String(it.why || '').trim();
    if (sinceStr) subParts.push(sinceStr.slice(0, 16));
    if (whyStr) subParts.push(whyStr);
    if (subParts.length) {
      const subEl = document.createElement('div');
      subEl.className = 'evolve-item-sub';
      subEl.textContent = subParts.join(' · ');
      main.appendChild(subEl);
    }
    row.appendChild(main);

    if (itemId) {
      const delBtn = document.createElement('button');
      delBtn.type = 'button';
      delBtn.className = 'evolve-del-btn';
      delBtn.title = '删除这一条';
      delBtn.disabled = evolveBusy;
      delBtn.textContent = '×';
      delBtn.addEventListener('click', () => handleDropEvolveItem(sectionKey, itemId));
      row.appendChild(delBtn);
    }

    sec.appendChild(row);
  }

  body.appendChild(sec);
}

function renderEvolveTab(body) {
  if (!evolveData) {
    const loading = document.createElement('div');
    loading.className = 'card evolve-empty';
    loading.textContent = evolveLoading ? '加载关系札记中…' : '正在读取关系札记…';
    body.appendChild(loading);
    if (!evolveLoading) fetchEvolveData(false);
    return;
  }
  if (evolveData.ok === false) {
    const errCard = document.createElement('div');
    errCard.className = 'card evolve-empty';
    errCard.textContent = '读取关系札记失败：' + String(evolveData.error || '未知错误');
    body.appendChild(errCard);
    return;
  }

  const data = (evolveData.data && typeof evolveData.data === 'object') ? evolveData.data : {};
  const imp = (evolveData.impression && typeof evolveData.impression === 'object') ? evolveData.impression : {};
  const impLabel = String(imp.label || (memData && memData.impression && memData.impression.label) || '').trim();
  const trendText = String(imp.trend_text || '').trim();
  const updatedRaw = String(data.updated_at || data.last_reflect_at || '').trim();
  const updatedStr = updatedRaw ? updatedRaw.slice(0, 16) : '';

  // 顶部信息栏 + 操作按钮（严禁数值进度条）
  const bar = document.createElement('div');
  bar.className = 'evolve-bar';

  const meta = document.createElement('div');
  meta.className = 'evolve-meta';

  const metaTop = document.createElement('div');
  metaTop.className = 'evolve-meta-top';
  const lbl = document.createElement('span');
  lbl.className = 'evolve-imp-label';
  lbl.textContent = impLabel ? ('关系底色：' + impLabel) : '关系札记';
  metaTop.appendChild(lbl);
  if (trendText) {
    const pill = document.createElement('span');
    pill.className = 'evolve-trend-pill';
    pill.textContent = trendText;
    metaTop.appendChild(pill);
  }
  meta.appendChild(metaTop);

  const upd = document.createElement('div');
  upd.className = 'evolve-updated';
  const updParts = [];
  if (updatedStr) updParts.push('更新于 ' + updatedStr);
  if (evolveData.enabled === false) updParts.push('自动复盘已关闭');
  upd.textContent = updParts.length ? updParts.join(' · ') : '随相处点滴慢慢沉淀';
  meta.appendChild(upd);
  bar.appendChild(meta);

  const actions = document.createElement('div');
  actions.className = 'evolve-actions';

  const rbBtn = document.createElement('button');
  rbBtn.type = 'button';
  rbBtn.className = 'evolve-btn';
  rbBtn.disabled = evolveBusy;
  rbBtn.textContent = '回滚上一版';
  rbBtn.addEventListener('click', handleRollbackEvolve);
  actions.appendChild(rbBtn);

  const runBtn = document.createElement('button');
  runBtn.type = 'button';
  runBtn.className = 'evolve-btn primary';
  runBtn.disabled = evolveBusy;
  runBtn.textContent = evolveBusy ? '复盘中…' : '立刻复盘';
  runBtn.addEventListener('click', handleRunEvolve);
  actions.appendChild(runBtn);

  bar.appendChild(actions);
  body.appendChild(bar);

  const rel = (data.relationship && typeof data.relationship === 'object') ? data.relationship : {};
  const stance = String(rel.stance || '').trim();
  const rawNicks = Array.isArray(rel.nicknames) ? rel.nicknames : [];
  const nicknames = rawNicks.map((n) => {
    if (typeof n === 'string') return { key: n.trim(), label: n.trim() };
    if (n && typeof n === 'object') {
      const text = String(n.text || n.name || n.label || n.id || '').trim();
      const key = String(n.id || text).trim();
      return { key, label: text };
    }
    return { key: '', label: '' };
  }).filter((n) => n.label);

  const rubbedOff = Array.isArray(data.rubbed_off) ? data.rubbed_off : [];
  const softExceptions = Array.isArray(data.soft_exceptions) ? data.soft_exceptions : [];
  const tacitRules = Array.isArray(data.tacit_rules) ? data.tacit_rules : [];

  const hasContent = !!(stance || nicknames.length || rubbedOff.length || softExceptions.length || tacitRules.length);
  if (!evolveData.exists && !hasContent) {
    const empty = document.createElement('div');
    empty.className = 'card evolve-empty';
    empty.textContent = '还没有沉淀出关系札记，可点上方「立刻复盘」或等后台自动整理。';
    body.appendChild(empty);
    return;
  }

  // 1. 关系定调与称呼
  const relSec = document.createElement('div');
  relSec.className = 'evolve-section';
  const relHead = document.createElement('div');
  relHead.className = 'evolve-sec-head';
  const relTitle = document.createElement('span');
  relTitle.className = 'evolve-sec-title';
  relTitle.textContent = '关系定调与称呼';
  relHead.appendChild(relTitle);
  if (nicknames.length) {
    const nickCnt = document.createElement('span');
    nickCnt.className = 'evolve-sec-count';
    nickCnt.textContent = String(nicknames.length) + ' 个称呼';
    relHead.appendChild(nickCnt);
  }
  relSec.appendChild(relHead);

  if (stance) {
    const stEl = document.createElement('div');
    stEl.className = 'evolve-stance';
    stEl.textContent = stance;
    relSec.appendChild(stEl);
  }
  if (nicknames.length) {
    const nWrap = document.createElement('div');
    nWrap.className = 'evolve-nicks';
    for (const nk of nicknames) {
      const chip = document.createElement('span');
      chip.className = 'evolve-nick-chip';
      const txt = document.createElement('span');
      txt.textContent = nk.label;
      chip.appendChild(txt);
      const del = document.createElement('button');
      del.type = 'button';
      del.className = 'evolve-del-btn';
      del.title = '移除这个称呼';
      del.disabled = evolveBusy;
      del.textContent = '×';
      del.addEventListener('click', () => handleDropEvolveItem('nicknames', nk.key));
      chip.appendChild(del);
      nWrap.appendChild(chip);
    }
    relSec.appendChild(nWrap);
  }
  if (!stance && !nicknames.length) {
    const emptyRel = document.createElement('div');
    emptyRel.className = 'evolve-sec-empty';
    emptyRel.textContent = '（暂未落笔）';
    relSec.appendChild(emptyRel);
  }
  body.appendChild(relSec);

  // 2. 被他带偏的小习惯
  renderEvolveListSection(body, '被他带偏的小习惯', 'rubbed_off', rubbedOff);
  // 3. 只对他破的例
  renderEvolveListSection(body, '只对他破的例', 'soft_exceptions', softExceptions);
  // 4. 相处默契与分寸
  renderEvolveListSection(body, '相处默契与分寸', 'tacit_rules', tacitRules);
}

let memShowRetired = false;
let memConfirmCtx = null;

function openMemConfirm(opts) {
  memConfirmCtx = opts || null;
  const mask = $('memConfirmMask');
  if (!mask || !memConfirmCtx) return;
  $('memConfirmTitle').textContent = opts.title || '确认操作';
  $('memConfirmDesc').textContent = opts.desc || '请填写原因（将写入审计留痕，永不删除原始对话）。';
  const editWrap = $('memConfirmEditWrap');
  const feelWrap = $('memConfirmFeelWrap');
  if (opts.mode === 'edit') {
    editWrap.style.display = 'block';
    $('memConfirmVal').value = opts.initialValue || '';
    if (opts.kind === 'episodic') {
      feelWrap.style.display = 'block';
      $('memConfirmFeel').value = opts.initialFeeling || '';
    } else {
      feelWrap.style.display = 'none';
    }
  } else {
    editWrap.style.display = 'none';
  }
  $('memConfirmReason').value = '';
  $('memConfirmErr').style.display = 'none';
  $('memConfirmErr').textContent = '';
  mask.classList.add('open');
  if (opts.mode === 'edit') $('memConfirmVal').focus();
  else $('memConfirmReason').focus();
}

async function reloadMemoryData() {
  if (!window.kawakaze || !window.kawakaze.getMemory) return;
  const mRes = await window.kawakaze.getMemory({ includeRetired: memShowRetired }).catch(() => null);
  if (mRes) memData = mRes;
  renderMemory();
}

async function toggleMemoryRevisionsBox(card, kind, keyOrId) {
  const existing = card.querySelector('.mem-rev-box');
  if (existing) {
    existing.remove();
    return;
  }
  const box = document.createElement('div');
  box.className = 'mem-rev-box';
  box.textContent = '加载原话出处与修改历史中…';
  card.appendChild(box);
  if (!window.kawakaze || !window.kawakaze.getMemoryRevisions) {
    box.textContent = '暂不支持查询历史';
    return;
  }
  const req = kind === 'episodic' ? { kind: 'episodic', id: keyOrId } : { kind: 'profile', key: keyOrId };
  const res = await window.kawakaze.getMemoryRevisions(req).catch(() => null);
  if (!res || !res.ok) {
    box.textContent = '读取失败';
    return;
  }
  const parts = [];
  if (res.sources && res.sources.length) {
    const srcLines = res.sources.map((s) => {
      const who = s.role === 'user' ? '他' : (s.role === 'assistant' ? '她' : s.role);
      return `· [${esc(s.ts || '')}] ${esc(who)}：${esc(s.content || '')}`;
    }).join('<br>');
    parts.push(`<strong>原始对话出处：</strong><br>${srcLines}`);
  } else if (kind === 'episodic') {
    parts.push('<strong>原始对话出处：</strong>（无关联原话 ID）');
  }
  if (res.revisions && res.revisions.length) {
    const revLines = res.revisions.map((rv) => {
      const oldS = rv.old_value ? `「${esc(rv.old_value)}」` : '（空）';
      const newS = rv.new_value ? `「${esc(rv.new_value)}」` : '（已退役）';
      const qS = rv.source_quote ? ` · 依据/原因：${esc(rv.source_quote)}` : '';
      return `· [${esc(rv.changed_at)}] ${esc(rv.op)}：${oldS} → ${newS}${qS}`;
    }).join('<br>');
    parts.push(`<strong>修改/留痕历史：</strong><br>${revLines}`);
  } else {
    parts.push('<strong>修改/留痕历史：</strong>（暂无修改记录）');
  }
  box.innerHTML = parts.join('<div style="margin-top:6px;"></div>');
}

function renderMemory() {
  const body = $('memBody');
  body.innerHTML = '';
  const impLabel = (memData && memData.impression && memData.impression.label)
    || (evolveData && evolveData.impression && evolveData.impression.label)
    || '';
  $('memTitle').textContent = '记忆库' + (impLabel ? (' · 底色：' + impLabel) : '');
  const tb = $('memToolbar');
  if (tb) tb.style.display = (curTab === 'profiles' || curTab === 'episodic') ? 'flex' : 'none';

  if (curTab === 'evolve') {
    renderEvolveTab(body);
    return;
  }
  if (!memData) return;

  if (curTab === 'diary') {
    renderDiaryTab(body);
    return;
  }

  let hasArc = false;
  if (curTab === 'solitary') {
    const arcCard = buildDailyArcCard(memData.daily_arc);
    if (arcCard) {
      body.appendChild(arcCard);
      hasArc = true;
    }
  }

  const list = memData[curTab] || [];
  if (!list.length && !(memShowRetired && (curTab === 'profiles' || curTab === 'episodic'))) {
    const empty = document.createElement('div');
    empty.className = 'card';
    empty.textContent = hasArc ? '（暂无独处记录）' : '（暂无记录）';
    body.appendChild(empty);
    return;
  }
  for (const item of list) {
    const card = document.createElement('div');
    card.className = 'card';
    if (curTab === 'profiles') {
      card.innerHTML = '<strong>' + esc(item.key) + '</strong>：' + esc(item.value) +
        '<div class="card-sub">置信度 ' + esc(item.confidence) + (item.updated_at ? (' · 更新 ' + esc(item.updated_at)) : '') + '</div>';
      const ops = document.createElement('div');
      ops.className = 'mem-ops';
      const bEdit = document.createElement('button');
      bEdit.className = 'mem-btn';
      bEdit.textContent = '编辑';
      bEdit.addEventListener('click', () => openMemConfirm({
        mode: 'edit', kind: 'profile', key: item.key,
        initialValue: item.value, confidence: item.confidence,
        title: '编辑画像：' + item.key,
        desc: '修改画像前需填写修改原因，原值与原因会自动记入 profile_revisions。',
      }));
      const bDel = document.createElement('button');
      bDel.className = 'mem-btn danger';
      bDel.textContent = '软退役';
      bDel.addEventListener('click', () => openMemConfirm({
        mode: 'delete', kind: 'profile', key: item.key,
        title: '软退役画像：' + item.key,
        desc: '删除前会完整留痕到 profile_revisions，随时可在「查看已退役」一键恢复。',
      }));
      const bHist = document.createElement('button');
      bHist.className = 'mem-btn';
      bHist.textContent = '出处与历史';
      bHist.addEventListener('click', () => toggleMemoryRevisionsBox(card, 'profile', item.key));
      ops.append(bEdit, bDel, bHist);
      card.appendChild(ops);
    } else if (curTab === 'episodic') {
      let sub = esc(item.ts) + ' · 重要度 ' + esc(item.importance);
      if (item.pinned) sub = '<span class="tag-pin">📌 已钉选</span> · ' + sub;
      if (item.feeling) sub += ' · 她觉得：' + esc(item.feeling);
      if (item.confused) sub += ' · <span class="tag-warn">存有疑惑</span>';
      card.innerHTML = esc(item.content) + '<div class="card-sub">' + sub + '</div>';
      const ops = document.createElement('div');
      ops.className = 'mem-ops';
      const bEdit = document.createElement('button');
      bEdit.className = 'mem-btn';
      bEdit.textContent = '编辑';
      bEdit.addEventListener('click', () => openMemConfirm({
        mode: 'edit', kind: 'episodic', id: item.id,
        initialValue: item.content, initialFeeling: item.feeling || '',
        title: '编辑情景记忆 #' + item.id,
        desc: '编辑后会自动重算语境增强向量并留痕，永不修改原始对话。',
      }));
      const bPin = document.createElement('button');
      bPin.className = 'mem-btn' + (item.pinned ? ' pinned' : '');
      bPin.textContent = item.pinned ? '取消钉选' : '打钉子';
      bPin.addEventListener('click', async () => {
        const r = await window.kawakaze.pinMemory(item.id, !item.pinned).catch(() => null);
        if (r && r.ok) {
          showToast(r.pinned ? '已钉选（永不模糊衰减）' : '已取消钉选');
          await reloadMemoryData();
        }
      });
      const bDel = document.createElement('button');
      bDel.className = 'mem-btn danger';
      bDel.textContent = '软退役';
      bDel.addEventListener('click', () => openMemConfirm({
        mode: 'delete', kind: 'episodic', id: item.id,
        title: '软退役情景记忆 #' + item.id,
        desc: '退役后不再进入检索，但底稿与原始对话完整保留，随时可一键恢复。',
      }));
      const bHist = document.createElement('button');
      bHist.className = 'mem-btn';
      bHist.textContent = '原话与历史';
      bHist.addEventListener('click', () => toggleMemoryRevisionsBox(card, 'episodic', item.id));
      ops.append(bEdit, bPin, bDel, bHist);
      card.appendChild(ops);
    } else if (curTab === 'solitary') {
      let sub = item.ts;
      if (item.mood) sub += ' · ' + item.mood;
      if (item.drift) sub += ' · 挂心：' + item.drift;
      card.innerHTML = esc(item.thought) + '<div class="card-sub">' + esc(sub) + '</div>';
    } else {
      const notes = (item.notes || []).map((n) => {
        if (n && typeof n === 'object') {
          const txt = String(n.text || n.content || '').trim();
          if (!txt) return '';
          const dt = n.ts ? String(n.ts).slice(5, 10) : '';
          return '· ' + (dt ? esc(dt) + ' ' : '') + esc(txt);
        }
        const txt = String(n || '').trim();
        return txt ? '· ' + esc(txt) : '';
      }).filter(Boolean).join('<br>');
      card.innerHTML = '<strong>' + esc(item.topic) + '</strong>（' + esc(item.tier) + '）' +
        (item.stance ? '<div class="card-sub">' + esc(item.stance) + '</div>' : '') +
        (notes ? '<div class="card-sub" style="margin-top:4px">' + notes + '</div>' : '');
    }
    body.appendChild(card);
  }

  // 查看已退役区块 + 一键恢复
  if (memShowRetired && curTab === 'episodic') {
    const retList = memData.retired_episodic || [];
    const hdr = document.createElement('div');
    hdr.className = 'card-sub';
    hdr.style.cssText = 'margin:10px 2px 4px;font-weight:600;';
    hdr.textContent = `已退役情景记忆（${retList.length} 条）`;
    body.appendChild(hdr);
    if (!retList.length) {
      const emp = document.createElement('div');
      emp.className = 'card';
      emp.textContent = '（暂无已退役情景记忆）';
      body.appendChild(emp);
    }
    for (const item of retList) {
      const card = document.createElement('div');
      card.className = 'card';
      card.style.opacity = '0.78';
      card.innerHTML = esc(item.content) +
        `<div class="card-sub">${esc(item.ts)} · 退役标记 ${esc(item.superseded_by)}</div>`;
      const ops = document.createElement('div');
      ops.className = 'mem-ops';
      const bRes = document.createElement('button');
      bRes.className = 'mem-btn';
      bRes.textContent = '一键恢复';
      bRes.addEventListener('click', async () => {
        const r = await window.kawakaze.restoreMemory({ kind: 'episodic', id: item.id }).catch(() => null);
        if (r && r.ok) {
          showToast('已恢复情景记忆 #' + item.id);
          await reloadMemoryData();
        } else {
          showToast('恢复失败：' + ((r && r.error) || '未知'));
        }
      });
      ops.appendChild(bRes);
      card.appendChild(ops);
      body.appendChild(card);
    }
  } else if (memShowRetired && curTab === 'profiles') {
    const delList = memData.deleted_profiles || [];
    const hdr = document.createElement('div');
    hdr.className = 'card-sub';
    hdr.style.cssText = 'margin:10px 2px 4px;font-weight:600;';
    hdr.textContent = `已退役画像（${delList.length} 条）`;
    body.appendChild(hdr);
    if (!delList.length) {
      const emp = document.createElement('div');
      emp.className = 'card';
      emp.textContent = '（暂无已退役画像）';
      body.appendChild(emp);
    }
    for (const item of delList) {
      const card = document.createElement('div');
      card.className = 'card';
      card.style.opacity = '0.78';
      card.innerHTML = `<strong>${esc(item.key)}</strong>：${esc(item.old_value)}` +
        `<div class="card-sub">退役于 ${esc(item.changed_at)} · ${esc(item.source_quote || '')}</div>`;
      const ops = document.createElement('div');
      ops.className = 'mem-ops';
      const bRes = document.createElement('button');
      bRes.className = 'mem-btn';
      bRes.textContent = '一键恢复';
      bRes.addEventListener('click', async () => {
        const r = await window.kawakaze.restoreMemory({ kind: 'profile', key: item.key }).catch(() => null);
        if (r && r.ok) {
          showToast('已恢复画像：' + item.key);
          await reloadMemoryData();
        } else {
          showToast('恢复失败：' + ((r && r.error) || '未知'));
        }
      });
      ops.appendChild(bRes);
      card.appendChild(ops);
      body.appendChild(card);
    }
  }
}

if ($('memShowRetiredChk')) {
  $('memShowRetiredChk').addEventListener('change', async (e) => {
    memShowRetired = !!e.target.checked;
    await reloadMemoryData();
  });
}
if ($('memConfirmCancel')) {
  $('memConfirmCancel').addEventListener('click', () => $('memConfirmMask').classList.remove('open'));
}
if ($('memConfirmMask')) {
  $('memConfirmMask').addEventListener('click', (e) => {
    if (e.target === $('memConfirmMask')) $('memConfirmMask').classList.remove('open');
  });
}
if ($('memConfirmOk')) {
  $('memConfirmOk').addEventListener('click', async () => {
    if (!memConfirmCtx) return;
    const reason = ($('memConfirmReason').value || '').trim();
    const errEl = $('memConfirmErr');
    if (!reason) {
      errEl.textContent = '严格确认模式：必须填写修改/退役原因';
      errEl.style.display = 'block';
      $('memConfirmReason').focus();
      return;
    }
    $('memConfirmOk').disabled = true;
    try {
      let res = null;
      if (memConfirmCtx.mode === 'edit') {
        const val = ($('memConfirmVal').value || '').trim();
        if (!val) {
          errEl.textContent = '新内容不能为空';
          errEl.style.display = 'block';
          return;
        }
        const payload = memConfirmCtx.kind === 'profile'
          ? { kind: 'profile', key: memConfirmCtx.key, value: val, confidence: memConfirmCtx.confidence, reason }
          : { kind: 'episodic', id: memConfirmCtx.id, content: val, feeling: $('memConfirmFeel').value, reason };
        res = await window.kawakaze.updateMemory(payload);
      } else {
        const payload = memConfirmCtx.kind === 'profile'
          ? { kind: 'profile', key: memConfirmCtx.key, reason }
          : { kind: 'episodic', id: memConfirmCtx.id, reason };
        res = await window.kawakaze.deleteMemory(payload);
      }
      if (res && res.ok) {
        $('memConfirmMask').classList.remove('open');
        showToast(memConfirmCtx.mode === 'edit' ? '已保存修改并留痕' : '已软退役并留痕');
        await reloadMemoryData();
      } else {
        errEl.textContent = (res && res.error) || '操作失败';
        errEl.style.display = 'block';
      }
    } finally {
      $('memConfirmOk').disabled = false;
    }
  });
}

/* ---- Phase 4.2：本轮大脑透视镜（仅顶栏「检修」入口） ---- */
let inspItems = [];
let inspIdx = 0;

function renderInspectorView() {
  const box = $('inspContent');
  if (!box) return;
  if (!inspItems.length) {
    box.innerHTML = '（暂无上下文快照记录；正常聊天后此处会记录最近 15 轮脱敏快照）';
    return;
  }
  inspIdx = Math.max(0, Math.min(inspIdx, inspItems.length - 1));
  const cur = inspItems[inspIdx];
  const turnBar = `<div class="insp-turn-bar">
    <button class="mem-btn" id="inspPrevBtn" ${inspIdx >= inspItems.length - 1 ? 'disabled' : ''}>← 上一轮</button>
    <span style="font-size:12px;color:#33536a;font-weight:600;">第 ${inspIdx + 1}/${inspItems.length} 条 · ${esc(cur.ts || '')}</span>
    <button class="mem-btn" id="inspNextBtn" ${inspIdx <= 0 ? 'disabled' : ''}>下一轮 →</button>
    <span class="card-sub">提问：${esc((cur.user_text || '').slice(0, 40))}</span>
  </div>`;

  // 1. 命中记忆与清晰度档位
  const mems = cur.memories || [];
  const tierLabels = { high: '高清晰', mid: '中清晰', low: '模糊' };
  const sec1 = `<div class="insp-sec"><h4>1. 本轮命中记忆与清晰度档位（${mems.length} 条）</h4>` + (
    mems.length ? mems.map((m) => {
      const tLbl = m.pinned ? '<span class="tag-pin">钉选·恒高</span>' : `<span class="tag-tier">${esc(tierLabels[m.tier] || m.tier || '高')}</span>`;
      return `· #${esc(m.id || '-')} ${tLbl} [${esc((m.ts || '').slice(0, 10))}] ${esc(m.preview || '')}`;
    }).join('<br>') : '（本轮未命中情景记忆）'
  ) + '</div>';

  // 2. 二次补查与捞出的原话片段
  const lu = cur.lookup || {};
  const luSteps = (lu.steps || []).map((s) => {
    if (s.action === 'temporal') return `Step ${s.step}: 按时间查 ${esc(s.start_date)}~${esc(s.end_date)}（+${esc(s.added || 0)} 条）`;
    if (s.action === 'expand') return `Step ${s.step}: 展开记忆 ${esc((s.ids || []).join(','))}（${esc(s.snippets || 0)} 段原话）`;
    return `Step ${s.step}: ${esc(s.action || 'finish')}`;
  }).join('<br>');
  const luSnips = (lu.added_snippets || []).map((s) => `· ${esc(s)}`).join('<br>');
  const sec2 = `<div class="insp-sec"><h4>2. 有界二次补查（Two-Read Controller）</h4>` +
    (lu.triggered
      ? `已触发（原因：${esc(lu.reason || 'clue')}）<br>${luSteps || '（首步结束）'}${luSnips ? '<br><div class="card-sub" style="margin-top:4px;">' + luSnips + '</div>' : ''}`
      : '未触发（普通寒暄或初筛已充分）') + '</div>';

  // 3. 真实空间位置、时间锚点与体感余温
  const sec3 = `<div class="insp-sec"><h4>3. 注入的真实空间位置与现场锚点</h4>` +
    `${esc(cur.space_summary || '（无空间状态注入）')}</div>`;

  // 4. 上下文字数分布与被裁项
  const bc = cur.block_chars || {};
  const totalChars = Object.values(bc).reduce((a, b) => a + (Number(b) || 0), 0);
  const bcLine = Object.entries(bc).map(([k, v]) => `${esc(k)}:${esc(v)}`).join(' · ') || '无';
  const om = cur.omitted || {};
  const omList = Object.entries(om).filter(([, v]) => Number(v) > 0).map(([k, v]) => `${esc(k)}=${esc(v)}`).join('，');
  const sec4 = `<div class="insp-sec"><h4>4. 上下文字数分布与预算裁剪账单（总计 ${totalChars} 字）</h4>` +
    `<div class="card-sub">${bcLine}</div>` +
    `<div class="card-sub" style="margin-top:4px;">被裁项：${omList || '无裁剪（全部保留）'}</div></div>`;

  box.innerHTML = turnBar + sec1 + sec2 + sec3 + sec4;
  const prevBtn = $('inspPrevBtn');
  const nextBtn = $('inspNextBtn');
  if (prevBtn) prevBtn.addEventListener('click', () => { inspIdx += 1; renderInspectorView(); });
  if (nextBtn) nextBtn.addEventListener('click', () => { inspIdx -= 1; renderInspectorView(); });
}

async function refreshContextInspector() {
  const box = $('inspContent');
  if (!box || !window.kawakaze || !window.kawakaze.getLastContexts) return;
  box.textContent = '读取脱敏快照中…';
  try {
    const res = await window.kawakaze.getLastContexts(15);
    inspItems = (res && res.ok && Array.isArray(res.items)) ? res.items : [];
    inspIdx = 0;
    renderInspectorView();
  } catch (_e) {
    box.textContent = '读取快照异常';
  }
}

/* ---- Phase 4.3：API 设置多通道连通性状态中心 + 一键补齐旧向量 ---- */
function renderBackfillProgress(st) {
  const el = $('embedBackfillStatus');
  if (!el || !st) return;
  if (st.running) {
    el.style.display = 'block';
    el.textContent = `后台向量升级中：${st.done || 0}/${st.total || '?'}（已更新 ${st.updated || 0}，跳过 ${st.skipped || 0}）`;
  } else if (st.error) {
    el.style.display = 'block';
    el.textContent = `向量补齐出错：${st.error}`;
  } else if (st.total > 0) {
    el.style.display = 'block';
    el.textContent = `向量补齐完成：已更新 ${st.updated || 0}/${st.total} 条（跳过 ${st.skipped || 0}）`;
  }
}

async function refreshProvidersStatus() {
  const grid = $('provStatusGrid');
  if (!grid || !window.kawakaze || !window.kawakaze.getProvidersStatus) return;
  const res = await window.kawakaze.getProvidersStatus().catch(() => null);
  if (!res || !res.ok || !res.channels) {
    grid.innerHTML = '<div class="prov-card">无法获取通道状态</div>';
    return;
  }
  grid.innerHTML = '';
  const order = ['chat', 'embed', 'vision', 'image_gen'];
  for (const key of order) {
    const ch = res.channels[key];
    if (!ch) continue;
    const card = document.createElement('div');
    card.className = 'prov-card';
    let extraSub = esc(ch.model || '未配置');
    if (key === 'embed') {
      extraSub += ` · 已向量化 ${esc(ch.embedded || 0)}/${esc(ch.total || 0)}`;
      if (ch.backfill) renderBackfillProgress(ch.backfill);
    } else if (ch.mode) {
      extraSub += ` (${esc(ch.mode)})`;
    }
    card.innerHTML =
      `<div class="prov-head"><span><span class="prov-dot ${ch.ok ? 'ok' : 'off'}"></span>${esc(ch.label || key)}</span>` +
      `<span style="font-weight:400;color:${ch.ok ? '#267d4a' : '#a8651f'}">${ch.ok ? '已就绪' : '未启用'}</span></div>` +
      `<div class="prov-sub">${extraSub}</div>`;
    const acts = document.createElement('div');
    acts.className = 'prov-actions';
    const bTest = document.createElement('button');
    bTest.className = 'mem-btn';
    bTest.type = 'button';
    bTest.textContent = '测试连通';
    bTest.addEventListener('click', async () => {
      bTest.disabled = true;
      bTest.textContent = '测试中…';
      try {
        const tr = await window.kawakaze.testProvider(key);
        const msg = tr && tr.ok
          ? `${ch.label}：${tr.detail}（${tr.latency_ms}ms）`
          : `${ch.label}失败：${(tr && tr.detail) || '未知'}`;
        showToast(msg);
      } finally {
        bTest.disabled = false;
        bTest.textContent = '测试连通';
      }
    });
    acts.appendChild(bTest);
    if (key === 'embed' && ch.ok) {
      const bFill = document.createElement('button');
      bFill.className = 'mem-btn';
      bFill.type = 'button';
      bFill.textContent = (ch.embedded < ch.total) ? '一键补齐缺失向量' : '升级旧向量';
      bFill.addEventListener('click', async () => {
        bFill.disabled = true;
        try {
          const forceUp = !(ch.embedded < ch.total);
          const br = await window.kawakaze.backfillEmbeddings({ force_upgrade: forceUp });
          if (br && br.ok) {
            showToast(forceUp ? '已启动后台全量升级语境增强向量' : '已启动后台补齐缺失向量');
            if (br.state) renderBackfillProgress(br.state);
          } else {
            showToast('启动失败：' + ((br && br.error) || '未知'));
          }
        } finally {
          bFill.disabled = false;
        }
      });
      acts.appendChild(bFill);
    }
    card.appendChild(acts);
    grid.appendChild(card);
  }
}

function esc(s) {
  return (s === null || s === undefined ? '' : String(s))
    .replace(/&/g, '&amp;')
    .replace(/</g, '&lt;').replace(/>/g, '&gt;')
    .replace(/"/g, '&quot;').replace(/'/g, '&#39;');
}

$('memBtn').addEventListener('click', async () => {
  $('memMask').classList.add('open');
  $('memBody').innerHTML = '<div class="card">加载中…</div>';
  const memPromise = window.kawakaze.getMemory({ includeRetired: memShowRetired }).catch(() => null);
  const evPromise = (window.kawakaze && window.kawakaze.getEvolve)
    ? window.kawakaze.getEvolve().catch(() => null)
    : Promise.resolve(null);
  const [mRes, eRes] = await Promise.all([memPromise, evPromise]);
  if (mRes) memData = mRes;
  if (eRes) evolveData = eRes;
  renderMemory();
});
$('memClose').addEventListener('click', () => $('memMask').classList.remove('open'));
$('memMask').addEventListener('click', (e) => {
  if (e.target === $('memMask')) $('memMask').classList.remove('open');
});

async function refreshMaintPanel() {
  const box = $('maintStatusBox');
  if (!box || !window.kawakaze || !window.kawakaze.getSpaceState) return;
  box.textContent = '读取空间状态中…';
  try {
    const r = await window.kawakaze.getSpaceState();
    if (!r || !r.ok || !r.state) {
      box.textContent = '读取失败：' + ((r && r.error) || '未知错误');
      return;
    }
    const st = r.state.status || {};
    const rooms = r.state.rooms || {};
    const roomName = (rooms[st.current_location] && rooms[st.current_location].name) || st.current_location;
    const inv = (r.state.inventory || []).map((i) => `${esc(i.name)}×${esc(i.count)}`).join('、') || '空';
    const tl = (r.state.daily_timeline || []).slice(-6).reverse()
      .map((t) => `· [${esc(t.ts)}] ${esc(t.text)}`).join('<br>') || '暂无今日流水';
    const pts = (r.state.pending_tasks || []).map((t) => {
      const when = t.mode === 'scheduled' && t.run_at ? `定时 ${String(t.run_at).slice(5, 16)}` : '看心情';
      return `· ${esc(t.action)}（${esc(when)}）`;
    }).join('<br>') || '暂无待兑现约定';
    const ig = r.image_gen || {};
    const igLine = ig.on
      ? `${esc(ig.mode)} / ${esc(ig.model || '未填')}（今日主动发图 ${esc(ig.today_used || 0)}/${esc(ig.daily_limit || 0)}）`
      : '已关闭';
    const w = r.weather || {};
    const wLine = w.desc ? `${esc(w.city || '')} ${esc(w.desc)} ${Math.round(w.temp || 0)}°C` : '暂无缓存';
    box.innerHTML =
      `<strong>当前位置：</strong>${esc(roomName)}（${esc(st.interacting_object_id || '无')}）<br>` +
      `<strong>当前动作：</strong>${esc(st.current_action || '')}<br>` +
      `<strong>数值：</strong>精力 ${Math.round(st.energy || 0)} · 饱腹 ${Math.round(st.hunger || 0)} · 清洁 ${Math.round(st.cleanliness || 0)} · 心情 ${esc(st.mood || '')} · 零花钱 ${Number(st.wallet_balance || 0).toFixed(1)}<br>` +
      `<strong>背包：</strong>${inv}<br>` +
      `<strong>主动发图：</strong>${igLine}<br>` +
      `<strong>当前天气：</strong>${wLine}` +
      `<div class="card-sub" style="margin-top:6px"><strong>待兑现约定：</strong><br>${pts}</div>` +
      `<div class="card-sub" style="margin-top:6px"><strong>最近空间流水：</strong><br>${tl}</div>`;
  } catch (err) {
    box.textContent = '读取异常';
  }
}

if ($('maintSvgBtn')) {
  $('maintSvgBtn').addEventListener('click', async () => {
    if (!window.kawakaze || !window.kawakaze.testSpaceSvg) return;
    $('maintSvgBtn').disabled = true;
    const prev = $('maintSvgPreview');
    if (prev) prev.textContent = '生成手账 SVG 中…';
    try {
      const r = await window.kawakaze.testSpaceSvg();
      if (r && r.ok && r.filename && prev) {
        const src = '/local-image/' + encodeURIComponent(r.filename);
        prev.innerHTML = '';
        const img = document.createElement('img');
        img.className = 'chat-img';
        img.src = src;
        img.alt = '房间 SVG 预览';
        img.addEventListener('click', () => openLightbox(src));
        prev.appendChild(img);
        showToast('已生成房间 SVG：' + r.filename);
      } else if (prev) {
        prev.textContent = '生成失败：' + ((r && r.error) || '未知');
      }
    } finally {
      $('maintSvgBtn').disabled = false;
    }
  });
}

if ($('maintBtn')) {
  $('maintBtn').addEventListener('click', () => {
    $('maintMask').classList.add('open');
    refreshContextInspector();
    refreshMaintPanel();
  });
}
if ($('inspRefreshBtn')) {
  $('inspRefreshBtn').addEventListener('click', refreshContextInspector);
}
if ($('maintTabs')) {
  $('maintTabs').querySelectorAll('.tab').forEach((btn) => {
    btn.addEventListener('click', () => {
      $('maintTabs').querySelectorAll('.tab').forEach((b) => b.classList.remove('active'));
      btn.classList.add('active');
      const mtab = btn.dataset.mtab;
      if ($('maintInspectorPane')) $('maintInspectorPane').style.display = mtab === 'inspector' ? '' : 'none';
      if ($('maintSpacePane')) $('maintSpacePane').style.display = mtab === 'space' ? '' : 'none';
      if (mtab === 'inspector') refreshContextInspector();
      else refreshMaintPanel();
    });
  });
}
if ($('maintClose')) {
  $('maintClose').addEventListener('click', () => $('maintMask').classList.remove('open'));
}
if ($('maintMask')) {
  $('maintMask').addEventListener('click', (e) => {
    if (e.target === $('maintMask')) $('maintMask').classList.remove('open');
  });
}
if ($('maintRefreshBtn')) {
  $('maintRefreshBtn').addEventListener('click', refreshMaintPanel);
}
if ($('maintStepBtn')) {
  $('maintStepBtn').addEventListener('click', async () => {
    if (!window.kawakaze || !window.kawakaze.stepSpaceNow) return;
    $('maintStepBtn').disabled = true;
    try {
      const r = await window.kawakaze.stepSpaceNow();
      if (r && r.ok && r.prop) {
        showToast('已触发空间道具：' + (r.prop.item_name || ''));
      } else {
        showToast('推进失败');
      }
      await refreshMaintPanel();
    } finally {
      $('maintStepBtn').disabled = false;
    }
  });
}
document.querySelectorAll('#memMask .tab').forEach((btn) => {
  btn.addEventListener('click', () => {
    document.querySelectorAll('.tab').forEach((b) => b.classList.remove('active'));
    btn.classList.add('active');
    curTab = btn.dataset.tab;
    if (curTab === 'evolve' && !evolveData && !evolveLoading) {
      fetchEvolveData(false);
    } else {
      renderMemory();
    }
  });
});

/* ---- 顶部按钮与弹窗 ---- */
if (stageBtn) {
  stageBtn.addEventListener('click', () => applyStageVisibility(!stageOn, true));
}
if (modelSwitchBtn) {
  modelSwitchBtn.addEventListener('click', () => {
    const nextMode = stageModelMode === 'inp' ? 'cubism' : 'inp';
    setStageModel(nextMode, { expandIfClosed: true, persist: true });
  });
}
if (petBtn) {
  petBtn.addEventListener('click', async () => {
    const on = await window.kawakaze.togglePet();
    updatePetButton(on);
  });
}
function updateRoomButton(on) {
  if (!roomBtn) return;
  roomBtn.textContent = on ? '小屋：开' : '小屋';
  roomBtn.classList.toggle('on', !!on);
}
if (roomBtn) {
  roomBtn.addEventListener('click', async () => {
    const on = await window.kawakaze.toggleRoom();
    updateRoomButton(on);
  });
}
const gameBtn = $('gameBtn');
function updateGameButton(running) {
  if (!gameBtn) return;
  gameBtn.textContent = running ? '游戏：开' : '游戏';
  gameBtn.classList.toggle('on', !!running);
}
if (gameBtn) {
  gameBtn.addEventListener('click', async () => {
    if (window.kawakaze && window.kawakaze.toggleGame) {
      await window.kawakaze.toggleGame();
    }
  });
}
if (window.kawakaze && window.kawakaze.getGamesStatus) {
  window.kawakaze.getGamesStatus().then((r) => {
    if (!r || !r.ok) return;
    const anyRun = (typeof r.any_running === 'boolean')
      ? r.any_running
      : (Array.isArray(r.plugins)
          ? r.plugins.some((p) => p && p.running)
          : Object.values(r.games || {}).some((g) => g && g.running));
    updateGameButton(!!anyRun);
  }).catch(() => {});
}
$('minBtn').addEventListener('click', () => window.kawakaze.minimize());
$('closeBtn').addEventListener('click', () => window.kawakaze.requestClose());
mobileLink.addEventListener('click', async () => {
  const ok = await window.kawakaze.copyMobileUrl();
  showToast(ok ? '已复制手机端链接' : '手机服务未开启');
});
keyLink.addEventListener('click', openKeyModal);
$('keyCancel').addEventListener('click', () => {
  if (hasKey) $('keyMask').classList.remove('open');
});
$('keyMask').addEventListener('click', (e) => {
  if (e.target === $('keyMask') && hasKey) $('keyMask').classList.remove('open');
});
$('keySave').addEventListener('click', async () => {
  const errEl = $('keyErr');
  const k = ($('keyInp').value || '').trim();
  const vk = ($('visionKeyInp') ? $('visionKeyInp').value : '').trim();
  const clearV = !!($('clearVisionChk') && $('clearVisionChk').checked);
  if (!hasKey && !k) {
    if (errEl) {
      errEl.textContent = '请先填写 DeepSeek API Key（必填）';
      errEl.style.display = 'block';
    }
    $('keyInp').focus();
    return;
  }
  const payload = { api_key: k, clear_vision: clearV };
  if (vk) payload.vision_key = vk;
  const r = await window.kawakaze.setApiKey(payload);
  if (r && r.ok) {
    applyKeyState(r);
    $('keyMask').classList.remove('open');
    $('keyInp').value = '';
    if ($('visionKeyInp')) $('visionKeyInp').value = '';
    showToast(r.vision_on
      ? 'API Key 已加密保存（看图功能已启用）'
      : 'API Key 已加密保存（未填火山 Key，看图已禁用）');
  } else if (errEl) {
    errEl.textContent = (r && r.error) || '保存失败，请检查输入';
    errEl.style.display = 'block';
  }
});

$('actHide').addEventListener('click', () => {
  $('closeMask').classList.remove('open');
  window.kawakaze.hideToTray();
});
$('actQuit').addEventListener('click', () => {
  clearPendingDebounce();
  $('closeMask').classList.remove('open');
  appendSysline('蒸馏中，请稍候…');
  window.kawakaze.quitApp();
});
window.addEventListener('beforeunload', () => {
  clearPendingDebounce();
});
$('closeMask').addEventListener('click', (e) => {
  if (e.target === $('closeMask')) $('closeMask').classList.remove('open');
});
window.addEventListener('keydown', (e) => {
  if (e.key === 'Escape') {
    if (lightbox && lightbox.classList.contains('open')) {
      lightbox.classList.remove('open');
      return;
    }
    $('memMask').classList.remove('open');
    if ($('memConfirmMask')) $('memConfirmMask').classList.remove('open');
    if ($('maintMask')) $('maintMask').classList.remove('open');
    $('closeMask').classList.remove('open');
    if (hasKey) $('keyMask').classList.remove('open');
  }
});

/* ---- 启动握手 ---- */
window.kawakaze.onEvent(handleDaemonEvent);
window.kawakaze.onPetStatus(updatePetButton);
if (window.kawakaze.onRoomStatus) window.kawakaze.onRoomStatus(updateRoomButton);
window.kawakaze.onAskClose(() => $('closeMask').classList.add('open'));
window.kawakaze.getInit().then((res) => {
  if (res && res.init) {
    applyInit(res.init);
    syncStageState(res.init);
  }
  if (res) {
    updatePetButton(res.petOn);
    updateRoomButton(res.roomOn);
  }
});
