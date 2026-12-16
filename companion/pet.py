"""B1 立绘状态机（2026-11-11 定案，锚点「B 线重启定案」）。

纯逻辑无 tkinter：状态 + 表情标签 + 表现层节奏窗（TeleAgent 桌宠
R1~R7 规则的浓缩版，B2 桌宠壳复用同一台 FSM）。

- 状态真值即时更新；切换后最少展示 min_display_ms，窗口内的后续状态
  只合并进 pending（只留最新），窗口满由 tick() 原子提交——防相邻
  状态高频抖动（"闪脸"）。
- 例外：urgent（GREET 她主动来找你 / OFFLINE 断线）立即切入
  （R5 紧急直通同款）。
- 表情标签来自情绪层 state_short.json 的 emotion 字段（判定心声为主
  正文为辅，嘴硬心软直接长在脸上）；只管脸不管状态，互不覆盖。
- 素材 data\\pet\\<state>.png 存在则用图；缺图由 UI 层画色块兜底，
  永不空白（find_portrait 只管路径，加载归 UI）。
"""
import os
import time
from datetime import datetime

STATES = ('IDLE', 'THINKING', 'TALKING', 'GREET', 'OBSERVE', 'SLEEP',
          'OFFLINE')
URGENT = ('GREET', 'OFFLINE')
DEFAULT_MIN_DISPLAY = 2.0        # 秒（TeleAgent 技术设计 v2 §5 同款默认）


class PetFSM:
    """立绘状态机：set_state/tick/set_emotion，全部主线程调用。"""

    def __init__(self, conf=None):
        p = (conf or {}).get('pet', {}) or {}
        self.on = p.get('on', True)
        try:
            self.min_display = max(
                0.0, float(p.get('min_display_ms', 2000))) / 1000.0
        except (TypeError, ValueError):
            self.min_display = DEFAULT_MIN_DISPLAY
        self.state = 'IDLE'
        self.emotion = '平静'
        self._displayed_at = None    # 单调时钟窗口锚点（防系统时间回拨冻结状态机）
        self._pending = None         # 窗口内排队的状态（只留最新）
        self._dirty = True           # 有未消费的变化（初始要渲染一次）

    @property
    def current(self):
        return self.state, self.emotion

    def set_state(self, name, urgent=False, now=None):
        """请求切换状态。窗口内非紧急切换进 pending，到点 tick 提交。"""
        if not self.on or name not in STATES:
            return
        now = time.monotonic() if now is None else now
        if urgent or name in URGENT:
            self._apply(name, now)
            return
        if name == self.state:
            self._pending = None     # 同态重入清除旧待切状态
            return
        if self._displayed_at is None or (now - self._displayed_at) >= self.min_display:
            self._apply(name, now)
        else:
            self._pending = name     # R2：状态任一变化就进窗口

    def tick(self, now=None):
        """推进节奏窗：窗口已满且有 pending → 原子提交。
        返回自上次取走以来是否有变化（UI 据此重绘）。"""
        if self._pending is not None:
            now = time.monotonic() if now is None else now
            if self._displayed_at is None or (now - self._displayed_at) >= self.min_display:
                name = self._pending
                self._pending = None
                self._apply(name, now)
        if self._dirty:
            self._dirty = False
            return True
        return False

    def consume(self):
        """不推进窗口、只取变化标记（紧急切换后想立刻重绘时用）。"""
        if self._dirty:
            self._dirty = False
            return True
        return False

    def set_emotion(self, tag):
        """表情标签（脸）与状态（姿势）正交；变化即标脏。"""
        if tag and tag != self.emotion:
            self.emotion = tag
            self._dirty = True

    def _apply(self, name, now):
        if name == self.state:
            self._pending = None
            return                  # 同态重申清除 pending 且不重锚窗口
        self.state = name
        self._displayed_at = now
        self._pending = None
        self._dirty = True


def find_portrait(state, data_dir):
    """data\\pet\\<state>.png 存在则返回路径（仅允许白名单 STATES，防路径穿越），否则 None。"""
    if not data_dir or not state:
        return None
    norm_state = str(state).strip().upper()
    if norm_state not in STATES:
        return None
    p = os.path.join(str(data_dir), 'pet', '%s.png' % norm_state.lower())
    return p if os.path.isfile(p) else None


def _parse_hm(s):
    s = str(s).strip()
    if ':' in s:
        h, m = s.split(':', 1)
        return int(h), int(m)
    return int(s), 0


def in_quiet(pconf, now=None):
    """quiet_hours '1:00-8:00'（可跨天）判定；未配置/格式不对返回 False。
    只管立绘的睡眠态展示，不参与主动搭话的免打扰逻辑。"""
    spec = str((pconf or {}).get('quiet_hours', '') or '').strip()
    if not spec or '-' not in spec:
        return False
    try:
        a, b = spec.split('-', 1)
        ah, am = _parse_hm(a)
        bh, bm = _parse_hm(b)
    except (TypeError, ValueError):
        return False
    now = now or datetime.now()
    cur = now.hour * 60 + now.minute
    start, end = ah * 60 + am, bh * 60 + bm
    if start == end:
        return False
    if start < end:
        return start <= cur < end
    return cur >= start or cur < end     # 跨天（如 1:00-8:00）
