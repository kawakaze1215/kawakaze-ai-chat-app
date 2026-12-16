# -*- coding: utf-8 -*-
"""小约定跨周回响（2026-11-28 #5）：把随口提起的未来日程/约定记在心里，临近时自然问一句。

设计原则：
- 零额外 LLM 成本：由 distill.py 蒸馏时顺手抽取可选 upcoming 字段；
- 日期由程序按参考时间精确换算并校验，拒绝过去日期与 >180 天幻觉日期；
- 仅在今明两天（0~1 天内）自然回响，提醒一次即置 reminded=1，绝不做成冰冷催命闹钟；
- 过期 2 天自动归档清理；任何异常静默降级绝不阻塞主流程。
"""
import json
import os
import re
from datetime import date, datetime, timedelta

from . import db

_VALID_KINDS = frozenset({'deadline', 'event', 'promise'})
_SPACE_ACTION_RE = re.compile(
    r'邮箱|取件|取快递|花坛|翻花坛|菜地|水塘|鱼塘|喂鱼|养鱼|小冰箱|收纳箱|'
    r'种花|种菜|浇水|花籽|花苗|菜种|鱼苗|去水边|水边钓鱼|'
    r'送她|送给江风|送给助手|买给她|买给江风|给她买|给她送'
)
_PLANT_CONTEXT_RE = re.compile(
    r'种|栽|浇|采|收|摘|送|买|喂|养|放|翻|修剪|开花|发芽|苗|籽'
)
_BUILTIN_SPACE_PLANTS = (
    '番茄', '小青菜', '草莓', '土豆', '青椒',
    '向日葵', '绣球', '雏菊', '月季', '薰衣草', '栀子花', '茉莉', '郁金香', '桂花',
    '锦鲤', '金鱼', '小鲫鱼', '草鱼',
)
_WD_MAP = {
    '一': 0, '二': 1, '三': 2, '四': 3, '五': 4, '六': 5, '日': 6, '天': 6,
}
_ISO_RE = re.compile(r'(\d{4})[-/.](\d{1,2})[-/.](\d{1,2})')
_MD_RE = re.compile(r'(?:^|[^\d])(\d{1,2})[-/.月](\d{1,2})日?(?:$|[^\d])')
_REL_WD_RE = re.compile(r'(下下周|下周|下星期|本周|这周|这星期|周|星期)([一二三四五六日天])')


def is_enabled(conf):
    return bool(((conf or {}).get('upcoming') or {}).get('on', True))


def _in_range(target, ref_day):
    delta = (target - ref_day).days
    return 0 <= delta <= 180


def parse_target_date(raw_date, ref_now=None):
    """解析目标日期为 YYYY-MM-DD；过去或超 180 天或非法返回 ''。"""
    s = str(raw_date or '').strip()
    if not s:
        return ''
    ref_day = (ref_now or datetime.now()).date()

    # 1) 明确 YYYY-MM-DD / YYYY/MM/DD
    m = _ISO_RE.search(s)
    if m:
        try:
            d = date(int(m.group(1)), int(m.group(2)), int(m.group(3)))
            return d.strftime('%Y-%m-%d') if _in_range(d, ref_day) else ''
        except ValueError:
            return ''

    # 2) 中文相对天
    for kw, offset in (('大后天', 3), ('后天', 2), ('明天', 1), ('明早', 1),
                       ('明晚', 1), ('今天', 0), ('今晚', 0)):
        if kw in s:
            d = ref_day + timedelta(days=offset)
            return d.strftime('%Y-%m-%d')

    # 3) 周几 / 下周几
    mw = _REL_WD_RE.search(s)
    if mw:
        prefix, wd_ch = mw.group(1), mw.group(2)
        target_wd = _WD_MAP[wd_ch]
        cur_wd = ref_day.weekday()
        if prefix in ('下周', '下星期'):
            # 下一自然周的星期 X
            days_to_next_mon = 7 - cur_wd
            d = ref_day + timedelta(days=days_to_next_mon + target_wd)
        elif prefix == '下下周':
            days_to_next_mon = 14 - cur_wd
            d = ref_day + timedelta(days=days_to_next_mon + target_wd)
        elif prefix in ('本周', '这周', '这星期'):
            diff = target_wd - cur_wd
            if diff < 0:
                return ''
            d = ref_day + timedelta(days=diff)
        else:
            # 裸“周X / 星期X”：取今天起最近的一个该星期（当天则算今天）
            diff = (target_wd - cur_wd) % 7
            d = ref_day + timedelta(days=diff)
        return d.strftime('%Y-%m-%d') if _in_range(d, ref_day) else ''

    # 4) MM-DD / M月D日（#94：安全处理 2 月 29 日，并限制跨年翻滚窗口 <= 90 天防旧日期误翻明年）
    m2 = _MD_RE.search(s)
    if m2:
        try:
            mo, dy = int(m2.group(1)), int(m2.group(2))
        except ValueError:
            return ''
        if not (1 <= mo <= 12 and 1 <= dy <= 31):
            return ''
        d = None
        try:
            d = date(ref_day.year, mo, dy)
        except ValueError:
            d = None
        if d is not None and d >= ref_day:
            return d.strftime('%Y-%m-%d') if _in_range(d, ref_day) else ''
        # 当年日期已过，或当年非闰年无 2 月 29 日：仅当明年对应日期在未来 90 天内才翻到明年
        try:
            d_next = date(ref_day.year + 1, mo, dy)
        except ValueError:
            return ''
        if 0 <= (d_next - ref_day).days <= 90 and _in_range(d_next, ref_day):
            return d_next.strftime('%Y-%m-%d')
        return ''

    return ''


def _collect_space_plant_names(data_dir=None):
    """汇总虚拟庭院内置 + world_state.json 动态花名/菜名/鱼名（纯只读，零异常）。"""
    names = set(_BUILTIN_SPACE_PLANTS)
    if data_dir:
        ws_path = os.path.join(os.fspath(data_dir), 'world_state.json')
        if os.path.isfile(ws_path):
            try:
                with open(ws_path, 'r', encoding='utf-8') as f:
                    ws = json.load(f)
                if isinstance(ws, dict):
                    cc = ws.get('custom_catalogs') or {}
                    if isinstance(cc, dict):
                        for cat_list in cc.values():
                            if isinstance(cat_list, list):
                                for entry in cat_list:
                                    nm = str((entry or {}).get('name') or '').strip() if isinstance(entry, dict) else ''
                                    if len(nm) >= 2:
                                        names.add(nm)
                    cy = ws.get('courtyard') or {}
                    if isinstance(cy, dict):
                        for slot_key in ('flowerbeds', 'plots', 'mailbox'):
                            for entry in (cy.get(slot_key) or []):
                                if isinstance(entry, dict):
                                    nm = str(entry.get('name') or '').strip()
                                    if len(nm) >= 2:
                                        names.add(nm)
                        pond = cy.get('pond') or {}
                        if isinstance(pond, dict):
                            for entry in (pond.get('fish') or []):
                                if isinstance(entry, dict):
                                    nm = str(entry.get('name') or '').strip()
                                    if len(nm) >= 2:
                                        names.add(nm)
            except Exception:
                pass
    return names


def _is_kawakaze_space_item(item, data_dir=None):
    """双层代码硬闸门：拦截归属江风本人、虚拟空间活动或送礼种植类误入待办。"""
    if not isinstance(item, dict):
        return True
    owner = str(item.get('owner') or '').strip().lower()
    if owner == 'kawakaze':
        return True
    ev = str(item.get('event') or '').strip()
    if not ev:
        return True
    if _SPACE_ACTION_RE.search(ev):
        return True
    if _PLANT_CONTEXT_RE.search(ev):
        for nm in _collect_space_plant_names(data_dir=data_dir):
            if nm and nm in ev:
                return True
    return False


def save_from_distill(conn, items, ref_now=None, source_ids='', data_dir=None):
    """将蒸馏产出的 upcoming 列表经硬闸门校验后入库，返回新增条数。"""
    if not conn or not isinstance(items, list):
        return 0
    ref = ref_now or datetime.now()
    added = 0
    for item in items:
        if not isinstance(item, dict):
            continue
        if _is_kawakaze_space_item(item, data_dir=data_dir):
            continue
        ev = str(item.get('event') or '').strip()[:40]
        if not ev:
            continue
        td = parse_target_date(item.get('target_date'), ref_now=ref)
        if not td:
            continue
        kind = str(item.get('kind') or 'event').strip().lower()
        if kind not in _VALID_KINDS:
            kind = 'event'
        try:
            if db.add_upcoming(conn, ev, td, kind=kind, source_ids=source_ids) is not None:
                added += 1
        except Exception:
            continue
    return added


def _day_label(target_date_str, today):
    try:
        td = datetime.strptime(target_date_str[:10], '%Y-%m-%d').date()
    except ValueError:
        return target_date_str[5:10]
    diff = (td - today).days
    mmdd = td.strftime('%m-%d')
    if diff == 0:
        return '今天（%s）' % mmdd
    if diff == 1:
        return '明天（%s）' % mmdd
    return mmdd


def context_line(conn, conf=None, now=None):
    """主对话上下文注入（今明两天事项，最多 3 条，无事返回 ''）。"""
    if not conn or not is_enabled(conf):
        return ''
    now = now or datetime.now()
    today = now.date()
    try:
        cutoff = (today - timedelta(days=2)).strftime('%Y-%m-%d')
        db.prune_expired_upcoming(conn, cutoff)
        start = today.strftime('%Y-%m-%d')
        end = (today + timedelta(days=1)).strftime('%Y-%m-%d')
        rows = db.due_upcoming(conn, start, end, include_reminded=True)
    except Exception:
        return ''
    if not rows:
        return ''
    parts = [
        '%s%s' % (_day_label(r['target_date'], today), r['event'])
        for r in rows[:3]
    ]
    return (
        '他最近的现实安排/你们约好的事（这是他的日程，别当成你自己的事；别像闹钟播报，聊天时顺口带一句就行）：'
        + '；'.join(parts)
    )


def proactive_candidate(conn, conf=None, now=None):
    """为主动搭话挑 1 条今明两天未提醒过的事项；无合适项返回 None。"""
    if not conn or not is_enabled(conf):
        return None
    now = now or datetime.now()
    today = now.date()
    try:
        start = today.strftime('%Y-%m-%d')
        end = (today + timedelta(days=1)).strftime('%Y-%m-%d')
        rows = db.due_upcoming(conn, start, end, include_reminded=False)
    except Exception:
        return None
    if not rows:
        return None
    # 优先 deadline / promise，其次日期更近的
    prio = {'promise': 0, 'deadline': 1, 'event': 2}
    rows_sorted = sorted(
        rows, key=lambda r: (r['target_date'], prio.get(r['kind'], 2), r['id']))
    r = rows_sorted[0]
    lbl = _day_label(r['target_date'], today)
    hint = '%s：%s（记在心里的事，可以顺口问一句，别像闹钟播报）' % (lbl, r['event'])
    return {
        'id': r['id'],
        'event': r['event'],
        'target_date': r['target_date'],
        'kind': r['kind'],
        'hint': hint,
    }


def mark_reminded(conn, event_id):
    if not conn or not event_id:
        return
    try:
        db.mark_upcoming_reminded(conn, event_id)
    except Exception:
        pass
