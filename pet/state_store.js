/* 江风前端公共状态收口（Phase 4.4）：统一托管 worldState / emotion / liveWeather / layout，由 daemon:event 同步更新 */
(function (global) {
  const _state = {
    worldState: null,
    activeSomatics: [],
    somaticSummary: '',
    emotion: 'calm',
    emotionLabel: '平静',
    liveWeather: null,
    layout: null,
    embedBackfill: null,
  };
  const _subs = new Set();

  function get() {
    return Object.assign({}, _state);
  }

  function patch(partial) {
    if (!partial || typeof partial !== 'object') return get();
    let changed = false;
    for (const k of Object.keys(partial)) {
      if (partial[k] !== undefined && _state[k] !== partial[k]) {
        _state[k] = partial[k];
        changed = true;
      }
    }
    if (changed) {
      const snap = get();
      _subs.forEach((fn) => {
        try { fn(snap, partial); } catch (_e) {}
      });
    }
    return get();
  }

  function applyDaemonEvent(ev) {
    if (!ev || typeof ev !== 'object') return get();
    const type = ev.event || ev.type || '';
    const d = ev.data || {};
    if (type === 'space_state' && d.state) {
      const upd = { worldState: d.state };
      if (Array.isArray(d.active_somatics)) upd.activeSomatics = d.active_somatics;
      if (typeof d.somatic_summary === 'string') upd.somaticSummary = d.somatic_summary;
      return patch(upd);
    }
    if (type === 'world_layout' && d.layout) {
      return patch({ layout: d.layout });
    }
    if (type === 'weather' && d) {
      return patch({ liveWeather: d.weather || d });
    }
    if (type === 'emotion' || type === 'state' || type === 'pet_state') {
      const upd = {};
      if (d.live2d_emotion) upd.emotion = d.live2d_emotion;
      if (d.emotion) upd.emotionLabel = d.emotion;
      return patch(upd);
    }
    if (type === 'embed_backfill') {
      return patch({ embedBackfill: d });
    }
    return get();
  }

  function subscribe(fn) {
    if (typeof fn !== 'function') return () => {};
    _subs.add(fn);
    return () => _subs.delete(fn);
  }

  global.KawakazeStore = { get, patch, applyDaemonEvent, subscribe };
})(typeof window !== 'undefined' ? window : globalThis);
