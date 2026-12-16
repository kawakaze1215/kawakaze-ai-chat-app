"""蒸馏：会话结束/满轮数/定时时把对话压成长期记忆。

Prompt 与《陪伴应用蒸馏prompt.md》一致；解析失败抛异常，
调用方捕获后不置 distilled，下次重试（幂等）。

2026-11-03 改造（方案模块 B）：
- 每条 episodic 带 feeling（她当时的感受，检索行回放情绪色彩）
- 输入带本会话话题相关的旧记忆（FTS 捞，非全量）：冲突比对用
- conflicts：新信息与旧条矛盾 → 旧条标疑惑+降权，不删（塔露拉式
  污染的手术刀；疑惑行进主 prompt 供"困惑"规则弹药）
- merges：过时/重复/被取代的 low 条合并成概要，底稿保留（superseded
  指向，检索过滤）——有遗忘曲线但不丢数据
- impression_delta：印象演化分级输出（-2/-1/0/+1/+2），由程序限幅缓变；
  单次小拌嘴只许 0（那只动短期情绪），明显冷淡或持续伤人才允许负分
- profile 事实层维持"新值置信度不低于旧值才覆盖"（只升不降不变）
"""
import json
import math
import re
from datetime import datetime

from . import db, embed, emotion, evolve as evolve_mod, io_util, retrieve, upcoming as upcoming_mod

_IN_CHUNK_SIZE = 400
_HIGH_CONF_DELETE_FLOOR = 0.75

PROMPT = '''你是记忆蒸馏器。读下面这段对话记录，从中提炼长期记忆。只输出 JSON，不输出任何其他文字。

<对话记录>
{messages}
</对话记录>

<他的现有画像>
{profile}
</他的现有画像>

<相关旧记忆（比对冲突用，只挑相关的看）>
{old_memories}
</相关旧记忆>

<她对用户的当前印象档位>
{impression}
</她对用户的当前印象档位>

提炼规则：

一、情景记忆（episodic）
1. 只记"发生过的事"：用户（他）现实生活中的行动、状态、决定、偏好表达、情绪事件。严格区分“他（用户现实）”与“她（江风虚拟小屋/庭院/外出活动）”，不记寒暄、不记她的回复内容，也不要把江风自己在小屋/庭院里的活动记成用户干的事。
2. 每条一句话，第三人称写用户。正文禁止写周几或具体几号（日期由程序用 ts 单独标，模型自己算容易错乱）；只许照消息行头或对话原话保留时段词（凌晨/上午/中午/下午/晚上/深夜）。例："他熬夜打V3到凌晨三点，次日睡到中午。"
3. 同一件事只出一条，取信息最全的那条。已有的旧记忆不在本次范围内，除非要冲突/合并处理。
4. importance 打分：0.9+ 生日、身份、重大偏好（游戏/设备/学业/求职相关）、明显情绪事件；0.5~0.9 普通事件、日常安排；0.3~0.5 琐事。
5. 每条带 feeling：她当时对这件事的感受，一句短语（如"有点心疼他熬夜""觉得这事对他挺重要"）。纯流水闲聊给空字符串。
6. 无事可记时 episodic 给空数组。宁可少记，不许编造，不许把她的猜测当事实。
7. 保留用户原始用词：用户说"V3""EU5""火纹"就原样这么记，不要规范化成全称——检索按字面走，存原词才搜得到。
8. 每条 episodic 必须附带 source_quote：从本轮<对话记录>中直接摘录 6~20 字用户原话碎片（若用户仅回了"对/嗯/好/不去了"等 ≤4 字极短答复，可连带前一条江风问句摘录 6~20 字），用来证明不是脑补；无依据则不许输出该条。

二、冲突处理（conflicts，双模式）
本轮新信息与上面相关旧记忆矛盾时，在 conflicts 里列：
- 默认 mode="confused"（不确定是否彻底推翻，或只是前后说法存疑）：填 id（旧条 id）+ mode="confused" + note（旧说法与新说法各半句）。旧条会被标疑惑、降权保留。
- 明确更正 mode="corrected"（用户亲口纠正或明确推翻旧事实，如"不是周三，改周四了""其实我没买那个"）：填 id + mode="corrected" + replacement（更正后的完整一句第三人称记忆，继承旧事时间）+ note + source_quote（6~20 字用户更正原话碎片）。程序会继承旧条原始时间写入新条并让旧错条彻底退役，不要在 episodic 里再重复输出改写版。

三、low 合并（merges）
相关旧记忆里过时、重复、或被新说法取代的 low 条（importance < 0.5）可合并：merges 里给 ids（旧条 id 列表）+ summary（一句话概要）。旧条底稿保留不再检索。importance ≥ 0.5 的不许合并。没有合适的给空数组。

四、画像事实（profile 增删改）
1. 操作三种：upsert（新槽或更新值）、delete（用户明确推翻旧事实）、noop。
2. key 用中文短词（作息/游戏偏好/设备/学业/社团/求职/称呼/外号/共同梗/雷点……），自然生长，不凑数；两人反复提起的专属默契与旧梗直接收进这里。
3. value 一句话，只写用户亲口说的或行为明确的，不外推，同样保留原始用词。
4. confidence：用户亲口直说 0.9；行为推断 0.6；单次出现且不确定 0.4。
5. 更新规则：新值 confidence 不低于旧值才覆盖，否则 noop。删除只在用户明确说"不是这样了"时执行。
6. 画像里已有的槽，本次对话没提到就 noop，不要重复输出。
7. 每条 upsert / delete 必须附带 source_quote（6~20 字本轮用户原话碎片，≤4 字极短答复可连带前一条江风问句）。

五、印象演化（impression_delta）
- 取值只允许 -2 / -1 / 0 / 1 / 2，对应本轮相处对她长期印象底色的温和拉动：
  - +2：走心深聊、明显被认真对待、兑现重要约定
  - +1：持续舒适相处、自然分享欲、被记挂
  - 0：普通日常、单次小拌嘴、无伤大雅的玩笑（必须给 0）
  - -1：明显敷衍冷淡、多次无视或踩雷点不哄不道歉
  - -2：持续恶劣、恶意伤人、严重失信
- 特别强调：已经处于高水位（在意/偏爱）时，普通闲聊默认给 0，只有真正有温度的相处才给 +1/+2，防止自动黏死在 1.0；严禁单次小拌嘴就降分，拿不准一律给 0。

六、未来小约定与待办（upcoming，可选）
- 仅当对话中他明确提到未来几天~几周内要交作业/考试/比赛/出门/约定一起做某事时才填；没有就给空数组 []，不硬编。
- 每条必须标注归属字段 owner（"user" | "both" | "kawakaze"）：
  - "user"：用户（他）现实生活中的安排、死线、考试、出门、开发计划等；
  - "both"：明确的两人共同约定（且不属于江风虚拟空间活动）；
  - "kawakaze"：她（江风）自己的事（程序会自动拦掉，不进用户待办）。
- 【严禁写入 upcoming 的红线】：
  1. 他送给江风的任何礼物、花籽、花苗、菜种、鱼苗、零食、家具（如“送月季和栀子花”）；
  2. 江风在虚拟空间里的任何活动（种花、翻花坛、种菜、浇水、养鱼、喂鱼、取邮箱、做饭、点外卖、洗漱、外出钓鱼/逛街等——这些全部由 world_state.json 的 pending_tasks 单独管理，不属于用户待办）。
- target_date 按对话消息行头的日期换算成 YYYY-MM-DD（如无确切日期可填"明天/下周三"由程序换算）；event ≤ 24 字；kind 取 deadline / event / promise。

输出格式（严格 JSON，无注释无多余字段）：

{{
  "episodic": [
    {{"content": "……", "ts": "YYYY-MM-DD HH:MM", "importance": 0.8, "feeling": "……", "source_ids": [12, 15], "source_quote": "……"}}
  ],
  "conflicts": [
    {{"id": 33, "mode": "confused", "note": "旧说…新说…"}},
    {{"id": 34, "mode": "corrected", "replacement": "更正后的完整一句记忆", "note": "旧说…新说…", "source_quote": "……"}}
  ],
  "merges": [
    {{"ids": [21, 34], "summary": "……"}}
  ],
  "profile_ops": [
    {{"op": "upsert", "key": "游戏偏好", "value": "……", "confidence": 0.9, "source_quote": "……"}},
    {{"op": "delete", "key": "……", "confidence": 0.95, "source_quote": "……"}},
    {{"op": "noop", "key": "……"}}
  ],
  "upcoming": [
    {{"event": "交数值代数报告", "target_date": "YYYY-MM-DD", "kind": "deadline", "owner": "user"}}
  ],
  "impression_delta": 0
}}

ts 从消息行头的 [YYYY-MM-DD HH:MM:SS] 原样复制该事件发生那条的时间（不用自己算）；source_ids 填来源消息的 id。'''


_DIALOG_TAG_RE = re.compile(r'<\s*(/?)\s*(对话记录|他的现有画像|相关旧记忆|她对用户的当前印象档位)[^>]*>')
_QUOTE_STRIP_RE = re.compile(
    r'[\s，。！？、；：""\'\'‘’（）()【】\[\]《》<>—…·～~,.;:!?`"\-_/\\|@#$%^&*+={}]+'
)


def _norm_quote_text(text):
    """去空白与常见中英文标点并转小写，供中文宽容原话子串校验。"""
    if not text:
        return ''
    return _QUOTE_STRIP_RE.sub('', str(text)).lower()


def _verify_user_quote(quote, rows):
    """中文宽容原话校验闸门：
    - 去空白、去常见中英文标点、转小写后，要求有效长度 >= 4 的连续子串命中本会话 role='user' 原话；
    - 若某条 user 消息归一化后长度 <= 4（如“对/嗯/好/不去了”极短答复），自动放宽到
      “紧邻前一条江风消息 + 当条用户消息”配对范围内校验；
    - 同时兼容用户连续多条短消息拼接。
    """
    q = _norm_quote_text(quote)
    if len(q) < 4 or not rows:
        return False

    consecutive_user = ''
    for idx, r in enumerate(rows):
        role = str(r['role'] if isinstance(r, dict) or hasattr(r, '__getitem__') else '')
        content = str(r['content'] or '')
        if role == 'user':
            u_norm = _norm_quote_text(content)
            if not u_norm:
                continue
            if q in u_norm:
                return True
            consecutive_user += u_norm
            if q in consecutive_user:
                return True
            if len(u_norm) <= 4 and idx > 0:
                prev_r = rows[idx - 1]
                if str(prev_r['role']) == 'assistant':
                    pair_norm = _norm_quote_text(prev_r['content']) + u_norm
                    if q in pair_norm:
                        return True
        else:
            consecutive_user = ''
    return False


def _escape_prompt_delimiters(text):
    """转义对话与记忆中的提示词边界标签，防止 </对话记录> 逃逸操纵蒸馏结果（#23）。"""
    if not text:
        return ''
    return _DIALOG_TAG_RE.sub(lambda m: '＜%s%s＞' % (m.group(1), m.group(2)), str(text))


def _format_messages(rows):
    return '\n'.join(
        '%d [%s] %s: %s' % (
            r['id'], r['ts'], r['role'], _escape_prompt_delimiters(r['content'])
        )
        for r in rows)


def _topic_query(user_texts):
    """会话文本 → 检索查询词串。中文无分词，长词整串 FTS 命不中库里
    短语（实测'和看牙的事再聊聊'整词匹配不到'他周五去看牙'），拆成
    2 字滑窗全交 LIKE 兜底——宁多勿漏，limit 截断兜成本。"""
    toks = re.findall(r'\w{2,}', user_texts or '')
    grams = set()
    for t in toks:
        if len(t) <= 2:
            grams.add(t)
        else:
            for i in range(len(t) - 1):
                grams.add(t[i:i + 2])
    return ' '.join(sorted(grams)[:40])


def _collect_old_memories(conn, rows, conf, data_dir, limit=8):
    """按本会话话题捞相关旧条目（冲突比对/合并素材），不全量灌——
    成本有界。返回带 id 的文本行。"""
    if not data_dir or not rows:
        return '（无）'
    user_texts = ' '.join(r['content'] for r in rows if r['role'] == 'user')
    query = _topic_query(user_texts)
    if not query:
        return '（无）'
    try:
        hits = retrieve.search(conn, query, conf or {}, data_dir)
    except Exception:
        return '（无）'
    mems = [h for h in hits if h.get('type') == 'memory'][:limit]
    if not mems:
        return '（无）'
    lines = []
    for h in mems:
        line = '#%d %s %s' % (h.get('id'), h['ts'][:10], h['text'])
        if h.get('feeling'):
            line += '（她觉得：%s）' % h['feeling']
        if h.get('confused'):
            line += '【已存疑惑】'
        lines.append(line)
    return '\n'.join(lines)


def _parse(raw, debug_log=None):
    """宽容解析：模型偶尔漏字段或换形状，不全盘报废。

    - 缺其中一个键 → 缺的当空列表（合理：漏 profile_ops = 无画像变更）
    - impression_delta 缺失/非法 → 0
    - 两个必需字段都缺 / 不是 JSON 对象 → 落盘原始输出到 debug_log 再抛错
    """
    data = io_util.extract_json_obj(raw)
    if not isinstance(data, dict):
        _dump_debug(debug_log, raw, '输出不是 JSON 对象')
        raise ValueError('蒸馏输出不是 JSON 对象（原始输出已存 debug 日志）')

    has_epi = 'episodic' in data
    has_ops = 'profile_ops' in data
    if not has_epi and not has_ops:
        _dump_debug(debug_log, raw, '两个必需字段都缺失')
        raise ValueError('蒸馏输出缺少 episodic 和 profile_ops（原始输出已存 debug 日志）')

    epi = data.get('episodic') or []
    ops = data.get('profile_ops') or []
    if not isinstance(epi, list) or not isinstance(ops, list):
        _dump_debug(debug_log, raw, '字段类型不是列表')
        raise ValueError('蒸馏输出字段类型不对（原始输出已存 debug 日志）')
    conflicts = data.get('conflicts') or []
    merges = data.get('merges') or []
    if not isinstance(conflicts, list):
        conflicts = []
    if not isinstance(merges, list):
        merges = []
    upcoming = data.get('upcoming') or []
    if not isinstance(upcoming, list):
        upcoming = []
    raw_delta = data.get('impression_delta', 0)
    if isinstance(raw_delta, bool):
        delta = 0
    else:
        try:
            delta = int(raw_delta)
        except (TypeError, ValueError):
            delta = 0
    if delta not in (-2, -1, 0, 1, 2):
        delta = 0
    return {'episodic': epi, 'profile_ops': ops,
            'conflicts': conflicts, 'merges': merges,
            'upcoming': upcoming,
            'impression_delta': delta}


def _dump_debug(path, raw, reason):
    if not path:
        return
    try:
        from datetime import datetime
        with open(path, 'a', encoding='utf-8') as f:
            f.write('\n[%s] %s\n%s\n' % (
                datetime.now().strftime('%Y-%m-%d %H:%M:%S'), reason,
                (raw or '')[:4000]))
    except Exception:
        pass


def _clamp_unit_float(val, default):
    if isinstance(val, bool) or val is None:
        return float(default)
    try:
        f = float(val)
    except (TypeError, ValueError):
        return float(default)
    if not math.isfinite(f):
        return float(default)
    return max(0.0, min(1.0, f))


def _recheck_profile(conn, op):
    """程序复核置信度：新值不低于旧值才覆盖；高置信度核心画像禁止无门槛 delete。
    返回 'upsert' / 'delete' / None。"""
    if not isinstance(op, dict):
        return None
    action = op.get('op')
    key = str(op.get('key') or '').strip()
    if not key:
        return None
    if action == 'delete':
        old = db.get_profile(conn, key)
        if old is None:
            return None
        old_conf = _clamp_unit_float(old['confidence'], 0.6)
        raw_dc = op.get('confidence')
        del_conf = None
        if raw_dc is not None and not isinstance(raw_dc, bool):
            try:
                f = float(raw_dc)
                if math.isfinite(f):
                    del_conf = max(0.0, min(1.0, f))
            except (TypeError, ValueError):
                del_conf = None
        if old_conf >= _HIGH_CONF_DELETE_FLOOR:
            # 高置信度核心画像（>=0.75）：无置信度或低置信度 delete 一律拒删，仅放行明确更高置信度
            if del_conf is None or del_conf <= old_conf:
                return None
            return 'delete'
        if del_conf is not None and del_conf < old_conf:
            return None
        return 'delete'
    if action != 'upsert':
        return None
    new_conf = _clamp_unit_float(op.get('confidence', 0.6), 0.6)
    old = db.get_profile(conn, key)
    if old is None or new_conf >= _clamp_unit_float(old['confidence'], 0.6):
        return 'upsert'
    return None


def _clamp_ts(raw, src_ids, row_ts, lo, hi, fallback):
    """校验+规范化模型填的事件 ts（2026-11-20，修“旧事时间说不准”）。
    只收合法格式并统一补齐秒（分钟级 ts 会让 relative_tag 解析失败，
    记忆行丢相对标签）；落在本会话消息时间范围外（模型把凌晨日期
    记错）或解析失败 → 来源消息 ts → 会话中位消息 ts。
    返回标准化 'YYYY-MM-DD HH:MM:SS'。"""
    s = str(raw or '').strip()[:19].replace('T', ' ')
    t = None
    for fmt in ('%Y-%m-%d %H:%M:%S', '%Y-%m-%d %H:%M'):
        try:
            t = datetime.strptime(s, fmt)
            break
        except ValueError:
            continue
    if t is not None and lo is not None and not (lo <= t <= hi):
        t = None                      # 越界：当解析失败走兑底
    if t is None:
        for i in src_ids:
            if i in row_ts:
                return str(row_ts[i])[:19]
        return fallback
    return t.strftime('%Y-%m-%d %H:%M:%S')


def run_for_session(conn, client, session_id, debug_log=None, data_dir=None,
                    conf=None, timeout=None, retry=None, require_quote=True):
    """蒸馏一个会话的未蒸馏消息。成功返回摘要行，失败抛异常。

    timeout/retry 直传 client.distill（退出蒸馏用短超时+0 重试，
    卡住快速放弃；默认 None 走 client 自身配置，其他调用方不受影响）。
    require_quote 默认 True：启用中文宽容 source_quote 原话校验闸门（仅拦截单条，不炸整轮事务）。
    """
    rows = db.session_messages(conn, session_id, only_undistilled=True)
    if not rows:
        return '会话 %d 无未蒸馏消息' % session_id

    profile_txt = '\n'.join(
        '%s: %s (%.1f)' % (p['key'], p['value'], p['confidence'])
        for p in db.all_profiles(conn)) or '（暂无）'
    old_txt = _collect_old_memories(conn, rows, conf, data_dir)
    imp_parts = []
    if data_dir:
        try:
            imp_data = emotion.read_impression(data_dir) or {}
            imp_lbl = str(imp_data.get('label') or '').strip()
            imp_val = imp_data.get('value')
            imp_trend = str(imp_data.get('trend') or 'steady').strip()
            if imp_lbl and imp_val is not None:
                imp_parts.append(
                    '当前档位：%s（水位 %.2f，趋势：%s）'
                    % (imp_lbl, float(imp_val), imp_trend)
                )
            elif imp_lbl:
                imp_parts.append('当前档位：%s（趋势：%s）' % (imp_lbl, imp_trend))
        except Exception:
            pass
        try:
            imp_line = emotion.impression_lines(data_dir, conf)
            if imp_line:
                imp_parts.append(imp_line)
        except Exception:
            pass
    imp_txt = '\n'.join(imp_parts)
    prompt = PROMPT.format(messages=_format_messages(rows),
                           profile=_escape_prompt_delimiters(profile_txt),
                           old_memories=_escape_prompt_delimiters(old_txt),
                           impression=_escape_prompt_delimiters(imp_txt or '熟稔'))
    # 只在有值时才传：老签名 client（自定义/mock 的 distill(prompt)）不受影响
    extra = {}
    if timeout is not None:
        extra['timeout'] = timeout
    if retry is not None:
        extra['retry'] = retry
    data = _parse(client.distill(prompt, **extra), debug_log)

    n_epi = n_prof = n_conf = n_corrected = n_merge = 0
    new_epis = []
    # ts 兑底素材（2026-11-20）：本会话消息时间表 + 上下界
    row_ts = {r['id']: str(r['ts'])[:19] for r in rows}
    try:
        times = [datetime.strptime(v, '%Y-%m-%d %H:%M:%S')
                 for v in row_ts.values()]
        lo, hi = min(times), max(times)
    except ValueError:
        lo = hi = None
    logger = io_util.get_storage_logger(data_dir, 'kawakaze.distill')
    exact_msg_ids = [r['id'] for r in rows if type(r['id']) is int]

    conn.execute('BEGIN')
    try:
        for item in data['episodic']:
            if not isinstance(item, dict):
                logger.warning('distill skip non-dict episodic item: %r', item)
                continue
            content = str(item.get('content') or '').strip()
            if not content:
                logger.warning('distill skip empty episodic content')
                continue
            quote = str(item.get('source_quote') or '').strip()
            if require_quote and not _verify_user_quote(quote, rows):
                logger.warning(
                    'distill skip episodic (unverified source_quote=%r): %s',
                    quote[:40], content[:60],
                )
                continue
            raw_sids = item.get('source_ids')
            if not isinstance(raw_sids, list):
                raw_sids = []
            src_ids = [i for i in raw_sids
                       if type(i) is int and i in row_ts]
            fallback = str(row_ts.get(src_ids[0]) if src_ids
                           else rows[len(rows) // 2]['ts'])[:19]
            ts = _clamp_ts(item.get('ts'), src_ids, row_ts, lo, hi, fallback)
            if not src_ids:
                src_ids = list(exact_msg_ids)
            imp = _clamp_unit_float(item.get('importance', 0.5), 0.5)
            feeling_s = str(item.get('feeling', '') or '')
            epi_id = db.insert_episodic(
                conn, content, ts, imp,
                ','.join(str(i) for i in src_ids),
                feeling=feeling_s)
            if epi_id is not None:
                n_epi += 1
                new_epis.append((epi_id, content, ts, feeling_s, quote))
        # 冲突双模式：默认 confused（标疑惑+降权）；明确更正 corrected（继承旧 ts 入库 + 旧错条 supersede 退役）
        for c in data['conflicts']:
            if not isinstance(c, dict):
                logger.warning('distill skip non-dict conflict item: %r', c)
                continue
            raw_cid = c.get('id')
            if isinstance(raw_cid, bool):
                continue
            try:
                cid = int(raw_cid)
            except (TypeError, ValueError):
                continue
            if cid <= 0:
                continue
            old_row = conn.execute(
                "SELECT id, ts, content, importance, feeling, source, category, superseded_by "
                "FROM episodic_memories WHERE id=?",
                (cid,),
            ).fetchone()
            if not old_row:
                continue
            mode = str(c.get('mode') or 'confused').strip().lower()
            if mode == 'corrected':
                if old_row['superseded_by'] is not None:
                    continue
                replacement = str(c.get('replacement') or '').strip()
                quote = str(c.get('source_quote') or '').strip()
                if not replacement:
                    logger.warning('distill skip corrected conflict #%d: empty replacement', cid)
                    continue
                if require_quote and not _verify_user_quote(quote, rows):
                    logger.warning(
                        'distill skip corrected conflict #%d (unverified source_quote=%r)',
                        cid, quote[:40],
                    )
                    continue
                orig_ts = str(old_row['ts'])[:19]
                old_imp = _clamp_unit_float(old_row['importance'], 0.6)
                new_imp = _clamp_unit_float(c.get('importance'), old_imp)
                new_feeling = (
                    str(c.get('feeling') or '').strip()
                    if c.get('feeling') is not None
                    else str(old_row['feeling'] or '').strip()
                )
                raw_csids = c.get('source_ids')
                if not isinstance(raw_csids, list):
                    raw_csids = []
                c_src_ids = [i for i in raw_csids if type(i) is int and i in row_ts]
                if not c_src_ids:
                    c_src_ids = list(exact_msg_ids)
                new_id = db.insert_episodic(
                    conn, replacement, orig_ts, new_imp,
                    ','.join(str(i) for i in c_src_ids),
                    feeling=new_feeling,
                    source=str(old_row['source'] or ''),
                    category=str(old_row['category'] or ''),
                )
                if new_id is not None:
                    db.supersede(conn, [cid], new_id)
                    new_epis.append((new_id, replacement, orig_ts, new_feeling, quote))
                    n_corrected += 1
            else:
                db.mark_confused(conn, cid)
                n_conf += 1
        # low 合并：概要条入库+旧条 superseded（底稿保留），严格过滤 bool 并分批参数化查询
        for mg in data['merges']:
            if not isinstance(mg, dict):
                logger.warning('distill skip non-dict merge item: %r', mg)
                continue
            raw_ids = mg.get('ids')
            if not isinstance(raw_ids, list):
                continue
            ids = []
            seen_m = set()
            for i in raw_ids:
                if type(i) is int and i > 0 and i not in seen_m:
                    seen_m.add(i)
                    ids.append(i)
            summary = str(mg.get('summary', '') or '').strip()
            if not ids or not summary:
                continue
            old_rows = []
            for idx in range(0, len(ids), _IN_CHUNK_SIZE):
                batch = ids[idx:idx + _IN_CHUNK_SIZE]
                ph = ','.join('?' for _ in batch)
                old_rows.extend(conn.execute(
                    "SELECT id, ts, importance FROM episodic_memories "
                    "WHERE id IN (%s) AND superseded_by IS NULL "
                    "AND importance < 0.5" % ph,
                    batch).fetchall())
            if len(old_rows) < 2:
                continue                  # 合并至少两条才有意义
            newest_ts = max(r['ts'] for r in old_rows)
            new_id = db.insert_episodic(
                conn, summary, newest_ts, 0.4,
                ','.join(str(r['id']) for r in old_rows),
                feeling='（合并概要）')
            if new_id is not None:
                db.supersede(conn, [r['id'] for r in old_rows], new_id)
                n_merge += 1
                new_epis.append((new_id, summary, newest_ts, '', ''))
        for op in data['profile_ops']:
            if not isinstance(op, dict):
                logger.warning('distill skip non-dict profile_op: %r', op)
                continue
            act = _recheck_profile(conn, op)
            key = str(op.get('key') or '').strip()
            if act in ('upsert', 'delete') and key:
                quote = str(op.get('source_quote') or '').strip()
                if require_quote and not _verify_user_quote(quote, rows):
                    logger.warning(
                        'distill skip profile_op %s %s (unverified source_quote=%r)',
                        act, key, quote[:40],
                    )
                    continue
                old = db.get_profile(conn, key)
                old_val = old['value'] if old is not None else None
                old_conf = _clamp_unit_float(old['confidence'], 0.6) if old is not None else None
                if act == 'upsert':
                    new_val = str(op.get('value', '') or '')
                    conf_v = _clamp_unit_float(op.get('confidence', 0.6), 0.6)
                    if old is None or old_val != new_val:
                        db.insert_profile_revision(
                            conn, key,
                            old_value=old_val, old_confidence=old_conf,
                            new_value=new_val, new_confidence=conf_v,
                            op='upsert', source_quote=quote,
                        )
                    db.upsert_profile(conn, key, new_val, conf_v)
                    n_prof += 1
                elif act == 'delete':
                    db.insert_profile_revision(
                        conn, key,
                        old_value=old_val, old_confidence=old_conf,
                        new_value=None, new_confidence=None,
                        op='delete', source_quote=quote,
                    )
                    conn.execute('DELETE FROM profile_facts WHERE key=?',
                                 (key,))
                    n_prof += 1
        db.mark_distilled(conn, session_id, msg_ids=exact_msg_ids)
        conn.execute('COMMIT')
    except Exception:
        conn.execute('ROLLBACK')
        raise

    # 事务外异步补写语境增强向量：绝不放进 BEGIN/COMMIT，任何异常静默跳过
    if new_epis and embed.is_enabled(conf):
        try:
            model = embed.get_model(conf)
            emb_texts = [
                embed.build_embedding_text(c, ts=t, feeling=f, user_quote=q)
                for _, c, t, f, q in new_epis
            ]
            vecs = embed.embed_batch(emb_texts, conf)
            for item_e, vec in zip(new_epis, vecs):
                eid = item_e[0]
                blob = embed.pack_vector(vec) if vec is not None else b''
                if blob:
                    db.set_episodic_embedding(conn, eid, blob, model)
        except Exception:
            pass

    # 事务外写入未来小约定（#5）：失败静默，绝不影响主蒸馏
    if data.get('upcoming') and upcoming_mod.is_enabled(conf):
        try:
            ref_now = hi or datetime.now()
            src_all = ','.join(str(r['id']) for r in rows[-6:])
            upcoming_mod.save_from_distill(
                conn, data['upcoming'], ref_now=ref_now, source_ids=src_all,
                data_dir=data_dir)
        except Exception:
            pass

    # 印象演化（走分级缓变 apply_impression_level；跨档仅落轻量待复盘标记，零同步 LLM 调用）
    delta_note = ''
    if data['impression_delta'] and data_dir:
        try:
            old_label, new_label, _new_val, tier_changed = emotion.apply_impression_level(
                data_dir,
                data['impression_delta'],
                why='distill:session=%d' % session_id,
            )
            delta_note = '，印象→%s' % new_label
            if tier_changed:
                try:
                    evolve_mod.mark_pending_reflect(
                        data_dir,
                        reason='tier_changed:%s->%s' % (old_label, new_label),
                    )
                except Exception:
                    pass
        except Exception:
            pass
    corr_note = ('，%d 条更正退役' % n_corrected) if n_corrected else ''
    return '会话 %d 蒸馏完成：%d 条记忆，%d 项画像，%d 冲突标疑惑%s，%d 组合并%s' % (
        session_id, n_epi, n_prof, n_conf, corr_note, n_merge, delta_note)
