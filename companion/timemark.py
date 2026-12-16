"""相对时间标注：把绝对时间戳翻译成"今天/昨天/x 天前"式的口语标签。

背景（2026-11-02 用户反馈）：她分不清一件事发生了多久——聊天/主动
搭话里会把上周的事说成"昨天说的"，或者把很久以前的事当新鲜事提。
根源是上下文里只给绝对日期（2026-10-28），模型自己算日期减法不可靠。
正解：程序预计算相对时间，模型照着标注说话即可，零算术误差。
"""
from datetime import datetime

_TS_FMT = '%Y-%m-%d %H:%M:%S'


def _to_local_naive(dt):
    if dt is None:
        return None
    if dt.tzinfo is not None:
        return dt.astimezone().replace(tzinfo=None)
    return dt


def parse_ts(ts):
    """解析时间戳（支持 ISO-8601 带时区偏移/Z/毫秒/T 分隔及分钟级 16 字符），统一转为本地 naive datetime。"""
    if not ts:
        return None
    if isinstance(ts, datetime):
        return _to_local_naive(ts)
    raw = str(ts).strip()
    if not raw:
        return None
    # 优先用 fromisoformat 规范处理带时区偏移（+08:00 / Z 等），避免粗暴截断丢时区
    iso_cand = raw[:-1] + '+00:00' if raw.endswith(('Z', 'z')) else raw
    try:
        dt = datetime.fromisoformat(iso_cand)
        return _to_local_naive(dt)
    except ValueError:
        pass
    s = raw[:19].replace('T', ' ')
    try:
        return datetime.strptime(s, _TS_FMT)
    except ValueError:
        pass
    try:
        return datetime.strptime(s[:16], '%Y-%m-%d %H:%M')
    except ValueError:
        return None


def relative_tag(ts, now=None):
    """返回口语相对时间标签；解析失败/未来时间返回 ''（不标注）。

    严格区分日历日差（跨午夜 今天/昨天/前天/x 天前）与时间顺序（delta < 0 视未来不标）。"""
    t = parse_ts(ts)
    if t is None:
        return ''
    now = _to_local_naive(now) if now is not None else datetime.now()
    delta = now - t
    if delta.total_seconds() < 0:
        return ''                      # 未来时间戳（数据异常）：不标注
    day_gap = (now.date() - t.date()).days
    if day_gap == 0:
        return '今天'
    if day_gap == 1:
        return '昨天'
    if day_gap == 2:
        return '前天'
    if day_gap < 7:
        return '%d 天前' % day_gap
    days = max(day_gap, delta.days)
    if days < 30:
        return '%d 周前' % max(1, days // 7)
    if days < 365:
        return '%d 个月前' % max(1, days // 30)
    return '一年多前' if days < 730 else '%d 年前' % (days // 365)


def marked_line(ts, text):
    """带相对时间标注的一行：'2026-10-28（5 天前）：xxx'。
    标签解析失败时退化为纯日期（与旧行为一致）。"""
    tag = relative_tag(ts)
    head = str(ts)[:10]
    if tag:
        return '%s（%s）：' % (head, tag) + (text or '')
    return '%s：' % head + (text or '')
