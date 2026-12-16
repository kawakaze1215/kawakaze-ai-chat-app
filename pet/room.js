/* 江风的小屋 2.5D 绘本矢量视图渲染器（独立副窗，纯展示与交互，后台核心大脑永不暂停） */
(function () {
  const api = window.kawakazeRoom;
  const stageShell = document.getElementById('stageShell');
  const stage = document.getElementById('stage');
  const roomBaseLayer = document.getElementById('room-base-layer');
  const windowFxLayer = document.getElementById('window-fx-layer');
  const furnitureLayer = document.getElementById('furniture-layer');
  const doorHotspot = document.getElementById('door-hotspot');
  const stoveHotspot = document.getElementById('stove-hotspot');
  const vanityHotspot = document.getElementById('vanity-hotspot');
  const tubHotspot = document.getElementById('tub-hotspot');
  const outdoorHotspotLayer = document.getElementById('outdoor-hotspot-layer');
  const overviewLayer = document.getElementById('overview-layer');
  const chibiActor = document.getElementById('chibi-actor');
  const chibiInner = document.getElementById('chibi-inner');
  const chibiFrame = document.getElementById('chibi-frame');
  const miniBubble = document.getElementById('status-mini-bubble');
  const outingSign = document.getElementById('outing-sign');
  const outdoorBadge = document.getElementById('outdoor-badge');
  const roomStatusHint = document.getElementById('room-status-hint');
  const roomPillsEl = document.getElementById('roomPills');
  const followBtn = document.getElementById('followBtn');
  const atmosphereLayer = document.getElementById('atmosphere-layer');
  const nightLampGlow = document.getElementById('night-lamp-glow');
  const lightningFlash = document.getElementById('lightning-flash');
  const winterSnowSill = document.getElementById('winter-snow-sill');
  const hotspotBubble = document.getElementById('hotspot-bubble');
  const hotspotTitle = document.getElementById('hotspot-title');
  const hotspotBody = document.getElementById('hotspot-body');
  const storageDrawer = document.getElementById('storage-drawer');
  const storageList = document.getElementById('storageList');
  const tabFurniture = document.getElementById('tabFurniture');
  const tabScenes = document.getElementById('tabScenes');
  const actionPill = document.getElementById('actionPill');

  let roomBaseSvg = '';
  let roomsCatalog = [];
  let roomSvgs = {};
  let panoramaSvg = '';
  let panoramaMeta = {};
  let viewRoomId = 'bedroom';
  let followHer = true;
  let catalog = [];
  let layout = { items: [] };
  let furnitureSvgs = {};
  let scenesCatalog = [];
  let sceneSvgs = {};
  let curDrawerTab = 'furniture';
  let previewSceneId = '';
  let activeSceneId = '';
  let renderedRoomKey = '';
  let worldState = null;
  let activeSomatics = [];
  let somaticSummary = '';
  let weatherSnap = null;
  let curEmotion = 'calm';
  let touchPoseTimer = null;

  // 角色平滑位移状态（单间直线缓动 + 全景连体图门洞 BFS 路径点寻路）
  let charPos = { x: 374, y: 394 };
  let charTarget = { x: 374, y: 394 };
  let charRoomId = 'bedroom';
  let charPanoNode = 'br_bed';
  let panoWalkQueue = [];
  let charZ = 34;
  let charFacing = 1;
  let charWalking = false;
  let charSleeping = false;
  let moveRaf = null;
  let moveLastTs = 0;
  let bubbleTimer = null;
  let lightningTimer = null;
  let lightningHideTimer = null;
  let isThunderActive = false;

  // 连体全景大地图（1200x760）等比铺满 800x560 舞台的参数
  const PANO_W = 1200;
  const PANO_H = 760;
  const PANO_SCALE = 800 / PANO_W;
  const PANO_OX = 0;
  const PANO_OY = (560 - PANO_H * PANO_SCALE) / 2;

  function stopLightning() {
    isThunderActive = false;
    if (lightningTimer) { clearTimeout(lightningTimer); lightningTimer = null; }
    if (lightningHideTimer) { clearTimeout(lightningHideTimer); lightningHideTimer = null; }
    if (lightningFlash) lightningFlash.classList.remove('on');
  }

  function scheduleLightning() {
    if (!isThunderActive || document.hidden) return;
    if (lightningTimer) clearTimeout(lightningTimer);
    const delayMs = 9000 + Math.floor(Math.random() * 9000);
    lightningTimer = setTimeout(() => {
      if (!isThunderActive || document.hidden) return;
      if (lightningFlash) {
        lightningFlash.classList.add('on');
        lightningHideTimer = setTimeout(() => {
          if (lightningFlash) lightningFlash.classList.remove('on');
        }, 180);
      }
      scheduleLightning();
    }, delayMs);
  }

  document.addEventListener('visibilitychange', () => {
    if (document.hidden) {
      if (lightningTimer) { clearTimeout(lightningTimer); lightningTimer = null; }
      if (lightningHideTimer) { clearTimeout(lightningHideTimer); lightningHideTimer = null; }
      if (lightningFlash) lightningFlash.classList.remove('on');
    } else if (isThunderActive) {
      scheduleLightning();
    }
  });
  window.addEventListener('beforeunload', stopLightning);

  function fitStage() {
    const sw = stageShell.clientWidth || 820;
    const sh = stageShell.clientHeight || 580;
    const scale = Math.min((sw - 16) / 800, (sh - 16) / 560, 1.25);
    stage.style.transform = `scale(${Math.max(0.45, scale)})`;
  }
  window.addEventListener('resize', fitStage);
  fitStage();

  const SVG_ALLOWED_TAGS = new Set([
    'svg', 'g', 'defs', 'clippath', 'mask', 'pattern', 'symbol',
    'lineargradient', 'radialgradient', 'stop',
    'path', 'circle', 'ellipse', 'rect', 'line', 'polygon', 'polyline',
    'text', 'tspan', 'title', 'desc',
    'filter', 'fegaussianblur', 'fedropshadow', 'feoffset', 'fecolormatrix',
    'femerge', 'femergenode', 'feblend', 'feflood', 'fecomposite',
  ]);
  const SVG_ALLOWED_ATTRS = new Set([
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
  const SVG_URL_ATTRS = new Set(['clip-path', 'mask', 'filter', 'fill', 'stroke']);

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
    if (!SVG_ALLOWED_TAGS.has(tag)) return null;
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
      if (!SVG_ALLOWED_ATTRS.has(lower)) {
        el.removeAttribute(name);
        continue;
      }
      if (lower === 'style') {
        const cleanStyle = sanitizeSvgStyle(val);
        if (cleanStyle) el.setAttribute(name, cleanStyle);
        else el.removeAttribute(name);
        continue;
      }
      if (SVG_URL_ATTRS.has(lower) && /url\s*\(/i.test(val) && !/^url\(\s*['"]?#[A-Za-z_][A-Za-z0-9_.:-]*['"]?\s*\)$/i.test(val)) {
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

  function parseSvgNode(rawSvg) {
    if (!rawSvg) return null;
    try {
      const doc = new DOMParser().parseFromString(String(rawSvg), 'image/svg+xml');
      const root = doc && doc.documentElement;
      if (!root || String(root.nodeName).toLowerCase() !== 'svg') return null;
      if (!sanitizeSvgElement(root)) return null;
      return document.importNode(root, true);
    } catch (_e) {
      return null;
    }
  }

  function postChibiPose(opts) {
    try {
      if (chibiFrame && chibiFrame.contentWindow) {
        chibiFrame.contentWindow.postMessage(Object.assign({ type: 'roomPose' }, opts), '*');
      }
    } catch (_e) {}
  }

  function renderRoomBase(svgText) {
    roomBaseLayer.replaceChildren();
    const node = parseSvgNode(svgText);
    if (node) roomBaseLayer.appendChild(node);
  }

  function applySkyAndSnowToSvg(svgRoot, roomId, tod, isRain, showSnow) {
    if (!svgRoot) return [];
    const skyPane = svgRoot.querySelector('#window-sky-pane');
    const sunbeam = svgRoot.querySelector('#window-sunbeam');
    const oldSnow = svgRoot.querySelector('.dynamic-winter-snow');
    if (oldSnow) oldSnow.remove();
    let skyPts = [];
    if (skyPane) {
      const skyMap = {
        dawn: '#f7d7b8',
        noon: '#bfe4f7',
        afternoon: '#cde6f5',
        dusk: '#e8a88c',
        night: '#283d5e',
      };
      skyPane.setAttribute('fill', isRain ? '#8aa3b8' : (skyMap[tod] || '#bfe4f7'));
      const rawPts = String(skyPane.getAttribute('points') || '').trim().split(/\s+/);
      skyPts = rawPts.map((pair) => {
        const [px, py] = pair.split(',').map(Number);
        return (Number.isFinite(px) && Number.isFinite(py)) ? { x: px, y: py } : null;
      }).filter(Boolean);

      if (roomId !== 'courtyard' && showSnow && skyPts.length === 4) {
        const br = skyPts[2];
        const bl = skyPts[3];
        const lerp = (t, dy) => `${(bl.x + (br.x - bl.x) * t).toFixed(1)},${(bl.y + (br.y - bl.y) * t + dy).toFixed(1)}`;
        const d = `M${lerp(0, 0)} L${lerp(0, -5.5)} `
          + `Q${lerp(0.16, -10.5)} ${lerp(0.32, -6.5)} `
          + `Q${lerp(0.50, -11.5)} ${lerp(0.68, -6.0)} `
          + `Q${lerp(0.84, -10.0)} ${lerp(1, -5.0)} `
          + `L${lerp(1, 0)} Z`;
        const snowPath = document.createElementNS('http://www.w3.org/2000/svg', 'path');
        snowPath.setAttribute('class', 'dynamic-winter-snow');
        snowPath.setAttribute('d', d);
        snowPath.setAttribute('fill', '#ffffff');
        snowPath.setAttribute('stroke', '#c8d9e6');
        snowPath.setAttribute('stroke-width', '1.4');
        snowPath.setAttribute('stroke-linejoin', 'round');
        snowPath.setAttribute('opacity', '0.92');
        const winGroup = skyPane.parentElement;
        if (winGroup) {
          const firstMullion = winGroup.querySelector('line');
          if (firstMullion) winGroup.insertBefore(snowPath, firstMullion);
          else skyPane.insertAdjacentElement('afterend', snowPath);
        }
      }
    }
    if (sunbeam) {
      sunbeam.setAttribute('opacity', (tod === 'night' || isRain) ? '0.03' : (tod === 'dusk' ? '0.24' : '0.28'));
    }
    return skyPts;
  }

  function currentAtmosphereInfo() {
    const now = new Date();
    const h = now.getHours();
    const month = now.getMonth() + 1;
    let tod = 'noon';
    if (h >= 5 && h < 9) tod = 'dawn';
    else if (h >= 9 && h < 14) tod = 'noon';
    else if (h >= 14 && h < 17) tod = 'afternoon';
    else if (h >= 17 && h < 20) tod = 'dusk';
    else tod = 'night';
    const desc = String((weatherSnap && (weatherSnap.desc || weatherSnap.cond)) || '');
    const isRain = /雨|雷/.test(desc);
    const isThunder = /雷|暴/.test(desc);
    const isSnow = /雪/.test(desc);
    const isWinter = (month === 12 || month === 1 || month === 2);
    return { month, tod, desc, isRain, isThunder, isSnow, isWinter };
  }

  /* ---------- 5 时段 × 4 天气 × 四季动态氛围 ---------- */
  function updateAtmosphere() {
    const { month, tod, desc, isRain, isThunder, isSnow, isWinter } = currentAtmosphereInfo();

    atmosphereLayer.className = '';
    atmosphereLayer.classList.add('tod-' + tod);
    if (isRain) atmosphereLayer.classList.add('wx-rain');
    nightLampGlow.classList.toggle(
      'on',
      !activeSceneId && viewRoomId !== 'courtyard' && viewRoomId !== 'overview' && (tod === 'night' || tod === 'dusk')
    );
    if (winterSnowSill) {
      winterSnowSill.classList.remove('show');
    }
    if (isThunder) {
      if (!isThunderActive) {
        isThunderActive = true;
        scheduleLightning();
      }
    } else {
      stopLightning();
    }

    // 同步窗外天空色、动态窗面积雪、连体全景夜间室内暖灯晕与冬季薄雪
    let skyPts = [];
    if (!activeSceneId && viewRoomId === 'overview' && overviewLayer) {
      const panoSvgNode = overviewLayer.querySelector('#pano-canvas > svg');
      if (panoSvgNode) {
        const skyMap = {
          dawn: '#f7d7b8', noon: '#bfe4f7', afternoon: '#cde6f5', dusk: '#e8a88c', night: '#283d5e',
        };
        const skyFill = isRain ? '#8aa3b8' : (skyMap[tod] || '#bfe4f7');
        const mainSky = panoSvgNode.querySelector('#window-sky-pane');
        if (mainSky) mainSky.setAttribute('fill', skyFill);
        panoSvgNode.querySelectorAll('.pano-win-pane').forEach((p) => p.setAttribute('fill', skyFill));
        const ng = panoSvgNode.querySelector('#pano-night-glow');
        if (ng) ng.style.display = (tod === 'night' || tod === 'dusk') ? 'inline' : 'none';
        const sn = panoSvgNode.querySelector('#pano-winter-snow');
        if (sn) sn.style.display = (isWinter || isSnow) ? 'inline' : 'none';
      }
      // 连体全景雨雪/季节轻量粒子覆盖庭院天空区域
      windowFxLayer.style.left = '0px';
      windowFxLayer.style.top = '0px';
      windowFxLayer.style.width = '800px';
      windowFxLayer.style.height = '560px';
      windowFxLayer.style.clipPath = 'none';
      windowFxLayer.style.display = '';
    } else {
      skyPts = applySkyAndSnowToSvg(
        roomBaseLayer.querySelector('svg'),
        viewRoomId,
        tod,
        isRain,
        !activeSceneId && (isWinter || isSnow)
      );
      if (!activeSceneId && skyPts.length === 4) {
        const xs = skyPts.map((p) => p.x);
        const ys = skyPts.map((p) => p.y);
        const minX = Math.min(...xs);
        const maxX = Math.max(...xs);
        const minY = Math.min(...ys);
        const maxY = Math.max(...ys);
        const w = Math.max(1, maxX - minX);
        const h = Math.max(1, maxY - minY);
        windowFxLayer.style.left = minX.toFixed(1) + 'px';
        windowFxLayer.style.top = minY.toFixed(1) + 'px';
        windowFxLayer.style.width = w.toFixed(1) + 'px';
        windowFxLayer.style.height = h.toFixed(1) + 'px';
        const poly = skyPts.map((p) => `${(((p.x - minX) / w) * 100).toFixed(1)}% ${(((p.y - minY) / h) * 100).toFixed(1)}%`).join(', ');
        windowFxLayer.style.clipPath = `polygon(${poly})`;
        windowFxLayer.style.display = roomBaseLayer.querySelector('#window-sky-pane') ? '' : 'none';
      } else {
        windowFxLayer.style.display = 'none';
      }
    }

    // 窗外/户外天气与季节轻量粒子
    windowFxLayer.replaceChildren();
    let mode = '';
    if (isRain) mode = 'rain';
    else if (isSnow) mode = 'snow';
    else if (month >= 3 && month <= 5) mode = 'spring';
    else if (month >= 9 && month <= 11) mode = 'autumn';

    if (mode) {
      const fxW = Math.max(120, parseFloat(windowFxLayer.style.width) || 136);
      const wide = fxW > 300;
      const count = mode === 'rain' ? (wide ? 22 : 12) : (wide ? 12 : 7);
      for (let i = 0; i < count; i++) {
        const el = document.createElement('div');
        el.className = 'fx-particle';
        el.style.left = (8 + Math.round(((i + 0.5) / count) * (fxW - 16))) + 'px';
        el.style.setProperty('--dur', (mode === 'rain' ? (1.1 + (i % 3) * 0.25) : (3.6 + (i % 4) * 0.7)) + 's');
        el.style.setProperty('--delay', (-i * 0.55) + 's');
        if (mode === 'rain') {
          el.style.width = '1.8px'; el.style.height = '14px';
          el.style.background = 'rgba(210, 236, 255, 0.78)';
        } else if (mode === 'snow') {
          el.style.width = '5px'; el.style.height = '5px';
          el.style.borderRadius = '50%'; el.style.background = '#ffffff';
        } else if (mode === 'spring') {
          el.style.width = '7px'; el.style.height = '5px';
          el.style.borderRadius = '60% 40%'; el.style.background = '#ffb7c5';
        } else {
          el.style.width = '7px'; el.style.height = '5px';
          el.style.borderRadius = '40% 60%'; el.style.background = '#e28a4f';
        }
        windowFxLayer.appendChild(el);
      }
    }

    const wEl = document.getElementById('vWeather');
    if (wEl) {
      const temp = (weatherSnap && weatherSnap.temp !== undefined) ? ` ${weatherSnap.temp}°C` : '';
      wEl.textContent = (desc || '晴') + temp;
    }
  }

  /* ---------- 家具图层 + 点击真实生活痕迹气泡 ---------- */
  function buildHotspotStory(itemId, name) {
    const st = (worldState && worldState.status) || {};
    const tl = (worldState && worldState.daily_timeline) || [];
    const browsing = (worldState && worldState.recent_browsing) || [];
    const inv = (worldState && worldState.inventory) || [];
    const latestMatch = (re) => {
      for (let i = tl.length - 1; i >= 0; i--) {
        if (re.test(String(tl[i].text || ''))) return tl[i];
      }
      return null;
    };

    if (itemId === 'bed') {
      const m = latestMatch(/睡|歇|躺|被窝|醒/);
      const base = m ? `最近记录（${m.ts || '今天'}）：${m.text}` : '被子叠得还算整齐，随时能钻进去歇会儿。';
      return `${base}\n当前精力：${Math.round(Number(st.energy || 0))}/100`;
    }
    if (itemId === 'desk') {
      if (browsing.length > 0) {
        const last = browsing[browsing.length - 1];
        return `刚才刷到：「${last.title || last.topic || '小帖子'}」\n${String(last.summary || '').slice(0, 56)}`;
      }
      const m = latestMatch(/电脑|网页|手机|约稿|资料/);
      return m ? `最近记录（${m.ts || '今天'}）：${m.text}` : '屏幕亮着淡蓝微光，桌面收拾得挺利索。';
    }
    const resolveIngredientName = (ingId) => {
      const builtinIng = { tomato: '番茄', bokchoy: '小青菜', strawberry: '草莓', potato: '土豆', pepper: '青椒', crucian: '小鲫鱼', grass_carp: '草鱼' };
      if (builtinIng[ingId]) return builtinIng[ingId];
      const cc = (worldState && worldState.custom_catalogs) || {};
      const fromRec = (cc.recipes || []).find((r) => r && r.ingredient_id === ingId);
      if (fromRec && fromRec.ingredient_name) return fromRec.ingredient_name;
      const fromCrop = (cc.crops || []).find((c) => c && c.crop_id === ingId);
      if (fromCrop && fromCrop.name) return fromCrop.name;
      const fromFish = (cc.fish || []).find((f) => f && f.fish_id === ingId);
      if (fromFish && fromFish.name) return fromFish.name;
      return ingId;
    };

    if (itemId === 'fridge') {
      const foods = inv.filter((i) => i && i.category === 'food' && Number(i.count || 0) > 0);
      const pantry = (worldState && worldState.pantry) || {};
      const pKeys = Object.keys(pantry).filter((k) => Number(pantry[k] || 0) > 0);
      if (!foods.length && !pKeys.length) {
        return '小冰箱里空空的，囤点零食或等院子菜熟了就满起来啦。';
      }
      const blocks = [];
      if (foods.length) {
        const fLines = foods.slice(0, 6).map((f) => {
          const orig = f.origin ? `（${f.origin}）` : '';
          return `· ${f.name} ×${f.count}${orig}`;
        });
        blocks.push('冷藏零食/饮品：\n' + fLines.join('\n'));
      }
      if (pKeys.length) {
        const pLines = pKeys.slice(0, 6).map((k) => `· ${resolveIngredientName(k)} ×${pantry[k]}`);
        blocks.push('新鲜食材（保鲜层）：\n' + pLines.join('\n'));
      }
      return blocks.join('\n');
    }
    if (itemId === 'storage_box') {
      const misc = inv.filter(
        (i) => i && i.category !== 'device' && i.category !== 'food' && Number(i.count || 0) > 0
      );
      if (!misc.length) {
        return '小木箱里空空的，备用的小东西和花籽都会收在这里。';
      }
      const lines = misc.slice(0, 8).map((it) => {
        const orig = it.origin ? `（${it.origin}）` : '';
        return `· ${it.name} ×${it.count}${orig}`;
      });
      return '收纳小木箱里的杂物与备用：\n' + lines.join('\n');
    }
    if (itemId === 'coffee_table') {
      const m = latestMatch(/茶几|掌机|点心|喝|茶|外卖/);
      return m ? `最近记录（${m.ts || '今天'}）：${m.text}` : '暖木小茶几上摆着水杯和随手搁着的小东西。';
    }
    if (itemId === 'sofa') {
      const m = latestMatch(/沙发|掌机|游戏|发呆|听歌/);
      return m ? `最近记录（${m.ts || '今天'}）：${m.text}` : '软乎乎的布艺沙发，靠垫稍微有点歪，是她常窝的角落。';
    }
    if (itemId === 'corkboard') {
      const tasks = (worldState && worldState.pending_tasks) || [];
      if (tasks.length > 0) {
        return '板上钉着待办：' + tasks.slice(0, 2).map((t) => t.action).join('；');
      }
      return '软木板上钉着几张随手记的便利贴和晴天拍的小风景。';
    }
    if (itemId === 'stove') {
      const pantry = (worldState && worldState.pantry) || {};
      const pKeys = Object.keys(pantry).filter((k) => Number(pantry[k] || 0) > 0);
      const pantryLine = pKeys.length
        ? '厨房新鲜食材：' + pKeys.map((k) => `${resolveIngredientName(k)}×${pantry[k]}`).join('、')
        : '锅子刷得干干净净，等庭院种出菜就能直接开火炖家常菜啦。';
      const m = latestMatch(/煮|做饭|炒|炖|泡茶|热茶|烧水|番茄炒蛋|鱼汤|焖土豆/);
      return (m ? `最近下厨/泡茶（${m.ts || '今天'}）：${m.text}\n` : '') + pantryLine;
    }
    if (itemId === 'vanity') {
      const m = latestMatch(/洗漱|刷牙|洗脸|理了理头发/);
      const base = m ? `最近洗漱（${m.ts || '今天'}）：${m.text}` : '镜面擦得亮晶晶的，牙刷杯和洗手液码得整整齐齐。';
      return `${base}\n当前清洁度：${Math.round(Number(st.cleanliness || 85))}/100`;
    }
    if (itemId === 'bathtub') {
      const m = latestMatch(/洗澡|泡澡|热水澡|洗头/);
      const base = m ? `最近泡澡（${m.ts || '今天'}）：${m.text}` : '浴缸里飘着一只小黄鸭，累了随时可以放热水慢慢泡个澡。';
      return `${base}\n当前清洁度：${Math.round(Number(st.cleanliness || 85))}/100`;
    }
    if (itemId === 'door') {
      const ao = worldState && worldState.active_outing;
      if (ao && ao.place) {
        return `最近一次外出：${ao.place}\n${ao.story ? ao.story.slice(0, 64) : '出去透了透气。'}`;
      }
      const m = latestMatch(/出门|外出|河边|公园|商业街|咖啡店/);
      return m ? `最近出门（${m.ts || '今天'}）：${m.text}` : '门边放着小地垫和常用出门小物，天气好就会溜达一圈。';
    }
    return `${name}安安静静地摆在屋里。`;
  }

  function showHotspot(title, body, x, y) {
    hotspotTitle.textContent = title;
    hotspotBody.textContent = body;
    const left = Math.max(16, Math.min(544, x - 110));
    const top = Math.max(16, Math.min(430, y - 108));
    hotspotBubble.style.left = left + 'px';
    hotspotBubble.style.top = top + 'px';
    hotspotBubble.classList.add('show');
    if (bubbleTimer) clearTimeout(bubbleTimer);
    bubbleTimer = setTimeout(() => hotspotBubble.classList.remove('show'), 6500);
  }

  stage.addEventListener('click', (e) => {
    if (!e.target.closest('.furn-node') && !e.target.closest('#door-hotspot')
        && !e.target.closest('#stove-hotspot') && !e.target.closest('#vanity-hotspot')
        && !e.target.closest('#tub-hotspot') && !e.target.closest('.pano-click-item')
        && !e.target.closest('.outdoor-hotspot')
        && !e.target.closest('#courtyard-mailbox') && !e.target.closest('#courtyard-pond')
        && !e.target.closest('[id^="courtyard-flowerbed-"]') && !e.target.closest('[id^="courtyard-plot-"]')
        && !e.target.closest('#chibi-actor') && !e.target.closest('#hotspot-bubble')) {
      hotspotBubble.classList.remove('show');
    }
  });

  function parseTsMs(ts) {
    if (!ts) return NaN;
    return Date.parse(String(ts).replace(' ', 'T'));
  }

  function growthPctText(startTs, endTs) {
    const t0 = parseTsMs(startTs);
    const t1 = parseTsMs(endTs);
    if (!Number.isFinite(t0) || !Number.isFinite(t1) || t1 <= t0) return '';
    const pct = Math.max(0, Math.min(100, Math.round(((Date.now() - t0) / (t1 - t0)) * 100)));
    return `（进度 ${pct}%）`;
  }

  function svgEl(tag, attrs) {
    const el = document.createElementNS('http://www.w3.org/2000/svg', tag);
    Object.keys(attrs || {}).forEach((k) => el.setAttribute(k, String(attrs[k])));
    return el;
  }

  function renderCourtyardDynamicLayer(svgRoot, customAnchors) {
    if (!svgRoot) return;
    const cy = (worldState && worldState.courtyard) || {};
    const mailbox = Array.isArray(cy.mailbox) ? cy.mailbox : [];
    const badge = svgRoot.querySelector('#mailbox-alert-badge');
    if (badge) {
      badge.style.display = mailbox.length > 0 ? 'inline' : 'none';
    }
    const getAnc = (kind, idx) => courtyardAnchor(kind, idx, customAnchors);

    const oldLayer = svgRoot.querySelector('.courtyard-dynamic-layer');
    if (oldLayer) oldLayer.remove();
    const dyn = svgEl('g', { class: 'courtyard-dynamic-layer', 'pointer-events': 'none' });

    // 1) 3x3 菜地轻量绘本风阶段矢量（嫩芽 / 成长 / 成熟结果，支持活图鉴自带色与哈希柔色）
    const plots = Array.isArray(cy.plots) ? cy.plots : [];
    const cropColors = {
      tomato: '#e65545', strawberry: '#ef5b78', bokchoy: '#88cf6b',
      potato: '#d9a45b', pepper: '#57b85e',
    };
    const softCropFallback = ['#e87d63', '#8cc777', '#e6a35c', '#c97da8', '#78b892', '#df6d7d'];
    const softFlowerFallback = [
      ['#f4a7b9', '#fbe3a8'], ['#b5c9eb', '#e8f1fb'], ['#d7b9e8', '#f6e7b8'],
      ['#f7c59f', '#fff3d6'], ['#f8f4ea', '#c8deb5'], ['#a7d8c9', '#eef8f3'],
    ];
    const softFishFallback = [
      ['#e88d67', '#fde8d7'], ['#7baec4', '#d9eef7'], ['#8bb89d', '#d9eee0'], ['#d995a8', '#fce4eb'],
    ];
    const hashStr = (s) => {
      let h = 2166136261;
      const str = String(s || '');
      for (let i = 0; i < str.length; i++) {
        h ^= str.charCodeAt(i);
        h = Math.imul(h, 16777619);
      }
      return (h >>> 0);
    };
    const pickCropColor = (pl) => {
      if (pl && typeof pl.color === 'string' && pl.color.startsWith('#')) return pl.color;
      if (pl && cropColors[pl.crop_id]) return cropColors[pl.crop_id];
      return softCropFallback[hashStr((pl && (pl.name || pl.crop_id)) || '') % softCropFallback.length];
    };
    plots.forEach((pl, idx) => {
      if (!pl || !pl.name) return;
      const pt = getAnc('plot', idx);
      const stage = pl.stage || 'seed';
      const g = svgEl('g', { transform: `translate(${pt.x.toFixed(1)}, ${pt.y.toFixed(1)})` });
      if (stage === 'seed') {
        g.appendChild(svgEl('path', { d: 'M0,2 L0,-6', stroke: '#4d7f44', 'stroke-width': 2, 'stroke-linecap': 'round' }));
        g.appendChild(svgEl('ellipse', { cx: -4, cy: -6, rx: 4, ry: 2.3, transform: 'rotate(-22 -4 -6)', fill: '#88c973', stroke: '#4b6e42', 'stroke-width': 1.1 }));
        g.appendChild(svgEl('ellipse', { cx: 4, cy: -6, rx: 4, ry: 2.3, transform: 'rotate(22 4 -6)', fill: '#97d682', stroke: '#4b6e42', 'stroke-width': 1.1 }));
      } else if (stage === 'growing') {
        g.appendChild(svgEl('ellipse', { cx: 0, cy: -4, rx: 11, ry: 6, fill: '#6fb35f', stroke: '#47683e', 'stroke-width': 1.4 }));
        g.appendChild(svgEl('ellipse', { cx: -5, cy: -8, rx: 6, ry: 4.5, fill: '#86c973', stroke: '#47683e', 'stroke-width': 1.3 }));
        g.appendChild(svgEl('ellipse', { cx: 5, cy: -8, rx: 6, ry: 4.5, fill: '#7cc06a', stroke: '#47683e', 'stroke-width': 1.3 }));
      } else {
        const fc = pickCropColor(pl);
        g.appendChild(svgEl('ellipse', { cx: 0, cy: -5, rx: 13, ry: 7.5, fill: '#5ea450', stroke: '#43643b', 'stroke-width': 1.5 }));
        g.appendChild(svgEl('ellipse', { cx: -5, cy: -10, rx: 7, ry: 5, fill: '#79be68', stroke: '#43643b', 'stroke-width': 1.3 }));
        g.appendChild(svgEl('ellipse', { cx: 6, cy: -9, rx: 6.5, ry: 5, fill: '#72b661', stroke: '#43643b', 'stroke-width': 1.3 }));
        g.appendChild(svgEl('circle', { cx: -6, cy: -5, r: 3.4, fill: fc, stroke: '#5a4332', 'stroke-width': 1.1 }));
        g.appendChild(svgEl('circle', { cx: 4, cy: -4, r: 3.6, fill: fc, stroke: '#5a4332', 'stroke-width': 1.1 }));
        g.appendChild(svgEl('circle', { cx: 0, cy: -11, r: 3.3, fill: fc, stroke: '#5a4332', 'stroke-width': 1.1 }));
        g.appendChild(svgEl('circle', { cx: 10, cy: -14, r: 2.1, fill: '#fff3a1' }));
      }
      dyn.appendChild(g);
    });

    // 2) 进门口 2 个花坛阶段矢量（嫩芽 / 含苞 / 盛开，支持活图鉴自带色与哈希绘本色，绝不乱画成向日葵黄）
    const fbs = Array.isArray(cy.flowerbeds) ? cy.flowerbeds : [];
    const flowerColors = {
      sunflower: ['#ffd147', '#6f4a2e'],
      hydrangea: ['#9dc8f0', '#e3f1fc'],
      daisy: ['#ffffff', '#f5c74b'],
      rose: ['#f07a8c', '#c7485d'],
      lavender: ['#b28ee6', '#8d66cc'],
      gardenia: ['#fffdf7', '#d9e6b8'],
      jasmine: ['#fffef9', '#e2edc4'],
      tulip: ['#f28da8', '#ffe08a'],
      osmanthus: ['#f5c969', '#d99a3c'],
    };
    const pickFlowerColors = (fb) => {
      if (fb && Array.isArray(fb.color) && fb.color.length >= 2) return [fb.color[0], fb.color[1]];
      if (fb && typeof fb.color === 'string' && fb.color.startsWith('#')) return [fb.color, '#f6e7b8'];
      if (fb && flowerColors[fb.flower_id]) return flowerColors[fb.flower_id];
      return softFlowerFallback[hashStr((fb && (fb.name || fb.flower_id)) || '') % softFlowerFallback.length];
    };
    fbs.forEach((fb, idx) => {
      if (!fb || !fb.name) return;
      const pt = getAnc('flowerbed', idx);
      const stage = fb.stage || 'seed';
      const [petal, center] = pickFlowerColors(fb);
      const g = svgEl('g', { transform: `translate(${pt.x.toFixed(1)}, ${pt.y.toFixed(1)})` });
      const offsets = [-12, 0, 12];
      offsets.forEach((ox, k) => {
        const oy = k === 1 ? -2 : 2;
        if (stage === 'seed') {
          g.appendChild(svgEl('path', { d: `M${ox},${oy} L${ox},${oy - 7}`, stroke: '#548c49', 'stroke-width': 2 }));
          g.appendChild(svgEl('circle', { cx: ox, cy: oy - 8, r: 2.5, fill: '#88c973' }));
        } else if (stage === 'bud') {
          g.appendChild(svgEl('path', { d: `M${ox},${oy + 1} L${ox},${oy - 12}`, stroke: '#4d8243', 'stroke-width': 2.2 }));
          g.appendChild(svgEl('ellipse', { cx: ox - 3, cy: oy - 5, rx: 3.5, ry: 2, fill: '#79be68' }));
          g.appendChild(svgEl('circle', { cx: ox, cy: oy - 13, r: 3.5, fill: petal, stroke: '#5a4332', 'stroke-width': 1.1 }));
        } else {
          g.appendChild(svgEl('path', { d: `M${ox},${oy + 2} L${ox},${oy - 14}`, stroke: '#487a3f', 'stroke-width': 2.3 }));
          g.appendChild(svgEl('ellipse', { cx: ox - 4, cy: oy - 5, rx: 4, ry: 2.2, fill: '#73b863' }));
          g.appendChild(svgEl('circle', { cx: ox, cy: oy - 15, r: 6.2, fill: petal, stroke: '#5a4332', 'stroke-width': 1.3 }));
          g.appendChild(svgEl('circle', { cx: ox, cy: oy - 15, r: 2.6, fill: center }));
        }
      });
      dyn.appendChild(g);
    });

    // 3) 水塘游动小鱼矢量（优先读取活图鉴自带色，再查内置与哈希柔色）
    const fishes = (cy.pond && Array.isArray(cy.pond.fish)) ? cy.pond.fish : [];
    const fishPalette = {
      koi: ['#f2784b', '#fff8ef'],
      goldfish: ['#ffb545', '#ffe194'],
      crucian: ['#7ba8be', '#d8eaf2'],
      grass_carp: ['#6ca693', '#cde6dc'],
    };
    const pickFishColors = (f) => {
      if (f && Array.isArray(f.color) && f.color.length >= 2) return [f.color[0], f.color[1]];
      if (f && fishPalette[f.fish_id]) return fishPalette[f.fish_id];
      return softFishFallback[hashStr((f && (f.name || f.fish_id)) || '') % softFishFallback.length];
    };
    const pondPt = getAnc('pond');
    const fishOffsets = [[-22, 4], [12, -5], [-4, 9], [26, 5], [-28, -7], [18, 11]];
    fishes.slice(0, 6).forEach((f, idx) => {
      const [ox, oy] = fishOffsets[idx % fishOffsets.length];
      const [bodyCol, finCol] = pickFishColors(f);
      const sc = f.stage === 'grown' ? 1.05 : 0.80;
      const fg = svgEl('g', {
        class: 'pond-fish',
        style: `--swim-dur:${(3.4 + (idx % 3) * 0.8).toFixed(1)}s;--swim-delay:${(-idx * 0.7).toFixed(1)}s;`,
      });
      const inner = svgEl('g', { transform: `translate(${(pondPt.x + ox).toFixed(1)}, ${(pondPt.y + oy).toFixed(1)}) scale(${sc})` });
      inner.appendChild(svgEl('polygon', { points: '-8,0 -13,-4 -13,4', fill: finCol, stroke: '#5a4332', 'stroke-width': 1.1, 'stroke-linejoin': 'round' }));
      inner.appendChild(svgEl('ellipse', { cx: 0, cy: 0, rx: 8.5, ry: 4.2, fill: bodyCol, stroke: '#5a4332', 'stroke-width': 1.2 }));
      inner.appendChild(svgEl('circle', { cx: 4.5, cy: -0.8, r: 1.1, fill: '#3c2f25' }));
      fg.appendChild(inner);
      dyn.appendChild(fg);
    });

    svgRoot.appendChild(dyn);
  }

  function syncCourtyardView() {
    if (activeSceneId) return;
    if (viewRoomId === 'courtyard') {
      renderCourtyardDynamicLayer(roomBaseLayer.querySelector('svg'), null);
    } else if (viewRoomId === 'overview' && overviewLayer) {
      const panoSvgNode = overviewLayer.querySelector('#pano-canvas > svg');
      if (panoSvgNode) renderCourtyardDynamicLayer(panoSvgNode, panoramaMeta && panoramaMeta.anchors);
    }
  }

  function courtyardAnchor(kind, idx, customAnchors) {
    const rm = roomsCatalog.find((r) => r.id === 'courtyard');
    const anc = customAnchors || (rm && rm.anchors) || {};
    if (kind === 'mailbox') return anc.mailbox || { x: 565, y: 264 };
    if (kind === 'pond') return anc.pond || { x: 504, y: 395 };
    if (kind === 'flowerbed') return (anc.flowerbeds || [])[idx] || { x: 520, y: 271 };
    if (kind === 'plot') return (anc.plots || [])[idx] || { x: 333, y: 338 };
    return { x: 400, y: 320 };
  }

  function showMailboxHotspot(x, y) {
    const cy = (worldState && worldState.courtyard) || {};
    const items = Array.isArray(cy.mailbox) ? cy.mailbox : [];
    if (items.length > 0) {
      const lines = items.slice(0, 5).map((it) => {
        const kLabel = it.kind === 'delivery' ? '外卖' : (it.kind === 'gift' ? '礼物' : '快递');
        const ts = String(it.arrived_at || '').slice(5, 16) || '刚刚';
        return `· [${kLabel}] ${it.name || '包裹'}（${ts} 送达）`;
      });
      showHotspot(`庭院小邮箱 · 待取 ${items.length} 件`, lines.join('\n'), x, y);
    } else {
      showHotspot('庭院小邮箱', '邮箱空空的，外卖、快递和你送的礼物都会先送到这里等她来取。', x, y);
    }
  }

  function handleCourtyardTargetClick(e, toStagePt, customAnchors) {
    const cy = (worldState && worldState.courtyard) || {};
    const mapPt = toStagePt || ((p) => p);
    const getAnc = (kind, idx) => courtyardAnchor(kind, idx, customAnchors);
    const mb = e.target.closest('#courtyard-mailbox');
    if (mb) {
      e.stopPropagation();
      const pt = mapPt(getAnc('mailbox'));
      showMailboxHotspot(pt.x, pt.y);
      return true;
    }
    const fb = e.target.closest('[id^="courtyard-flowerbed-"]');
    if (fb) {
      e.stopPropagation();
      const idx = Number(fb.id.replace('courtyard-flowerbed-', '')) || 0;
      const list = Array.isArray(cy.flowerbeds) ? cy.flowerbeds : [];
      const cur = list[idx];
      const pt = mapPt(getAnc('flowerbed', idx));
      const title = idx === 0 ? '进门口 · 左花坛' : '进门口 · 右花坛';
      if (cur && cur.name) {
        const stTxt = cur.stage === 'bloom' ? '盛开中' : (cur.stage === 'bud' ? '含苞待放' : '嫩芽生长中');
        const pct = growthPctText(cur.planted_at, cur.bloomed_at);
        showHotspot(title, `${cur.name}（${stTxt}）${pct}\n种下：${String(cur.planted_at || '今天').slice(5, 16)}\n预计盛开：${String(cur.bloomed_at || '').slice(5, 16) || '稍后'}`, pt.x, pt.y);
      } else {
        showHotspot(title, '松软肥沃的花坛空地，等她挑喜欢的花籽种下去。', pt.x, pt.y);
      }
      return true;
    }
    const pl = e.target.closest('[id^="courtyard-plot-"]');
    if (pl) {
      e.stopPropagation();
      const idx = Number(pl.id.replace('courtyard-plot-', '')) || 0;
      const list = Array.isArray(cy.plots) ? cy.plots : [];
      const cur = list[idx];
      const pt = mapPt(getAnc('plot', idx));
      if (cur && cur.name) {
        const stTxt = cur.stage === 'mature' ? '已成熟待采摘' : (cur.stage === 'growing' ? '茁壮成长中' : '刚发嫩芽');
        const pct = growthPctText(cur.planted_at, cur.mature_at);
        const wat = cur.watered_at ? `\n最近浇水：${String(cur.watered_at).slice(5, 16)}` : '';
        showHotspot(`菜地 #${idx + 1} · ${cur.name}`, `状态：${stTxt}${pct}\n种下：${String(cur.planted_at || '').slice(5, 16) || '今天'}\n预计成熟：${String(cur.mature_at || '').slice(5, 16) || '稍后'}${wat}`, pt.x, pt.y);
      } else {
        showHotspot(`菜地 #${idx + 1}`, '整齐翻好的空菜畦，等她有空种上新鲜蔬菜。', pt.x, pt.y);
      }
      return true;
    }
    const pd = e.target.closest('#courtyard-pond');
    if (pd) {
      e.stopPropagation();
      const pond = cy.pond || {};
      const fishes = Array.isArray(pond.fish) ? pond.fish : [];
      const pt = mapPt(getAnc('pond'));
      if (fishes.length > 0) {
        const lines = fishes.map((f) => {
          const stTxt = f.stage === 'grown' ? '已长大' : '幼鱼';
          const catTxt = f.category === 'edible' ? '食用' : '观赏';
          return `· ${f.name || '小鱼'}（${catTxt}/${stTxt}）${growthPctText(f.added_at, f.grown_at)}`;
        });
        const fed = pond.last_fed_at ? `\n上次喂鱼：${String(pond.last_fed_at).slice(5, 16)}` : '';
        showHotspot(`庭院小水塘 · ${fishes.length} 条鱼`, lines.join('\n') + fed, pt.x, pt.y);
      } else {
        showHotspot('庭院小水塘', '清亮的小水塘飘着荷叶，还没放鱼苗呢，等她挑几尾锦鲤或小鲫鱼养起来。', pt.x, pt.y);
      }
      return true;
    }
    return false;
  }

  roomBaseLayer.addEventListener('click', (e) => {
    if (activeSceneId || viewRoomId !== 'courtyard') return;
    handleCourtyardTargetClick(e, null);
  });

  doorHotspot.addEventListener('click', () => {
    showHotspot('房门 · 外出记录', buildHotspotStory('door', '房门'), 618, 240);
  });
  if (stoveHotspot) {
    stoveHotspot.addEventListener('click', () => {
      showHotspot('厨房灶台 · 茶水角', buildHotspotStory('stove', '灶台'), 452, 232);
    });
  }
  if (vanityHotspot) {
    vanityHotspot.addEventListener('click', () => {
      showHotspot('洗漱台 · 镜柜', buildHotspotStory('vanity', '洗漱台'), 236, 260);
    });
  }
  if (tubHotspot) {
    tubHotspot.addEventListener('click', () => {
      showHotspot('淋浴 · 泡澡浴缸', buildHotspotStory('bathtub', '浴缸'), 468, 240);
    });
  }

  function roomNameById(rid) {
    const r = roomsCatalog.find((x) => x.id === rid);
    if (r && r.name) return r.name;
    const fallback = { bedroom: '卧室', living_room: '客厅', kitchen: '厨房', bathroom: '卫生间', courtyard: '小庭院', outside: '外出' };
    return fallback[rid] || rid;
  }

  function isRoomReady(rid) {
    if (rid === 'overview') return true;
    const r = roomsCatalog.find((x) => x.id === rid);
    return !!(r && r.ready && roomSvgs[rid]);
  }

  function renderRoomPills() {
    if (!roomPillsEl) return;
    roomPillsEl.replaceChildren();
    const herLoc = String(((worldState && worldState.status) || {}).current_location || 'bedroom');
    const mbList = (worldState && worldState.courtyard && worldState.courtyard.mailbox) || [];

    // 首位固定「全景」总览胶囊（5 区同屏实时可见可互动）
    const ovBtn = document.createElement('button');
    const isOv = (!activeSceneId && viewRoomId === 'overview');
    ovBtn.className = 'room-pill' + (isOv ? ' active' : '');
    ovBtn.title = '全景总览：同屏查看全部 5 个区域并直接点击互动，双击房间进入特写';
    const ovTxt = document.createElement('span');
    ovTxt.textContent = '全景';
    ovBtn.appendChild(ovTxt);
    ovBtn.addEventListener('click', () => {
      previewSceneId = '';
      switchViewRoom('overview', true);
    });
    roomPillsEl.appendChild(ovBtn);

    roomsCatalog.forEach((rm) => {
      const btn = document.createElement('button');
      const ready = !!(rm.ready && roomSvgs[rm.id]);
      const isViewing = (!activeSceneId && viewRoomId === rm.id);
      btn.className = 'room-pill' + (isViewing ? ' active' : '');
      btn.disabled = !ready;
      btn.title = ready
        ? `切换到${rm.name}`
        : `${rm.name}（待精绘解锁）`;
      if (herLoc === rm.id) {
        const dot = document.createElement('span');
        dot.className = 'her-dot';
        dot.title = `江风此刻在${rm.name}`;
        btn.appendChild(dot);
      }
      const txt = document.createElement('span');
      txt.textContent = rm.name;
      btn.appendChild(txt);
      if (rm.id === 'courtyard' && mbList.length > 0) {
        const mdot = document.createElement('span');
        mdot.className = 'mail-dot';
        mdot.title = `门口小邮箱有 ${mbList.length} 件待取`;
        btn.appendChild(mdot);
      }
      if (ready) {
        btn.addEventListener('click', () => {
          previewSceneId = '';
          followHer = false;
          updateFollowBtn();
          switchViewRoom(rm.id, true);
        });
      }
      roomPillsEl.appendChild(btn);
    });
  }

  function updateFollowBtn() {
    if (!followBtn) return;
    followBtn.classList.toggle('on', followHer);
    followBtn.textContent = followHer ? '跟随她：开' : '跟随她：关';
  }

  function cancelMoveAnim(clearQueue) {
    if (moveRaf) {
      cancelAnimationFrame(moveRaf);
      moveRaf = null;
    }
    moveLastTs = 0;
    if (clearQueue) panoWalkQueue = [];
  }

  function switchViewRoom(nextRid, softFade) {
    if (!isRoomReady(nextRid)) return false;
    cancelMoveAnim(true);
    const changed = (viewRoomId !== nextRid) || !!activeSceneId;
    viewRoomId = nextRid;
    if (softFade && changed) {
      stage.classList.add('room-fade');
      setTimeout(() => stage.classList.remove('room-fade'), 180);
    }
    hotspotBubble.classList.remove('show');
    if (worldState) syncWorldState(worldState, true);
    else {
      applySceneMode('', '');
      renderFurniture();
      renderRoomPills();
    }
    renderStorageDrawer();
    return true;
  }

  function buildFurnitureNodesForRoom(roomId, toStagePt) {
    const frag = document.createDocumentFragment();
    const byId = Object.fromEntries(catalog.map((c) => [c.id, c]));
    const items = (layout && layout.items)
      ? layout.items.filter((it) => !it.in_storage && (it.room_id || 'bedroom') === roomId)
      : [];
    items.sort((a, b) => (a.z_index || 10) - (b.z_index || 10));

    items.forEach((it) => {
      const svgRaw = furnitureSvgs[it.item_id];
      const node = parseSvgNode(svgRaw);
      if (!node) return;
      const meta = byId[it.item_id] || { name: it.item_id };
      const wrap = document.createElement('div');
      wrap.className = 'furn-node';
      wrap.style.left = it.x + 'px';
      wrap.style.top = it.y + 'px';
      wrap.style.zIndex = String(it.z_index || 20);
      const sc = Number(it.scale || 1);
      const fx = it.flip_x ? -1 : 1;
      // 统一接地锚点 (100, 180) -> translate(-50%, -90%)
      wrap.style.transform = `translate(-50%, -90%) scale(${sc * fx}, ${sc})`;
      wrap.title = `点击查看「${meta.name}」`;
      wrap.appendChild(node);
      wrap.addEventListener('click', (ev) => {
        ev.stopPropagation();
        const pt = toStagePt ? toStagePt({ x: it.x, y: it.y - 36 }) : { x: it.x, y: it.y - 36 };
        showHotspot(meta.name, buildHotspotStory(it.item_id, meta.name), pt.x, pt.y);
      });
      frag.appendChild(wrap);
    });
    return frag;
  }

  function renderFurniture() {
    if (viewRoomId === 'overview') {
      if (!activeSceneId) renderOverview();
      return;
    }
    furnitureLayer.replaceChildren();
    furnitureLayer.appendChild(buildFurnitureNodesForRoom(viewRoomId, null));
  }

  function panoToStage(pt) {
    return {
      x: PANO_OX + pt.x * PANO_SCALE,
      y: PANO_OY + pt.y * PANO_SCALE,
    };
  }

  function resolvePanoNode(state) {
    const st = (state && state.status) || {};
    const loc = String(st.current_location || 'bedroom');
    const objId = String(st.interacting_object_id || '');
    const act = String(st.current_action || '');
    const pose = String(st.pose || '');
    const sleep = String(st.sleep_mode || '');
    const objMap = (panoramaMeta && panoramaMeta.object_node) || {};
    const roomMap = (panoramaMeta && panoramaMeta.room_default_node) || {};
    const wps = (panoramaMeta && panoramaMeta.waypoints) || {};
    if (loc === 'bedroom' && (pose === 'lying' || sleep === 'night' || sleep === 'nap' || /被窝|睡觉|床上|打盹/.test(act)) && wps.br_bed) {
      return 'br_bed';
    }
    if (objId === 'obj_15') {
      const sb = ((layout && layout.items) || []).find((i) => i.item_id === 'storage_box' && !i.in_storage);
      const sbRoom = (sb && sb.room_id) || loc || 'living_room';
      if (roomMap[sbRoom] && wps[roomMap[sbRoom]]) return roomMap[sbRoom];
    }
    if (objId && objMap[objId] && wps[objMap[objId]]) return objMap[objId];
    if (roomMap[loc] && wps[roomMap[loc]]) return roomMap[loc];
    return 'lr_hub';
  }

  function findPanoPath(fromNode, toNode) {
    const wps = (panoramaMeta && panoramaMeta.waypoints) || {};
    const edges = (panoramaMeta && panoramaMeta.edges) || [];
    if (!wps[toNode]) return [];
    if (!fromNode || fromNode === toNode || !wps[fromNode]) {
      return [{ nodeId: toNode, x: wps[toNode].x, y: wps[toNode].y }];
    }
    const adj = {};
    edges.forEach(([a, b]) => {
      if (!adj[a]) adj[a] = [];
      if (!adj[b]) adj[b] = [];
      adj[a].push(b);
      adj[b].push(a);
    });
    const prev = { [fromNode]: null };
    const queue = [fromNode];
    let found = false;
    while (queue.length > 0) {
      const cur = queue.shift();
      if (cur === toNode) { found = true; break; }
      (adj[cur] || []).forEach((nxt) => {
        if (!(nxt in prev)) {
          prev[nxt] = cur;
          queue.push(nxt);
        }
      });
    }
    if (!found) return [{ nodeId: toNode, x: wps[toNode].x, y: wps[toNode].y }];
    const chain = [];
    let p = toNode;
    while (p && p !== fromNode) {
      chain.push({ nodeId: p, x: wps[p].x, y: wps[p].y });
      p = prev[p];
    }
    chain.reverse();
    return chain;
  }

  function renderPanoExtraFurniture(wrapEl) {
    if (!wrapEl) return;
    wrapEl.replaceChildren();
    const slotsByRoom = (panoramaMeta && panoramaMeta.room_slots) || {};
    const byId = Object.fromEntries(catalog.map((c) => [c.id, c]));
    const extraItems = ((layout && layout.items) || []).filter((it) => {
      const meta = byId[it.item_id];
      return !it.in_storage && meta && (!meta.is_builtin || it.item_id === 'storage_box');
    });
    const usedByRoom = {};
    extraItems.forEach((it) => {
      const rid = it.room_id || 'living_room';
      const slots = slotsByRoom[rid] || slotsByRoom.living_room || [];
      if (!slots.length) return;
      const idx = usedByRoom[rid] || 0;
      usedByRoom[rid] = idx + 1;
      const sp = slots[idx % slots.length];
      const svgRaw = furnitureSvgs[it.item_id];
      const node = parseSvgNode(svgRaw);
      if (!node) return;
      const meta = byId[it.item_id] || { name: it.item_id };
      const el = document.createElement('div');
      el.className = 'furn-node';
      el.style.left = sp.x + 'px';
      el.style.top = sp.y + 'px';
      el.style.zIndex = '24';
      const fx = it.flip_x ? -1 : 1;
      el.style.transform = `translate(-50%, -90%) scale(${0.44 * fx}, 0.44)`;
      el.title = `点击查看「${meta.name}」`;
      el.appendChild(node);
      el.addEventListener('click', (ev) => {
        ev.stopPropagation();
        const stPt = panoToStage({ x: sp.x, y: sp.y - 26 });
        showHotspot(meta.name, buildHotspotStory(it.item_id, meta.name), stPt.x, stPt.y);
      });
      wrapEl.appendChild(el);
    });
  }

  function syncOverviewLive() {
    if (!overviewLayer || activeSceneId || viewRoomId !== 'overview') return;
    const panoSvgNode = overviewLayer.querySelector('#pano-canvas > svg');
    if (panoSvgNode) {
      renderCourtyardDynamicLayer(panoSvgNode, panoramaMeta && panoramaMeta.anchors);
    }
    const extraWrap = overviewLayer.querySelector('#pano-extra-furn');
    if (extraWrap) renderPanoExtraFurniture(extraWrap);
  }

  function renderOverview() {
    if (!overviewLayer) return;
    overviewLayer.replaceChildren();
    const canvas = document.createElement('div');
    canvas.id = 'pano-canvas';
    canvas.style.transform = `translate(${PANO_OX.toFixed(1)}px, ${PANO_OY.toFixed(1)}px) scale(${PANO_SCALE.toFixed(6)})`;

    const svgNode = parseSvgNode(panoramaSvg || roomSvgs.courtyard || '');
    if (svgNode) {
      renderCourtyardDynamicLayer(svgNode, panoramaMeta && panoramaMeta.anchors);
      canvas.appendChild(svgNode);
    }

    const extraWrap = document.createElement('div');
    extraWrap.id = 'pano-extra-furn';
    renderPanoExtraFurniture(extraWrap);
    canvas.appendChild(extraWrap);

    // 单击家具 / 庭院 4 大功能区原地弹出真实状态气泡
    canvas.addEventListener('click', (ev) => {
      if (handleCourtyardTargetClick(ev, panoToStage, panoramaMeta && panoramaMeta.anchors)) {
        return;
      }
      const furn = ev.target.closest('.pano-click-item');
      if (furn) {
        ev.stopPropagation();
        const itemId = furn.dataset.item || '';
        const name = furn.dataset.name || itemId;
        const hsMap = (panoramaMeta && panoramaMeta.hotspots) || {};
        const pt = panoToStage(hsMap[itemId] || { x: 600, y: 380 });
        showHotspot(name, buildHotspotStory(itemId, name), pt.x, pt.y);
      }
    });

    // 双击任意连体房间区域切入对应的 2.5D 单间特写视图
    canvas.addEventListener('dblclick', (ev) => {
      const zone = ev.target.closest('.pano-room-zone');
      if (!zone) return;
      const rid = zone.dataset.room || '';
      if (rid && isRoomReady(rid)) {
        ev.stopPropagation();
        previewSceneId = '';
        followHer = false;
        updateFollowBtn();
        switchViewRoom(rid, true);
      }
    });

    overviewLayer.appendChild(canvas);

    const tip = document.createElement('div');
    tip.id = 'pano-tip-pill';
    tip.textContent = '连体全景 · 单击物件互动 · 双击房间进入 2.5D 特写';
    overviewLayer.appendChild(tip);

    syncOverviewLive();
  }

  function resolveSceneIdForPlace(placeName) {
    const p = String(placeName || '').trim();
    if (!p) return '';
    const hit = scenesCatalog.find((s) => s.name === p || (s.name && (p.includes(s.name) || s.name.includes(p))));
    if (hit && hit.id) return hit.id;
    const rules = [
      [/河边|水边|钓鱼|江边|湖边/, 'river_spot'],
      [/商业街|杂货|小卖部/, 'commercial_street'],
      [/咖啡|奶茶|茶馆/, 'coffee_shop'],
      [/公园|散步|草坪/, 'park'],
      [/菜市场|超市|集市/, 'market'],
      [/书店|图书馆/, 'bookstore'],
    ];
    for (const [re, id] of rules) {
      if (re.test(p)) return id;
    }
    return '';
  }

  function resolveOutdoorSpot(sceneId, state) {
    const scMeta = scenesCatalog.find((s) => s.id === sceneId);
    const inters = (scMeta && Array.isArray(scMeta.interactions)) ? scMeta.interactions : [];
    const activeId = String(((state && state.status) || {}).active_outdoor_hotspot_id || '');
    const hit = activeId ? inters.find((it) => it && it.id === activeId) : null;
    if (hit && hit.char_spot && Number.isFinite(Number(hit.char_spot.x)) && Number.isFinite(Number(hit.char_spot.y))) {
      return { x: Number(hit.char_spot.x), y: Number(hit.char_spot.y), z: 34, roomId: 'outside', outside: false };
    }
    return { x: 400, y: 424, z: 34, roomId: 'outside', outside: false };
  }

  function renderOutdoorHotspots(sceneId) {
    if (!outdoorHotspotLayer) return;
    outdoorHotspotLayer.replaceChildren();
    if (!sceneId) {
      outdoorHotspotLayer.classList.remove('show');
      return;
    }
    const scMeta = scenesCatalog.find((s) => s.id === sceneId);
    const inters = (scMeta && Array.isArray(scMeta.interactions)) ? scMeta.interactions : [];
    if (!inters.length) {
      outdoorHotspotLayer.classList.remove('show');
      return;
    }
    const st = (worldState && worldState.status) || {};
    const activeId = String(st.active_outdoor_hotspot_id || '');
    const tl = (worldState && worldState.daily_timeline) || [];
    const ao = (worldState && worldState.active_outing) || {};
    const typeLabelMap = {
      gather_fish: '垂钓采集',
      buy_local: '当地选购',
      rest_soak: '歇息放松',
      explore_view: '观景闲逛',
    };

    inters.forEach((it) => {
      if (!it || !it.name) return;
      const el = document.createElement('div');
      el.className = 'outdoor-hotspot' + (activeId && activeId === it.id ? ' active' : '');
      el.style.left = Number(it.x || 400) + 'px';
      el.style.top = Number(it.y || 340) + 'px';
      el.style.width = Math.max(68, Number(it.w || 110)) + 'px';
      el.style.height = Math.max(52, Number(it.h || 72)) + 'px';
      el.dataset.hotspotId = it.id || '';

      const tag = document.createElement('span');
      tag.className = 'outdoor-hotspot-tag';
      tag.textContent = it.name;
      el.appendChild(tag);

      el.addEventListener('click', (ev) => {
        ev.stopPropagation();
        const tLabel = typeLabelMap[it.action_type] || '户外互动';
        const costTxt = (it.action_type === 'buy_local' && Number(it.cost || 0) > 0)
          ? `（约 ¥${Math.round(Number(it.cost))} · ${it.item_name || '特色小物'}）`
          : (it.item_name ? `（可收获：${it.item_name}）` : '');
        const lines = [`[${tLabel}]${costTxt}`, it.desc || `在${it.name}逛逛。`];
        // 附加她在这里的真实互动记录
        let rec = null;
        for (let i = tl.length - 1; i >= 0; i--) {
          if (String(tl[i].text || '').includes(it.name)) { rec = tl[i]; break; }
        }
        if (rec) {
          lines.push(`最近互动（${rec.ts || '刚刚'}）：${rec.text}`);
        } else if (activeId === it.id && st.current_action) {
          lines.push(`此刻正在：${st.current_action}`);
        } else if (ao && ao.story && scMeta && scMeta.name && ao.place && ao.place.includes(scMeta.name)) {
          lines.push(`外出见闻：${String(ao.story).slice(0, 56)}`);
        }
        showHotspot(it.name, lines.join('\n'), Number(it.x || 400), Number(it.y || 320));
      });
      outdoorHotspotLayer.appendChild(el);
    });
    outdoorHotspotLayer.classList.add('show');
  }

  function applySceneMode(sceneId, labelText) {
    const hasScene = !!(sceneId && sceneSvgs[sceneId]);
    if (hasScene) {
      const key = 'scene:' + sceneId;
      activeSceneId = sceneId;
      if (overviewLayer) overviewLayer.classList.remove('show');
      if (renderedRoomKey !== key) {
        renderedRoomKey = key;
        renderRoomBase(sceneSvgs[sceneId]);
        updateAtmosphere();
      }
      renderOutdoorHotspots(sceneId);
      furnitureLayer.style.display = 'none';
      doorHotspot.style.display = 'none';
      if (stoveHotspot) stoveHotspot.style.display = 'none';
      if (vanityHotspot) vanityHotspot.style.display = 'none';
      if (tubHotspot) tubHotspot.style.display = 'none';
      windowFxLayer.style.display = 'none';
      if (winterSnowSill) winterSnowSill.classList.remove('show');
      nightLampGlow.classList.remove('on');
      if (outdoorBadge) {
        outdoorBadge.textContent = labelText || '外出风景';
        outdoorBadge.classList.add('show');
      }
      return true;
    }
    activeSceneId = '';
    renderOutdoorHotspots('');
    if (viewRoomId === 'overview') {
      if (overviewLayer) overviewLayer.classList.add('show');
      furnitureLayer.style.display = 'none';
      doorHotspot.style.display = 'none';
      if (stoveHotspot) stoveHotspot.style.display = 'none';
      if (vanityHotspot) vanityHotspot.style.display = 'none';
      if (tubHotspot) tubHotspot.style.display = 'none';
      windowFxLayer.style.display = '';
      nightLampGlow.classList.remove('on');
      if (outdoorBadge) outdoorBadge.classList.remove('show');
      if (renderedRoomKey !== 'overview') {
        renderedRoomKey = 'overview';
        renderOverview();
        updateAtmosphere();
      } else {
        syncOverviewLive();
      }
      return false;
    }
    if (overviewLayer) overviewLayer.classList.remove('show');
    const roomSvg = roomSvgs[viewRoomId] || roomBaseSvg;
    const key = 'room:' + viewRoomId;
    if (renderedRoomKey !== key) {
      renderedRoomKey = key;
      renderRoomBase(roomSvg);
      renderFurniture();
      updateAtmosphere();
    }
    furnitureLayer.style.display = '';
    doorHotspot.style.display = (viewRoomId === 'courtyard') ? 'none' : '';
    if (stoveHotspot) stoveHotspot.style.display = (viewRoomId === 'kitchen') ? 'block' : 'none';
    if (vanityHotspot) vanityHotspot.style.display = (viewRoomId === 'bathroom') ? 'block' : 'none';
    if (tubHotspot) tubHotspot.style.display = (viewRoomId === 'bathroom') ? 'block' : 'none';
    windowFxLayer.style.display = roomBaseLayer.querySelector('#window-sky-pane') ? '' : 'none';
    if (outdoorBadge) outdoorBadge.classList.remove('show');
    syncCourtyardView();
    return false;
  }

  /* ---------- 储藏室与已开地图面板（软隐藏 + 翻转 + 手动重绘，绝不删文件） ---------- */
  function renderStorageDrawer() {
    storageList.replaceChildren();
    if (curDrawerTab === 'scenes') {
      if (!scenesCatalog.length) {
        const empty = document.createElement('div');
        empty.style.cssText = 'font-size:11.5px;color:#7a6653;padding:16px 8px;text-align:center;line-height:1.6;';
        empty.textContent = '还没探索过户外地点哦～等江风第一次出门去河边、商业街或公园时，会自动为你开图收藏。';
        storageList.appendChild(empty);
        return;
      }
      scenesCatalog.forEach((sc) => {
        const card = document.createElement('div');
        card.className = 'store-card';
        const thumb = document.createElement('div');
        thumb.className = 'store-thumb';
        const svgNode = parseSvgNode(sceneSvgs[sc.id]);
        if (svgNode) thumb.appendChild(svgNode);

        const info = document.createElement('div');
        info.className = 'store-info';
        const scNameEl = document.createElement('div');
        scNameEl.className = 'store-name';
        scNameEl.textContent = String(sc.name || sc.id || '');
        const scSubEl = document.createElement('div');
        scSubEl.className = 'store-sub';
        scSubEl.textContent = sc.is_fallback ? '兜底占位图（可点重绘）' : '已开图永久缓存';
        info.appendChild(scNameEl);
        info.appendChild(scSubEl);

        const btns = document.createElement('div');
        btns.className = 'store-btns';

        const isPrev = previewSceneId === sc.id;
        const prevBtn = document.createElement('button');
        prevBtn.className = 'sbtn' + (isPrev ? ' primary' : '');
        prevBtn.textContent = isPrev ? '回小屋' : '预览';
        prevBtn.addEventListener('click', () => {
          previewSceneId = isPrev ? '' : sc.id;
          if (worldState) syncWorldState(worldState, true);
          renderStorageDrawer();
        });
        btns.appendChild(prevBtn);

        const regenBtn = document.createElement('button');
        regenBtn.className = 'sbtn';
        regenBtn.textContent = '重绘';
        regenBtn.addEventListener('click', async () => {
          regenBtn.disabled = true;
          regenBtn.textContent = '重绘中…';
          try {
            await api.regenerateAsset({ kind: 'scene', id: sc.id });
          } catch (_e) {
          } finally {
            regenBtn.disabled = false;
            regenBtn.textContent = '重绘';
          }
        });
        btns.appendChild(regenBtn);

        info.appendChild(btns);
        card.appendChild(thumb);
        card.appendChild(info);
        storageList.appendChild(card);
      });
      return;
    }

    const layMap = Object.fromEntries(((layout && layout.items) || []).map((i) => [i.item_id, i]));
    catalog.forEach((entry) => {
      const li = layMap[entry.id];
      const inStorage = li ? !!li.in_storage : true;
      const card = document.createElement('div');
      card.className = 'store-card';

      const thumb = document.createElement('div');
      thumb.className = 'store-thumb';
      const svgNode = parseSvgNode(furnitureSvgs[entry.id]);
      if (svgNode) thumb.appendChild(svgNode);

      const info = document.createElement('div');
      info.className = 'store-info';
      const itemRoomId = (li && li.room_id) || 'bedroom';
      const rLabel = roomNameById(itemRoomId);
      const subTxt = inStorage
        ? `${rLabel} · 储藏室`
        : (entry.is_fallback ? `${rLabel} · 兜底图` : `${rLabel} · 展示中`);
      const nameEl = document.createElement('div');
      nameEl.className = 'store-name';
      nameEl.textContent = String(entry.name || entry.id || '');
      const subEl = document.createElement('div');
      subEl.className = 'store-sub';
      subEl.textContent = subTxt;
      info.appendChild(nameEl);
      info.appendChild(subEl);

      const btns = document.createElement('div');
      btns.className = 'store-btns';

      const toggleBtn = document.createElement('button');
      toggleBtn.className = 'sbtn' + (inStorage ? ' primary' : '');
      toggleBtn.textContent = inStorage ? '摆回房间' : '收起';
      toggleBtn.addEventListener('click', async () => {
        toggleBtn.disabled = true;
        try {
          const res = await api.updateLayout({ item_id: entry.id, in_storage: !inStorage });
          if (res && res.ok && res.layout) {
            layout = res.layout;
            renderFurniture();
            renderStorageDrawer();
          }
        } catch (_e) {
        } finally {
          toggleBtn.disabled = false;
        }
      });
      btns.appendChild(toggleBtn);

      if (li && !inStorage) {
        const flipBtn = document.createElement('button');
        flipBtn.className = 'sbtn';
        flipBtn.textContent = '翻转';
        flipBtn.addEventListener('click', async () => {
          flipBtn.disabled = true;
          try {
            const res = await api.updateLayout({ item_id: entry.id, flip_x: !li.flip_x });
            if (res && res.ok && res.layout) {
              layout = res.layout;
              renderFurniture();
              renderStorageDrawer();
            }
          } catch (_e) {
          } finally {
            flipBtn.disabled = false;
          }
        });
        btns.appendChild(flipBtn);
      }

      // 移到其他已就绪房间按钮
      const readyRooms = roomsCatalog.filter((r) => r.ready && roomSvgs[r.id]);
      if (li && readyRooms.length >= 2) {
        const moveBtn = document.createElement('button');
        moveBtn.className = 'sbtn';
        moveBtn.textContent = '移房';
        moveBtn.title = '移到其他房间';
        moveBtn.addEventListener('click', async () => {
          moveBtn.disabled = true;
          try {
            const curIdx = readyRooms.findIndex((r) => r.id === itemRoomId);
            const nextRm = readyRooms[(curIdx + 1) % readyRooms.length];
            const res = await api.updateLayout({ item_id: entry.id, room_id: nextRm.id });
            if (res && res.ok && res.layout) {
              layout = res.layout;
              renderFurniture();
              renderStorageDrawer();
            }
          } catch (_e) {
          } finally {
            moveBtn.disabled = false;
          }
        });
        btns.appendChild(moveBtn);
      }

      if (!entry.is_builtin || entry.id === 'storage_box') {
        if (li && !inStorage) {
          const slotBtn = document.createElement('button');
          slotBtn.className = 'sbtn';
          slotBtn.textContent = '换位';
          slotBtn.addEventListener('click', async () => {
            slotBtn.disabled = true;
            try {
              const res = await api.updateLayout({ item_id: entry.id, cycle_slot: true });
              if (res && res.ok && res.layout) {
                layout = res.layout;
                renderFurniture();
                renderStorageDrawer();
              }
            } catch (_e) {
            } finally {
              slotBtn.disabled = false;
            }
          });
          btns.appendChild(slotBtn);
        }
      }
      if (!entry.is_builtin) {
        const regenBtn = document.createElement('button');
        regenBtn.className = 'sbtn';
        regenBtn.textContent = '重绘';
        regenBtn.addEventListener('click', async () => {
          regenBtn.disabled = true;
          regenBtn.textContent = '重绘中…';
          try {
            await api.regenerateAsset({ kind: 'furniture', id: entry.id });
          } catch (_e) {
          } finally {
            regenBtn.disabled = false;
            regenBtn.textContent = '重绘';
          }
        });
        btns.appendChild(regenBtn);
      }

      info.appendChild(btns);
      card.appendChild(thumb);
      card.appendChild(info);
      storageList.appendChild(card);
    });
  }

  /* ---------- 小人平滑移动 + 多房「跟随她」与零分身同步 ---------- */
  function resolveTargetSpot(state) {
    const st = (state && state.status) || {};
    const loc = String(st.current_location || 'bedroom');
    const objId = String(st.interacting_object_id || '');
    const items = (layout && layout.items) || [];

    if (loc === 'outside') {
      return { x: 590, y: 318, z: 24, roomId: 'outside', outside: true };
    }
    // 硬装固定功能区站位（厨房灶台/茶水角、卫生间洗漱台与浴缸、小庭院 4 大功能区）
    const BUILTIN_SPOTS = {
      kitchen: { obj_08: { x: 432, y: 316, z: 26 } },
      bathroom: {
        obj_09: { x: 300, y: 368, z: 28 },
        obj_10: { x: 392, y: 334, z: 26 },
      },
      courtyard: {
        obj_11: { x: 430, y: 371, z: 30 },
        obj_12: { x: 474, y: 304, z: 24 },
        obj_13: { x: 467, y: 361, z: 30 },
        obj_14: { x: 534, y: 320, z: 26 },
      },
    };
    if (BUILTIN_SPOTS[loc] && BUILTIN_SPOTS[loc][objId]) {
      const bs = BUILTIN_SPOTS[loc][objId];
      return { x: bs.x, y: bs.y, z: bs.z, roomId: loc, outside: false };
    }
    if (objId === 'obj_15') {
      const sb = items.find((i) => !i.in_storage && i.item_id === 'storage_box');
      if (sb) {
        const spot = sb.char_spot || { x: sb.x, y: sb.y + 8 };
        return { x: spot.x, y: spot.y, z: Math.min(39, (sb.z_index || 30) + 3), roomId: sb.room_id || loc, outside: false };
      }
    }
    const roomItems = items.filter((i) => !i.in_storage && (i.room_id || 'bedroom') === loc);
    const act = String(st.current_action || '');
    const pose = String(st.pose || '');
    const sleep = String(st.sleep_mode || '');
    const onBed = (loc === 'bedroom') && (pose === 'lying' || sleep === 'night' || sleep === 'nap' || /被窝|睡觉|床上|打盹/.test(act));
    let matched = onBed ? roomItems.find((i) => i.item_id === 'bed') : null;
    if (!matched) {
      matched = roomItems.find((i) => Array.isArray(i.object_ids) && i.object_ids.includes(objId));
    }
    if (!matched && roomItems.length) {
      matched = roomItems[0];
    }
    if (!matched) {
      const rmMeta = roomsCatalog.find((r) => r.id === loc);
      const defSpot = (rmMeta && rmMeta.default_spot) || { x: 394, y: 376 };
      return { x: defSpot.x, y: defSpot.y, z: 28, roomId: loc, outside: false };
    }
    const spot = matched.char_spot || { x: matched.x, y: matched.y + 8 };
    const z = matched.item_id === 'sofa' ? 34 : Math.min(39, (matched.z_index || 20) + 3);
    return { x: spot.x, y: spot.y, z, roomId: loc, outside: false };
  }

  function isActuallySleeping(st) {
    const act = String((st && st.current_action) || '');
    const pose = String((st && st.pose) || '');
    const sleep = String((st && st.sleep_mode) || '');
    // 明确醒着刷手机/回消息/用电脑，或坐着/走动/洗漱时，绝不画成抱枕头 Zzz
    if (/手机|消息|网页|电脑|帖子|约稿/.test(act)) return false;
    if (pose === 'sitting' || pose === 'walking' || pose === 'busy_clean') return false;
    return (sleep === 'night' || sleep === 'nap' || pose === 'lying' || /安稳睡觉|安心睡觉|闭眼歇|打盹/.test(act));
  }

  const SOMATIC_BADGES = {
    guarded_ruffled: '💢 微炸毛',
    touch_afterglow: '✨ 被顺毛',
    bath_warm: '♨️ 暖融融',
    warm_cozy: '♨️ 暖洋洋',
    outdoor_chill: '❄️ 有点凉',
    warm_stomach: '🍵 胃里暖',
    cool_refresh: '🧊 凉丝丝',
    mild_fatigue: '💤 有点累',
    just_woke: '☁️ 刚睡醒',
    wash_fresh: '🫧 清爽',
    sun_warm: '☀️ 暖阳',
  };

  function updateStatusMiniBubble(st) {
    const act = String((st && st.current_action) || '');
    let html = '';
    if (isActuallySleeping(st)) {
      html = '<svg width="14" height="14" viewBox="0 0 24 24"><path d="M4 6h8l-8 8h8M14 11h6l-6 6h6" fill="none" stroke="#5a7da0" stroke-width="2.4" stroke-linecap="round" stroke-linejoin="round"/></svg> Zzz';
    } else if (/茶|喝|吃|点心|大福|牛肉汤|外卖/.test(act)) {
      html = '<svg width="14" height="14" viewBox="0 0 24 24"><path d="M5 10h10v6a4 4 0 0 1-4 4H9a4 4 0 0 1-4-4v-6zm10 2h2a2 2 0 0 1 0 4h-2" fill="none" stroke="#7ea888" stroke-width="2.2" stroke-linecap="round"/></svg> 吃喝中';
    } else if (/手机|网页|电脑|帖子|约稿/.test(act)) {
      html = '<svg width="14" height="14" viewBox="0 0 24 24"><rect x="7" y="3" width="10" height="18" rx="2" fill="none" stroke="#5e93b8" stroke-width="2.2"/></svg> 刷屏中';
    } else if (/游戏|掌机/.test(act)) {
      html = '🎮 玩游戏中';
    } else if (/洗澡|泡澡|洗头/.test(act)) {
      html = '🫧 泡澡中';
    } else if (/洗漱|刷牙|洗脸/.test(act)) {
      html = '✨ 洗漱中';
    } else if (/收拾|整理/.test(act)) {
      html = '✨ 收拾中';
    } else if (Array.isArray(activeSomatics) && activeSomatics.length > 0) {
      const top = activeSomatics[activeSomatics.length - 1];
      const badge = SOMATIC_BADGES[top && top.type] || '';
      if (badge) html = badge;
    }
    if (html) {
      miniBubble.innerHTML = html;
      miniBubble.classList.add('show');
    } else {
      miniBubble.classList.remove('show');
    }
  }

  function applyChibiTransform() {
    if (!activeSceneId && viewRoomId === 'overview') {
      const pt = panoToStage(charPos);
      chibiActor.style.left = pt.x.toFixed(1) + 'px';
      chibiActor.style.top = pt.y.toFixed(1) + 'px';
      chibiActor.style.transform = 'translate(-50%, -90%) scale(0.48)';
      chibiActor.style.zIndex = '46';
      return;
    }
    chibiActor.style.left = charPos.x.toFixed(1) + 'px';
    chibiActor.style.top = charPos.y.toFixed(1) + 'px';
    chibiActor.style.transform = 'translate(-50%, -90%)';
    chibiActor.style.zIndex = String(charZ || 34);
  }

  function stepMoveLoop(nowTs) {
    if (!moveLastTs) moveLastTs = nowTs;
    const dt = Math.min(0.05, Math.max(0.001, (nowTs - moveLastTs) / 1000));
    moveLastTs = nowTs;

    const dx = charTarget.x - charPos.x;
    const dy = charTarget.y - charPos.y;
    const dist = Math.hypot(dx, dy);
    if (dist < 2.0) {
      charPos.x = charTarget.x;
      charPos.y = charTarget.y;
      if (panoWalkQueue.length > 0 && !activeSceneId && viewRoomId === 'overview') {
        const nxt = panoWalkQueue.shift();
        charPanoNode = nxt.nodeId || charPanoNode;
        charTarget.x = nxt.x;
        charTarget.y = nxt.y;
        const ndx = nxt.x - charPos.x;
        if (Math.abs(ndx) > 3) {
          charFacing = ndx >= 0 ? 1 : -1;
          postChibiPose({ walking: true, sleeping: false, facing: charFacing, emotion: curEmotion, hop: true });
        }
        applyChibiTransform();
        moveRaf = requestAnimationFrame(stepMoveLoop);
        return;
      }
      charWalking = false;
      chibiInner.classList.remove('walking');
      applyChibiTransform();
      postChibiPose({ walking: false, sleeping: charSleeping, facing: charFacing, emotion: curEmotion });
      moveRaf = null;
      moveLastTs = 0;
      return;
    }
    const speedPx = (!activeSceneId && viewRoomId === 'overview') ? 98 : 62;
    const step = Math.min(dist, speedPx * dt);
    charPos.x += (dx / dist) * step;
    charPos.y += (dy / dist) * step;
    applyChibiTransform();
    moveRaf = requestAnimationFrame(stepMoveLoop);
  }

  function syncWorldState(state, immediate) {
    if (!state || !state.status) return;
    worldState = state;
    const st = state.status;
    actionPill.textContent = st.current_action || '在屋里待着';
    syncCourtyardView();
    document.getElementById('vEnergy').textContent = Math.round(Number(st.energy || 0));
    document.getElementById('vHunger').textContent = Math.round(Number(st.hunger || 0));
    document.getElementById('vClean').textContent = Math.round(Number(st.cleanliness || 0));
    document.getElementById('vWallet').textContent = '¥' + Math.round(Number(st.wallet_balance || 0));

    let tgt = resolveTargetSpot(state);
    charSleeping = isActuallySleeping(st);
    const herLoc = tgt.roomId || 'bedroom';
    const prevCharRoom = charRoomId;
    let roomChangedAuto = false;

    // 开启「跟随她」且非地图预览、非全景总览时：自动切换到她所在的已就绪室内房间
    if (followHer && !previewSceneId && viewRoomId !== 'overview'
        && !tgt.outside && isRoomReady(herLoc) && viewRoomId !== herLoc) {
      viewRoomId = herLoc;
      roomChangedAuto = true;
      stage.classList.add('room-fade');
      setTimeout(() => stage.classList.remove('room-fade'), 180);
    }

    let showChar = true;
    if (roomStatusHint) roomStatusHint.classList.remove('show');

    if (previewSceneId && sceneSvgs[previewSceneId]) {
      const scMeta = scenesCatalog.find((s) => s.id === previewSceneId);
      applySceneMode(previewSceneId, `地图预览 · ${(scMeta && scMeta.name) || previewSceneId}`);
      outingSign.classList.remove('show');
      tgt = resolveOutdoorSpot(previewSceneId, state);
    } else if (tgt.outside) {
      const ao = state.active_outing || {};
      const outPlace = ao.place || '外面';
      const sid = resolveSceneIdForPlace(outPlace);
      if (followHer && sid && applySceneMode(sid, `外出中 · ${outPlace}`)) {
        outingSign.classList.remove('show');
        tgt = resolveOutdoorSpot(sid, state);
      } else {
        applySceneMode('', '');
        showChar = false;
        outingSign.textContent = sid
          ? `她此刻出门去了「${outPlace}」~`
          : `出门去了「${outPlace}」，正在绘制新风景…`;
        outingSign.classList.add('show');
      }
    } else {
      applySceneMode('', '');
      outingSign.classList.remove('show');
      if (viewRoomId === 'overview') {
        showChar = true;
      } else if (herLoc !== viewRoomId) {
        showChar = false;
        if (roomStatusHint) {
          const rName = roomNameById(herLoc);
          roomStatusHint.textContent = isRoomReady(herLoc)
            ? `江风此刻在「${rName}」`
            : `江风此刻在「${rName}」（该房间待精绘）`;
          roomStatusHint.classList.add('show');
        }
      }
    }

    chibiActor.classList.toggle('hidden-out', !showChar);
    renderRoomPills();

    charRoomId = tgt.roomId || herLoc;
    charZ = tgt.z || 34;
    updateStatusMiniBubble(st);

    // 连体全景模式：严格沿门洞路径点（BFS 最短路）分步穿房走动，绝不穿墙瞬移！
    if (!activeSceneId && viewRoomId === 'overview') {
      const targetNode = resolvePanoNode(state);
      const wps = (panoramaMeta && panoramaMeta.waypoints) || {};
      const destPt = wps[targetNode] || { x: 520, y: 430 };
      if (immediate || !showChar || !wps[charPanoNode]) {
        cancelMoveAnim(true);
        charPanoNode = targetNode;
        charPos.x = destPt.x;
        charPos.y = destPt.y;
        charTarget.x = destPt.x;
        charTarget.y = destPt.y;
        charWalking = false;
        chibiInner.classList.remove('walking');
        applyChibiTransform();
        postChibiPose({ walking: false, sleeping: charSleeping, facing: charFacing, emotion: curEmotion });
      } else {
        const path = findPanoPath(charPanoNode, targetNode);
        if (path.length > 0) {
          const first = path.shift();
          panoWalkQueue = path;
          charPanoNode = first.nodeId || targetNode;
          const dx = first.x - charPos.x;
          if (Math.abs(dx) > 3) charFacing = dx >= 0 ? 1 : -1;
          charTarget.x = first.x;
          charTarget.y = first.y;
          const dist = Math.hypot(first.x - charPos.x, first.y - charPos.y);
          if (dist >= 3 || panoWalkQueue.length > 0) {
            charWalking = true;
            chibiInner.classList.add('walking');
            postChibiPose({ walking: true, sleeping: false, facing: charFacing, emotion: curEmotion, hop: true });
            if (!moveRaf) {
              moveLastTs = 0;
              moveRaf = requestAnimationFrame(stepMoveLoop);
            }
          } else {
            applyChibiTransform();
            postChibiPose({ walking: false, sleeping: charSleeping, facing: charFacing, emotion: curEmotion });
          }
        }
      }
      syncOverviewLive();
      return;
    }

    // 单间 2.5D 模式
    panoWalkQueue = [];
    if (immediate || roomChangedAuto || !showChar || (prevCharRoom !== charRoomId)) {
      cancelMoveAnim(true);
      charPos.x = tgt.x;
      charPos.y = tgt.y;
      charTarget.x = tgt.x;
      charTarget.y = tgt.y;
      charWalking = false;
      chibiInner.classList.remove('walking');
      applyChibiTransform();
      postChibiPose({ walking: false, sleeping: charSleeping, facing: charFacing, emotion: curEmotion });
    } else {
      const dx = tgt.x - charPos.x;
      if (Math.abs(dx) > 4) charFacing = dx >= 0 ? 1 : -1;
      charTarget.x = tgt.x;
      charTarget.y = tgt.y;
      const dist = Math.hypot(tgt.x - charPos.x, tgt.y - charPos.y);
      if (dist >= 3) {
        charWalking = true;
        chibiInner.classList.add('walking');
        postChibiPose({ walking: true, sleeping: false, facing: charFacing, emotion: curEmotion, hop: true });
        if (!moveRaf) {
          moveLastTs = 0;
          moveRaf = requestAnimationFrame(stepMoveLoop);
        }
      } else {
        applyChibiTransform();
        postChibiPose({ walking: false, sleeping: charSleeping, facing: charFacing, emotion: curEmotion });
      }
    }
  }

  /* ---------- 按钮与 SSE 实时同步 ---------- */
  document.getElementById('minBtn').addEventListener('click', () => api.minimize());
  document.getElementById('closeBtn').addEventListener('click', () => api.close());
  document.getElementById('storageBtn').addEventListener('click', () => {
    storageDrawer.classList.toggle('open');
    document.getElementById('storageBtn').classList.toggle('on', storageDrawer.classList.contains('open'));
  });
  document.getElementById('closeDrawerBtn').addEventListener('click', () => {
    storageDrawer.classList.remove('open');
    document.getElementById('storageBtn').classList.remove('on');
  });
  if (tabFurniture) {
    tabFurniture.addEventListener('click', () => {
      curDrawerTab = 'furniture';
      tabFurniture.classList.add('on');
      if (tabScenes) tabScenes.classList.remove('on');
      renderStorageDrawer();
    });
  }
  if (tabScenes) {
    tabScenes.addEventListener('click', () => {
      curDrawerTab = 'scenes';
      tabScenes.classList.add('on');
      if (tabFurniture) tabFurniture.classList.remove('on');
      renderStorageDrawer();
    });
  }
  if (followBtn) {
    followBtn.addEventListener('click', () => {
      followHer = !followHer;
      previewSceneId = '';
      updateFollowBtn();
      if (followHer && worldState) syncWorldState(worldState, true);
    });
  }
  const stepBtn = document.getElementById('stepBtn');
  if (stepBtn) {
    stepBtn.addEventListener('click', async () => {
      stepBtn.disabled = true;
      try {
        await api.stepSpaceNow();
      } catch (_e) {
      } finally {
        stepBtn.disabled = false;
      }
    });
  }

  if (chibiActor) {
    chibiActor.addEventListener('click', async (e) => {
      e.stopPropagation();
      let bx = charPos.x;
      let by = charPos.y - 60;
      if (!activeSceneId && viewRoomId === 'overview') {
        const pt = panoToStage(charPos);
        bx = pt.x;
        by = pt.y - 45;
      }
      if (e.target.closest('#status-mini-bubble') && api.getSomatic) {
        try {
          const snap = await api.getSomatic();
          const body = (snap && snap.summary) || somaticSummary || (worldState && worldState.status && worldState.status.current_action) || '此刻觉得还挺自在的';
          showHotspot('江风 · 此刻体感', body, bx, by);
          return;
        } catch (_err) {}
      }
      if (api.touchSpace) {
        try {
          const res = await api.touchSpace('pat');
          if (res && Array.isArray(res.active_somatics)) activeSomatics = res.active_somatics;
          if (res && typeof res.somatic_summary === 'string') somaticSummary = res.somatic_summary;
          if (worldState && worldState.status) updateStatusMiniBubble(worldState.status);
          const emo = (res && res.flipped_to_ruffled) ? 'angry' : (charSleeping ? curEmotion : 'shy');
          postChibiPose({ walking: charWalking, sleeping: charSleeping, facing: charFacing, emotion: emo, hop: true });
          if (touchPoseTimer) clearTimeout(touchPoseTimer);
          touchPoseTimer = setTimeout(() => {
            postChibiPose({ walking: charWalking, sleeping: charSleeping, facing: charFacing, emotion: curEmotion });
          }, 2200);
          const msg = (res && (res.somatic_summary || res.label)) || '轻轻被揉了下脑袋';
          showHotspot(res && res.flipped_to_ruffled ? '江风 · 有点防备' : '江风 · 此刻体感', msg, bx, by);
        } catch (_err) {}
      }
    });
  }

  window.addEventListener('dragover', (e) => e.preventDefault());
  window.addEventListener('drop', (e) => e.preventDefault());

  chibiFrame.addEventListener('load', () => {
    postChibiPose({ walking: charWalking, sleeping: charSleeping, facing: charFacing, emotion: curEmotion });
  });

  let cachedAssetHashes = null;

  async function reloadAssetsBundle(immediateMove) {
    const bundle = await api.getAssets(cachedAssetHashes);
    if (!bundle || !bundle.ok) return;
    if (bundle.room_svg !== null && bundle.room_svg !== undefined) {
      roomBaseSvg = bundle.room_svg || '';
    }
    roomsCatalog = bundle.rooms_catalog || [];
    if (bundle.incremental && bundle.room_svgs) {
      roomSvgs = Object.assign({}, roomSvgs, bundle.room_svgs);
    } else if (bundle.room_svgs) {
      roomSvgs = bundle.room_svgs;
    }
    if (bundle.panorama_svg !== null && bundle.panorama_svg !== undefined) {
      panoramaSvg = bundle.panorama_svg || '';
    }
    panoramaMeta = bundle.panorama_meta || {};
    catalog = bundle.catalog || [];
    layout = bundle.layout || { items: [] };
    if (bundle.incremental && bundle.furniture_svgs) {
      furnitureSvgs = Object.assign({}, furnitureSvgs, bundle.furniture_svgs);
    } else if (bundle.furniture_svgs) {
      furnitureSvgs = bundle.furniture_svgs;
    }
    scenesCatalog = bundle.scenes_catalog || [];
    if (bundle.incremental && bundle.scene_svgs) {
      sceneSvgs = Object.assign({}, sceneSvgs, bundle.scene_svgs);
    } else if (bundle.scene_svgs) {
      sceneSvgs = bundle.scene_svgs;
    }
    if (bundle.asset_hashes) {
      cachedAssetHashes = bundle.asset_hashes;
    }
    weatherSnap = bundle.weather || weatherSnap;
    if (Array.isArray(bundle.active_somatics)) activeSomatics = bundle.active_somatics;
    if (typeof bundle.somatic_summary === 'string') somaticSummary = bundle.somatic_summary;
    if (bundle.emotion) curEmotion = bundle.emotion;
    if (window.KawakazeStore) {
      window.KawakazeStore.patch({
        worldState: bundle.state || worldState,
        activeSomatics,
        somaticSummary,
        liveWeather: weatherSnap,
        emotion: curEmotion,
        layout: layout,
      });
    }
    if (!isRoomReady(viewRoomId)) {
      const firstReady = roomsCatalog.find((r) => r.ready && roomSvgs[r.id]);
      if (firstReady) viewRoomId = firstReady.id;
    }
    renderedRoomKey = '';
    updateFollowBtn();
    if (bundle.state) {
      syncWorldState(bundle.state, !!immediateMove);
    } else {
      applySceneMode('', '');
      renderFurniture();
      renderRoomPills();
    }
    renderStorageDrawer();
    updateAtmosphere();
  }

  api.onEvent((ev) => {
    if (!ev) return;
    if (window.KawakazeStore) window.KawakazeStore.applyDaemonEvent(ev);
    if (ev.type === 'space_state' && ev.data && ev.data.state) {
      if (Array.isArray(ev.data.active_somatics)) activeSomatics = ev.data.active_somatics;
      if (typeof ev.data.somatic_summary === 'string') somaticSummary = ev.data.somatic_summary;
      syncWorldState(ev.data.state, false);
    } else if (ev.type === 'world_layout' && ev.data && ev.data.layout) {
      layout = ev.data.layout;
      renderFurniture();
      renderStorageDrawer();
      if (worldState) syncWorldState(worldState, false);
    } else if (ev.type === 'world_assets_updated') {
      reloadAssetsBundle(false);
    } else if (ev.type === 'weather' && ev.data) {
      weatherSnap = ev.data;
      updateAtmosphere();
    } else if (ev.type === 'pet_state' && ev.data && ev.data.live2d_emotion) {
      curEmotion = ev.data.live2d_emotion;
      postChibiPose({ walking: charWalking, sleeping: charSleeping, facing: charFacing, emotion: curEmotion });
    }
  });

  async function init() {
    await reloadAssetsBundle(true);
    setInterval(updateAtmosphere, 60000);
  }
  init();
})();
