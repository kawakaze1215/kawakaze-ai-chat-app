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
  if (d.emotion) emoPill.textContent = d.emotion;
  if (d.state_text !== undefined) {
    const label = d.fsm_state === 'THINKING' ? '在想措辞…'
      : d.fsm_state === 'TALKING' ? '在说话…'
      : d.fsm_state === 'SLEEP' ? '睡着了'
      : (d.state_text ? '此刻：' + d.state_text : '平静');
    stateNote.textContent = label;
    stateNote.title = label;
  }
}

function updatePetButton(on) {
  petBtn.textContent = on ? '桌宠：开' : '桌宠：关';
  petBtn.classList.toggle('on', !!on);
}

/* ---- 接收核心大脑实时事件 ---- */
function handleDaemonEvent(ev) {
  const { event, data } = ev;
  if (event === 'hello') {
    applyInit(data);
  } else if (event === 'user_msg') {
    const src = data && data.source;
    const content = (data && data.content) || '';
    if (src === 'chat' && consumeLocalEcho(content)) {
      setBusy(true);
    } else {
      appendBubble('user', content, (data.ts || '').slice(11, 16));
      setBusy(true);
    }
  } else if (event === 'chunk') {
    pendingText += data.text || '';
  } else if (event === 'her_done') {
    turnFinishing = true;
    updateHeaderState(data);
  } else if (event === 'proactive') {
    if (!curBubble) startHerBubble();
    pendingText += data.content || '';
    turnFinishing = true;
    updateHeaderState(data);
  } else if (event === 'sysline') {
    if (data.kind === 'err') {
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
function renderMemory() {
  const body = $('memBody');
  body.innerHTML = '';
  if (!memData) return;
  const imp = memData.impression && memData.impression.label
    ? ' · 底色：' + memData.impression.label : '';
  $('memTitle').textContent = '记忆库' + imp;

  const list = memData[curTab] || [];
  if (!list.length) {
    const empty = document.createElement('div');
    empty.className = 'card';
    empty.textContent = '（暂无记录）';
    body.appendChild(empty);
    return;
  }
  for (const item of list) {
    const card = document.createElement('div');
    card.className = 'card';
    if (curTab === 'profiles') {
      card.innerHTML = '<strong>' + esc(item.key) + '</strong>：' + esc(item.value) +
        '<div class="card-sub">置信度 ' + item.confidence + '</div>';
    } else if (curTab === 'episodic') {
      let sub = item.ts + ' · 重要度 ' + item.importance;
      if (item.feeling) sub += ' · 她觉得：' + item.feeling;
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
    .replace(/</g, '&lt;').replace(/>/g, '&gt;');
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
petBtn.addEventListener('click', async () => {
  const on = await window.kawakaze.togglePet();
  updatePetButton(on);
});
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
    $('memMask').classList.remove('open');
    $('closeMask').classList.remove('open');
    if (hasKey) $('keyMask').classList.remove('open');
    if (lightbox) lightbox.classList.remove('open');
  }
});

/* ---- 启动握手 ---- */
window.kawakaze.onEvent(handleDaemonEvent);
window.kawakaze.onPetStatus(updatePetButton);
window.kawakaze.onAskClose(() => $('closeMask').classList.add('open'));
window.kawakaze.getInit().then((res) => {
  if (res && res.init) applyInit(res.init);
  if (res) updatePetButton(res.petOn);
});
