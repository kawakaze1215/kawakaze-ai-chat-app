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
const stageBtn = $('stageBtn');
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
let curTab = 'profiles';
let pendingImage = null;   // { dataUrl, name }
let hasKey = false;
let visionOn = false;
let visionMode = 'direct';

/* ---- 输入连发防抖合并（Input Debounce & Merge） ---- */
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
      resetDebounceTimer();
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
let stageReady = false;
let stageStreamedLip = false;
const latestStageState = { emotion: 'calm', talking: false, sleeping: false };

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
  if (ev.data && ev.data.type === 'stage_ready') {
    stageReady = true;
    syncStageState(latestStageState);
    postToStage({ type: 'pause', paused: !stageOn || document.hidden });
  }
});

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
  if (event === 'hello') {
    stageStreamedLip = false;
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
    if (!curBubble) startHerBubble();
    pendingText += data.content || '';
    turnFinishing = true;
    updateHeaderState(data);
    syncStageState({ live2d_emotion: data && data.live2d_emotion, talking: false });
    if (data && data.content && stageOn && stageReady) {
      postToStage({ type: 'lip_reset' });
      postToStage({ type: 'lip_chunk', text: data.content });
    }
  } else if (event === 'sysline') {
    if (data.kind === 'err') {
      stageStreamedLip = false;
      pendingText = '';
      clearThinking();
      if (curBubble) finishHerBubble(true);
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
function consumeLocalEcho(content) {
  const idx = localEchoQueue.indexOf(content);
  if (idx !== -1) {
    localEchoQueue.splice(idx, 1);
    return true;
  }
  return false;
}

function removeLocalEcho(content) {
  const idx = localEchoQueue.lastIndexOf(content);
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

function resetDebounceTimer() {
  if (debounceTimer) {
    clearTimeout(debounceTimer);
    debounceTimer = null;
  }
  if (!pendingUserMsgs.length || busy) {
    updateDebounceBar();
    return;
  }
  updateDebounceBar();
  debounceTimer = setTimeout(() => {
    debounceTimer = null;
    flushPendingUserMsgs();
  }, Math.max(0, debounceMs));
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
    showToast('提示：请先在 config.toml [vision] 填火山 api_key 才能让江风看图');
  }
  inp.focus();
}

function compressImageFile(file) {
  return new Promise((resolve, reject) => {
    const reader = new FileReader();
    reader.onerror = () => reject(new Error('读取图片失败'));
    reader.onload = () => {
      const rawUrl = String(reader.result || '');
      const img = new Image();
      img.onerror = () => resolve(rawUrl);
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
          resolve(cv.toDataURL('image/jpeg', 0.86));
        } catch (_e) {
          resolve(rawUrl);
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
    setPendingImage(dataUrl, file.name || '剪贴板截图.jpg');
  } catch (_e) {
    showToast('图片读取失败');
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
  if (!visionOn) return;
  if (e.dataTransfer && Array.from(e.dataTransfer.types || []).includes('Files')) {
    dragDepth += 1;
    if (dropOverlay) dropOverlay.classList.add('show');
  }
});
window.addEventListener('dragover', (e) => {
  if (!visionOn) return;
  if (e.dataTransfer && Array.from(e.dataTransfer.types || []).includes('Files')) {
    e.preventDefault();
  }
});
window.addEventListener('dragleave', () => {
  dragDepth = Math.max(0, dragDepth - 1);
  if (dragDepth === 0 && dropOverlay) dropOverlay.classList.remove('show');
});
window.addEventListener('drop', (e) => {
  dragDepth = 0;
  if (dropOverlay) dropOverlay.classList.remove('show');
  const files = e.dataTransfer && e.dataTransfer.files;
  if (files && files.length) {
    for (let i = 0; i < files.length; i++) {
      if (files[i].type && files[i].type.startsWith('image/')) {
        e.preventDefault();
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
  const normalized = (text || '').trim().slice(0, 4000);
  if (!normalized && !imageDataUrl) return false;
  if (isOptimistic && !imageDataUrl) localEchoQueue.push(normalized);
  setBusy(true);
  try {
    const payload = imageDataUrl ? { text: normalized, image: imageDataUrl } : text;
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
  await sendToDaemon(merged, true);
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
    resetDebounceTimer();
  }
});
inp.addEventListener('compositionupdate', () => {
  if (pendingUserMsgs.length > 0 && !busy) {
    resetDebounceTimer();
  }
});
inp.addEventListener('keydown', (e) => {
  if (e.isComposing) return;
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
      if (text) { inp.value = text; fitInput(); }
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
      await sendToDaemon(text, false);
    }
    return;
  }

  // 防抖合并：乐观渲染单条气泡，保持输入框可用，重置倒计时
  appendBubble('user', text, nowHM());
  pendingUserMsgs.push(text);
  resetDebounceTimer();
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

function renderMemory() {
  const body = $('memBody');
  body.innerHTML = '';
  if (!memData) return;
  const imp = memData.impression && memData.impression.label
    ? ' · 底色：' + memData.impression.label : '';
  $('memTitle').textContent = '记忆库' + imp;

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
  if (!list.length) {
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
        '<div class="card-sub">置信度 ' + esc(item.confidence) + '</div>';
    } else if (curTab === 'episodic') {
      let sub = esc(item.ts) + ' · 重要度 ' + esc(item.importance);
      if (item.feeling) sub += ' · 她觉得：' + esc(item.feeling);
      if (item.confused) sub += ' · <span class="tag-warn">存有疑惑</span>';
      card.innerHTML = esc(item.content) + '<div class="card-sub">' + sub + '</div>';
    } else if (curTab === 'solitary') {
      let sub = item.ts;
      if (item.mood) sub += ' · ' + item.mood;
      if (item.drift) sub += ' · 挂心：' + item.drift;
      card.innerHTML = esc(item.thought) + '<div class="card-sub">' + esc(sub) + '</div>';
    } else {
      const notes = (item.notes || []).map((n) => '· ' + esc(n)).join('<br>');
      card.innerHTML = '<strong>' + esc(item.topic) + '</strong>（' + esc(item.tier) + '）' +
        (item.stance ? '<div class="card-sub">' + esc(item.stance) + '</div>' : '') +
        (notes ? '<div class="card-sub" style="margin-top:4px">' + notes + '</div>' : '');
    }
    body.appendChild(card);
  }
}

function esc(s) {
  return String(s || '').replace(/&/g, '&amp;')
    .replace(/</g, '&lt;').replace(/>/g, '&gt;')
    .replace(/"/g, '&quot;').replace(/'/g, '&#39;');
}

$('memBtn').addEventListener('click', async () => {
  $('memMask').classList.add('open');
  $('memBody').innerHTML = '<div class="card">加载中…</div>';
  memData = await window.kawakaze.getMemory();
  renderMemory();
});
$('memClose').addEventListener('click', () => $('memMask').classList.remove('open'));
$('memMask').addEventListener('click', (e) => {
  if (e.target === $('memMask')) $('memMask').classList.remove('open');
});
document.querySelectorAll('.tab').forEach((btn) => {
  btn.addEventListener('click', () => {
    document.querySelectorAll('.tab').forEach((b) => b.classList.remove('active'));
    btn.classList.add('active');
    curTab = btn.dataset.tab;
    renderMemory();
  });
});

/* ---- 顶部按钮与弹窗 ---- */
if (stageBtn) {
  stageBtn.addEventListener('click', () => applyStageVisibility(!stageOn, true));
}
if (petBtn) {
  petBtn.addEventListener('click', async () => {
    const on = await window.kawakaze.togglePet();
    updatePetButton(on);
  });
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
    $('closeMask').classList.remove('open');
    if (hasKey) $('keyMask').classList.remove('open');
  }
});

/* ---- 启动握手 ---- */
window.kawakaze.onEvent(handleDaemonEvent);
window.kawakaze.onPetStatus(updatePetButton);
window.kawakaze.onAskClose(() => $('closeMask').classList.add('open'));
window.kawakaze.getInit().then((res) => {
  if (res && res.init) {
    applyInit(res.init);
    syncStageState(res.init);
  }
  if (res) updatePetButton(res.petOn);
});
