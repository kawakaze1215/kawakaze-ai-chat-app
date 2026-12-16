(function () {
  const api = window.kawakazeGame;
  const $ = (id) => document.getElementById(id);

  let pluginsList = [];
  const pluginsMap = {};
  let selectedId = '';
  let busySend = false;
  let isMini = false;
  let isPinned = true;
  const busyToggleMap = {};
  const spaceNoticeMap = {}; // pluginId -> { kind: 'refused'|'deferred', message, can_defer, run_at }
  let toastTimer = null;

  function updateMiniUi() {
    const app = $('gameApp');
    const miniBtn = $('miniBtn');
    const pinBtn = $('pinBtn');
    const topTitle = $('topTitle');
    if (app) app.classList.toggle('mini', !!isMini);
    if (miniBtn) {
      miniBtn.textContent = isMini ? '恢复' : '悬浮';
      miniBtn.classList.toggle('primary', !!isMini);
      miniBtn.title = isMini ? '恢复全功能游戏中心窗口' : '缩小为迷你悬浮对话窗';
    }
    if (pinBtn) {
      pinBtn.classList.toggle('pin-on', !!isPinned);
      pinBtn.textContent = isPinned ? '置顶' : '未置顶';
    }
    if (topTitle) {
      const p = pluginsMap[selectedId];
      topTitle.textContent = (isMini && p) ? `🎮 ${p.name}` : '江风 · 游戏中心';
    }
  }

  async function setMiniMode(nextMini) {
    isMini = !!nextMini;
    updateMiniUi();
    if (api && api.setMini) {
      const r = await api.setMini(isMini).catch(() => null);
      if (r && typeof r.mini === 'boolean') isMini = r.mini;
      if (r && typeof r.alwaysOnTop === 'boolean') isPinned = r.alwaysOnTop;
      updateMiniUi();
    }
    const list = $('chatList');
    if (list) list.scrollTop = list.scrollHeight;
  }

  function showToast(msg) {
    const el = $('toast');
    if (!el) return;
    el.textContent = String(msg || '');
    el.classList.add('show');
    if (toastTimer) clearTimeout(toastTimer);
    toastTimer = setTimeout(() => el.classList.remove('show'), 2600);
  }

  function esc(s) {
    return (s === null || s === undefined ? '' : String(s))
      .replace(/&/g, '&amp;').replace(/</g, '&lt;').replace(/>/g, '&gt;').replace(/"/g, '&quot;');
  }

  function appendChatMsg(entry) {
    if (!entry || !entry.text) return;
    const list = $('chatList');
    if (!list) return;
    const div = document.createElement('div');
    const role = entry.role === 'user' ? 'user' : 'assistant';
    let cls = 'msg ' + role;
    if (entry.kind === 'alert') cls += ' alert';
    else if (entry.kind === 'digest') cls += ' digest';
    div.className = cls;
    div.innerHTML = esc(entry.text) + (entry.ts ? `<div class="msg-meta">${esc(entry.ts)}</div>` : '');
    list.appendChild(div);
    list.scrollTop = list.scrollHeight;
  }

  function renderChatForSelected() {
    const list = $('chatList');
    const banner = $('chatBanner');
    const inp = $('chatInp');
    if (!list) return;
    const p = pluginsMap[selectedId];
    list.innerHTML = '';
    if (!p) {
      if (banner) banner.textContent = '独立游戏陪玩对话 · 暂未选中游戏插件';
      if (inp) inp.placeholder = '将游戏插件放入 plugins/games/ 后重启江风即可使用…';
      return;
    }
    if (banner) {
      banner.textContent = `当前游戏窗：${p.name} · 纯内存不污染日常记忆；点「停止游玩」后自动生成 1 条【游戏记录·${p.name}】小报`;
    }
    if (inp) {
      inp.placeholder = p.chat_placeholder || `在这里和江风聊 ${p.name} 或下达指令…（Enter 发送）`;
    }
    const items = Array.isArray(p.chat_history) ? p.chat_history : [];
    if (!items.length) {
      appendChatMsg({
        role: 'assistant',
        kind: 'system',
        text: `已选中 ${p.name}。打开对应游戏后点上方「开始一起玩」，就能在这边边玩边聊啦。`,
      });
      return;
    }
    for (const it of items) appendChatMsg(it);
  }

  function badgeInfo(p) {
    if (p.status === 'error') return { cls: 'badge error', txt: '加载异常' };
    if (p.running) return { cls: 'badge running', txt: '江风正在玩' };
    if (p.connected) return { cls: 'badge detected', txt: '已检测到游戏' };
    return { cls: 'badge', txt: '未连接' };
  }

  function renderGlobalBadge() {
    const el = $('globalBadge');
    if (!el) return;
    const anyRun = pluginsList.some((p) => p && p.running);
    const anyConn = pluginsList.some((p) => p && p.connected);
    if (!pluginsList.length) {
      el.className = 'badge';
      el.textContent = '无插件';
    } else if (anyRun) {
      el.className = 'badge running';
      el.textContent = '游玩中';
    } else if (anyConn) {
      el.className = 'badge detected';
      el.textContent = `已装 ${pluginsList.length} 个插件`;
    } else {
      el.className = 'badge';
      el.textContent = `已装 ${pluginsList.length} 个插件`;
    }
  }

  function collectCardConfig(cardEl, p) {
    const cfg = Object.assign({}, p.config || {});
    cardEl.querySelectorAll('[data-cfg-key]').forEach((inp) => {
      const k = inp.dataset.cfgKey;
      if (!k) return;
      if (inp.type === 'number') {
        const n = Number(inp.value);
        if (!Number.isNaN(n)) cfg[k] = n;
      } else {
        cfg[k] = (inp.value || '').trim();
      }
    });
    return cfg;
  }

  function inferConfigFields(p) {
    if (Array.isArray(p.config_fields) && p.config_fields.length) return p.config_fields;
    const defs = p.default_config || p.config || {};
    return Object.keys(defs)
      .filter((k) => k !== 'mode' && k !== 'node_bin' && k !== 'instance')
      .map((k) => ({
        key: k,
        label: k,
        type: typeof defs[k] === 'number' ? 'number' : 'text',
      }));
  }

  function renderCards() {
    renderGlobalBadge();
    updateMiniUi();
    const wrap = $('gameCards');
    if (!wrap) return;

    if (!pluginsList.length) {
      wrap.innerHTML = `<div class="empty-guide">暂未安装游戏插件，将插件文件夹放入 <code>plugins/games/</code> 后重启江风即可使用。</div>`;
      return;
    }

    if (!selectedId || !pluginsMap[selectedId]) {
      const runningOne = pluginsList.find((p) => p.running);
      selectedId = (runningOne || pluginsList[0]).id;
    }

    wrap.innerHTML = '';
    for (const p of pluginsList) {
      const card = document.createElement('div');
      card.className = 'plugin-card' + (p.id === selectedId ? ' selected' : '');
      card.dataset.pluginId = p.id;

      const bi = badgeInfo(p);
      const modes = Array.isArray(p.modes) ? p.modes : [];
      const curMode = p.mode || (modes[0] && modes[0].id) || '';
      const fields = inferConfigFields(p);
      const cfg = p.config || {};

      let summaryTxt = '';
      if (p.status === 'error') {
        summaryTxt = '错误：' + (p.last_error || '插件加载异常');
      } else if (p.running) {
        summaryTxt = '当前局势：' + (p.summary || '已连接运行中');
      } else if (p.last_error) {
        summaryTxt = '最近提示：' + p.last_error;
      } else if (p.connected) {
        summaryTxt = '已检测到游戏在线，点「开始一起玩」即可接入。';
      } else {
        summaryTxt = p.description || '尚未检测到游戏运行。';
      }

      const logs = Array.isArray(p.recent_logs) ? p.recent_logs.slice(-5).reverse() : [];
      const logsHtml = logs.length
        ? logs.map((l) => `[${esc(l.ts)}] ${l.ok ? '✓' : '✗'} <strong>${esc(l.action)}</strong>：${esc(l.result)}`).join('<br>')
        : '最近操作记录：暂无';

      const modesHtml = modes.length
        ? `<div class="seg">${modes.map((m) =>
            `<button type="button" data-mode="${esc(m.id)}" class="${m.id === curMode ? 'active' : ''}">${esc(m.label || m.id)}</button>`
          ).join('')}</div>`
        : '';

      const fieldsHtml = fields.map((f) => {
        const val = cfg[f.key] !== undefined ? cfg[f.key] : ((p.default_config || {})[f.key] ?? '');
        if (f.type === 'select' && Array.isArray(f.options)) {
          const optsHtml = f.options.map((opt) => {
            const ov = (typeof opt === 'object' && opt !== null) ? opt.value : opt;
            const ol = (typeof opt === 'object' && opt !== null) ? (opt.label || opt.value) : opt;
            const sel = String(ov) === String(val) ? 'selected' : '';
            return `<option value="${esc(ov)}" ${sel}>${esc(ol)}</option>`;
          }).join('');
          return `<label class="cfg-field"><span>${esc(f.label || f.key)}</span>`
            + `<select class="inp-sm" data-cfg-key="${esc(f.key)}">${optsHtml}</select></label>`;
        }
        const wStyle = f.width ? `style="width:${esc(f.width)}"` : 'style="min-width:120px;flex:1;"';
        const minA = f.min !== undefined ? `min="${esc(f.min)}"` : '';
        const maxA = f.max !== undefined ? `max="${esc(f.max)}"` : '';
        const stepA = f.step !== undefined ? `step="${esc(f.step)}"` : '';
        const phA = f.placeholder ? `placeholder="${esc(f.placeholder)}"` : '';
        return `<label class="cfg-field"><span>${esc(f.label || f.key)}</span>`
          + `<input class="inp-sm" data-cfg-key="${esc(f.key)}" type="${esc(f.type || 'text')}" value="${esc(val)}" ${minA} ${maxA} ${stepA} ${phA} ${wStyle}></label>`;
      }).join('');

      const playDisabled = (p.status === 'error' || busyToggleMap[p.id]) ? 'disabled' : '';
      const playCls = p.running ? 'btn danger' : 'btn primary';
      const playTxt = p.running ? '停止游玩' : '开始一起玩';

      const notice = spaceNoticeMap[p.id];
      let noticeHtml = '';
      if (notice && !p.running) {
        if (notice.kind === 'refused') {
          const deferBtn = notice.can_defer
            ? `<button class="btn primary" data-act="defer" type="button">等她回来再玩</button>`
            : '';
          noticeHtml = `
            <div class="space-notice refused">
              <div>${esc(notice.message || '她现在正忙，暂时没法坐到电脑桌前。')}</div>
              <div class="space-notice-actions">
                ${deferBtn}
                <button class="btn" data-act="bypass" type="button">忽略小屋直接开</button>
              </div>
            </div>
          `;
        } else if (notice.kind === 'deferred') {
          const hhmm = (notice.run_at || '').slice(11, 16) || '稍后';
          noticeHtml = `
            <div class="space-notice deferred">
              <div>已约好：等她回卧室电脑桌就开玩（约 ${esc(hhmm)}）</div>
            </div>
          `;
        }
      }

      card.innerHTML = `
        <div class="game-card-head">
          <div class="game-title-wrap">
            <span class="game-name">🎮 ${esc(p.name)}</span>
            <span class="game-ver">v${esc(p.version || '1.0.0')}</span>
            <span class="${bi.cls}">${esc(bi.txt)}</span>
          </div>
          <div style="display:flex;gap:6px;">
            <button class="${playCls}" data-act="toggle" type="button" ${playDisabled}>${playTxt}</button>
          </div>
        </div>
        <div class="controls-row">
          ${modesHtml}
          ${fieldsHtml}
        </div>
        ${noticeHtml}
        <div class="summary-box">${esc(summaryTxt)}</div>
        <div class="logs-box">${logsHtml}</div>
      `;

      // 点击卡片切换底部游戏聊天绑定目标
      card.querySelector('.game-card-head').addEventListener('click', (ev) => {
        if (ev.target && ev.target.closest('button')) return;
        if (selectedId !== p.id) {
          selectedId = p.id;
          renderCards();
          renderChatForSelected();
        }
      });

      // 模式切换（仅传变更字段，允许后端按模式自动推荐默认实例等）
      card.querySelectorAll('.seg button').forEach((btn) => {
        btn.addEventListener('click', async () => {
          const newMode = btn.dataset.mode || '';
          const res = await api.setConfig({ game: p.id, mode: newMode, config: { mode: newMode } }).catch(() => null);
          if (res && res.ok && res.state) {
            upsertPluginState(res.state);
            showToast(`${p.name} 已切换为「${btn.textContent}」`);
          }
        });
      });

      // 配置输入框保存
      card.querySelectorAll('[data-cfg-key]').forEach((inp) => {
        inp.addEventListener('change', async () => {
          const nextCfg = collectCardConfig(card, p);
          const res = await api.setConfig({ game: p.id, mode: p.mode, config: nextCfg }).catch(() => null);
          if (res && res.ok && res.state) upsertPluginState(res.state);
        });
      });

      // 启动辅助（支持 space_policy: auto | defer | bypass）
      async function startWithPolicy(policy) {
        if (busyToggleMap[p.id]) return;
        busyToggleMap[p.id] = true;
        renderCards();
        try {
          selectedId = p.id;
          const nextCfg = collectCardConfig(card, p);
          const r = await api.start({ game: p.id, mode: p.mode, config: nextCfg, space_policy: policy });
          if (r && r.state) upsertPluginState(r.state);
          if (r && r.deferred) {
            spaceNoticeMap[p.id] = { kind: 'deferred', message: r.message || '', run_at: r.run_at || '' };
            showToast(r.message || '已约好等她回卧室电脑桌就开玩');
          } else if (r && r.refused) {
            spaceNoticeMap[p.id] = {
              kind: 'refused',
              message: r.message || r.error || '她现在正忙，暂时没法去电脑桌。',
              can_defer: !!r.can_defer,
            };
            showToast(r.message || '她现在正忙，可选择预约或忽略小屋直接开');
          } else if (r && r.ok) {
            delete spaceNoticeMap[p.id];
            showToast(`已连上 ${p.name}，已切为迷你悬浮窗（点右上「恢复」可展开）`);
            renderChatForSelected();
            await setMiniMode(true);
          } else {
            showToast((r && r.error) || `连接 ${p.name} 失败`);
          }
        } finally {
          busyToggleMap[p.id] = false;
          renderCards();
        }
      }

      const deferBtnEl = card.querySelector('[data-act="defer"]');
      if (deferBtnEl) deferBtnEl.addEventListener('click', () => startWithPolicy('defer'));
      const bypassBtnEl = card.querySelector('[data-act="bypass"]');
      if (bypassBtnEl) bypassBtnEl.addEventListener('click', () => startWithPolicy('bypass'));

      // 开始/停止按钮
      const toggleBtn = card.querySelector('[data-act="toggle"]');
      if (toggleBtn) {
        toggleBtn.addEventListener('click', async () => {
          if (p.running) {
            if (busyToggleMap[p.id]) return;
            busyToggleMap[p.id] = true;
            toggleBtn.disabled = true;
            try {
              selectedId = p.id;
              delete spaceNoticeMap[p.id];
              const r = await api.stop({ game: p.id });
              if (r && r.state) upsertPluginState(r.state);
              showToast(`已停止 ${p.name}，正在整理本局游戏记忆…`);
            } finally {
              busyToggleMap[p.id] = false;
              renderCards();
            }
          } else {
            await startWithPolicy('auto');
          }
        });
      }

      wrap.appendChild(card);
    }
  }

  function upsertPluginState(st) {
    if (!st || !st.id) return;
    if (st.running && spaceNoticeMap[st.id]) {
      delete spaceNoticeMap[st.id];
    }
    const prev = pluginsMap[st.id];
    if (prev && (!st.chat_history || !st.chat_history.length) && Array.isArray(prev.chat_history)) {
      st.chat_history = prev.chat_history;
    }
    pluginsMap[st.id] = st;
    const idx = pluginsList.findIndex((x) => x.id === st.id);
    if (idx >= 0) pluginsList[idx] = st;
    else pluginsList.push(st);
    renderCards();
  }

  async function refreshAll(syncChat) {
    const res = await api.getStatus().catch(() => null);
    if (!res || !res.ok) return;
    const arr = Array.isArray(res.plugins) ? res.plugins : Object.values(res.games || {});
    pluginsList = arr.filter((x) => x && x.id);
    for (const k of Object.keys(pluginsMap)) delete pluginsMap[k];
    for (const p of pluginsList) pluginsMap[p.id] = p;
    renderCards();
    if (syncChat) renderChatForSelected();
  }

  async function doSendChat() {
    if (busySend) return;
    if (!selectedId || !pluginsMap[selectedId]) {
      showToast('请先安装并选择一个游戏插件');
      return;
    }
    const inp = $('chatInp');
    const txt = (inp.value || '').trim();
    if (!txt) return;
    inp.value = '';
    busySend = true;
    $('sendBtn').disabled = true;
    try {
      const r = await api.sendChat({ game: selectedId, text: txt });
      if (!r || !r.ok) showToast((r && r.error) || '发送失败');
    } finally {
      busySend = false;
      $('sendBtn').disabled = false;
      inp.focus();
    }
  }

  if ($('refreshAllBtn')) {
    $('refreshAllBtn').addEventListener('click', async () => {
      await refreshAll(false);
      showToast('已刷新全部游戏插件状态');
    });
  }
  if ($('sendBtn')) $('sendBtn').addEventListener('click', doSendChat);
  if ($('chatInp')) {
    $('chatInp').addEventListener('keydown', (e) => {
      if (e.key === 'Enter' && !e.shiftKey) {
        e.preventDefault();
        doSendChat();
      }
    });
  }
  if ($('miniBtn')) {
    $('miniBtn').addEventListener('click', () => {
      setMiniMode(!isMini);
    });
  }
  if ($('pinBtn')) {
    $('pinBtn').addEventListener('click', async () => {
      isPinned = !isPinned;
      updateMiniUi();
      if (api && api.setPin) {
        const r = await api.setPin(isPinned).catch(() => null);
        if (r && typeof r.alwaysOnTop === 'boolean') isPinned = r.alwaysOnTop;
        updateMiniUi();
      }
      showToast(isPinned ? '已置顶（游戏内不沉底）' : '已取消置顶');
    });
  }
  document.addEventListener('mouseenter', () => {
    if (isMini && api && api.setOpacity) api.setOpacity(1.0);
  });
  document.addEventListener('mouseleave', () => {
    if (isMini && !document.hasFocus() && api && api.setOpacity) api.setOpacity(0.82);
  });
  if ($('minBtn')) $('minBtn').addEventListener('click', () => api.minimize());
  if ($('closeBtn')) $('closeBtn').addEventListener('click', () => api.close());

  api.onEvent((ev) => {
    if (!ev) return;
    const type = ev.event || ev.type || '';
    const d = ev.data || {};
    if (type === 'game_state' && d.state) {
      upsertPluginState(d.state);
    } else if (type === 'game_chat' && d.entry) {
      const gid = d.game || d.entry.game || selectedId;
      if (gid && pluginsMap[gid]) {
        if (!Array.isArray(pluginsMap[gid].chat_history)) pluginsMap[gid].chat_history = [];
        pluginsMap[gid].chat_history.push(d.entry);
      }
      if (!gid || gid === selectedId) {
        appendChatMsg(d.entry);
      }
    }
  });

  refreshAll(true);
})();
