# -*- coding: utf-8 -*-
"""《杀戮尖塔 2》标准游戏插件适配器（纯 Python 标准库，必推进防锁死状态机）。

- 通过 subprocess 调用同目录 controller/sts2.js（Windows 下 CREATE_NO_WINDOW 隐藏黑框，UTF-8 + 硬超时保护）；
- 严禁直接访问 memory.db / space.py / world_state.json；
- 支持 3 模式：
  - assist（默认·军师参谋）：纯看给意见，绝不自动替玩家出牌/点选项；支持聊天问答与 lookup 查图鉴；
  - auto（全自动爬塔）：Progress-Guaranteed Watchdog 状态机（0 Token 确定性直通 + 动态精准 DSL + 同状态看门狗纠偏 + 全界面破锁兜底）；
  - coop（联机队友）：等待队友不抢回合，act 自动附加 --mode coop --wait。
"""
import difflib
import os
import re
import subprocess
import sys
import threading
import time
from datetime import datetime

DEFAULT_MODE = 'assist'
DEFAULT_STEP_DELAY_SEC = 0.5
DEFAULT_POLL_SEC = 3
DEFAULT_URL = ''
_VALID_MODES = frozenset({'assist', 'auto', 'coop'})
_VALID_INSTANCES = frozenset({'human', 'companion'})
_MAX_RECENT_LOGS = 8
_MAX_RECENT_TURNS = 4
_MAX_RECENT_REPORTS = 4
_MAX_FAILURES = 4
_COMPANION_OFFLINE_ERR = (
    '未检测到双开副窗口：请在游戏主菜单进入「游玩 → 多人联机 → 邀请 AI 队友」'
    '拉起副窗口，待副窗口就绪后再点击开始。'
)

_REPORT_STRIP = '，。、；：！？…—-~·"\'（）《》()[]【】 \t\r\n'
_REPORT_TAILS = '啊呢吧吗哦哇嘛呀哈嘿咯哟啦喽了'

# 非局内推进类元动作（判断“仅剩单一确定动作”时剔除）
_META_NON_GAMEPLAY_ACTIONS = frozenset({
    'save_and_quit',
    'abandon_run',
    'return_to_main_menu',
    'switch_profile',
    'invite_ai_teammate',
})

# auto/coop 模式永久硬拦截的退局/弃局命令（严禁 AI 自己保存退出回主菜单）
_BLOCKED_QUIT_CMD_RE = re.compile(r'\b(save_and_quit|abandon_run|return_to_main_menu)\b', re.IGNORECASE)

# 可用动作 -> 精准合法 DSL 语法映射（每次仅注入当前画面涉及的合法命令）
_ACTION_DSL_HINTS = (
    ({'play_card', 'end_turn'}, '出牌与结束回合：`play 0 0; play 1; play 2`（下标0牌打0号怪，无目标写 `play 1`；可按稳定 ID 写 `play cid:12 0`；**优先把当前能量全部花光再结束回合；若不确定抽牌或还有余费，可不写 `; end`，打到没费时系统会自动 0 Token 结束回合**）'),
    ({'use_potion', 'discard_potion'}, '药水：`potion 0 0`（无目标写 `potion 0`）或 `discard_potion 0`'),
    ({'choose_reward_card'}, '奖励选牌：`pick_card 0; collect`（选第0张卡并领走其余奖励）或 `skip_card; collect`（跳过拿牌）——**严禁在此界面使用 play 或 select**'),
    ({'collect_rewards_and_proceed', 'claim_reward', 'choose_reward'}, '领取战利品：`collect`（自动领完并继续）或 `reward 0`'),
    ({'select_deck_card', 'confirm_selection'}, '牌库/手牌网格选择（升级/删牌/变化/多选）：`select 0; confirm` 或 `confirm`'),
    ({'choose_map_node'}, '地图选路：`map 0`（选择 [0] 号节点）'),
    ({'choose_event_option'}, '事件选项：`event 0`（选择 [0] 号选项）'),
    ({'choose_rest_option'}, '火堆休息/锻造：`rest <编号>`（看清战报里各编号对应休息还是锻造；**血量≥65%优先选锻造升级核心牌，严禁只掉几滴血去睡觉回血！仅血量<55%或紧邻精英/Boss且<65%才休息**）'),
    ({'open_chest', 'choose_treasure_relic'}, '宝箱房：`chest`（开箱）或 `treasure 0`（领第0个遗物）'),
    ({'open_shop_inventory', 'buy_card', 'buy_relic', 'buy_potion', 'remove_card_at_shop', 'close_shop'}, '商店：`shop open` / `buy_card 0` / `buy_relic 0` / `buy_potion 0` / `remove_card` / **离开商店直接写 `shop close; proceed` 或 `proceed`（同层逛完严禁再 `shop open`）**'),
    ({'proceed', 'continue', 'confirm_modal', 'modal_confirm'}, '过场/弹窗：`proceed` / `continue` / `modal confirm`'),
    ({'select_character', 'embark', 'open_character_select', 'new_run'}, '开局选人：`char <编号>; embark`（从已解锁角色中轮换挑选不同职业体验，不要总选 [0] 铁甲战士！）/ `new_run standard`'),
)


# 塔 2 v0.114.0 全 6 职业专属机制卡（按当前对局角色动态注入，0 冗余 Token）
_CHARACTER_GUIDES = (
    (
        ('储君', 'REGENT'),
        '【当前职业专属机制：储君（Regent）】\n'
        '- 初始遗物「天赋君权」开局提供星辉（★）。**星辉是第二资源且跨回合永久保留、回合结束不会清空**！\n'
        '- 回合内优先打出产星牌积攒星辉，再用星辉释放 `[N星]`/`[X星]` 强力牌与铸刃（Forge/君王之刃）爆发。\n'
        '- 牌面 `[X费/Y星]` 需同时满足能量与星辉；**`[0费/Y星]` 或 `[Y星]` 牌即使当前能量为 0，只要星辉够依然可以打出！**',
    ),
    (
        ('亡灵契约师', 'NECROBINDER'),
        '【当前职业专属机制：亡灵契约师（Necrobinder）】\n'
        '- 初始遗物「缚魂命匣」每回合召唤宠物「奥斯提（Osty）」，奥斯提会替你承伤并与出击/召唤牌联动，优先维持奥斯提血量与召唤层数。\n'
        '- 敌人身上的「灾厄（Doom）」层数 ≥ 其当前血量时，会在回合末直接处决敌人，可据此省下多余攻击去叠甲。',
    ),
    (
        ('愚者', 'FOOL'),
        '【当前职业专属机制：愚者（Fool）】\n'
        '- 初始遗物「歌曲之弓」开局自带「瞄准（Aim）」并拥有箭矢槽。\n'
        '- 核心顺序：**先打叠「瞄准」与装填/强化箭矢的技能与能力牌，再打射击（Shoot）攻击牌**打出高额爆发，切忌未叠加成就先把箭乱射完。',
    ),
    (
        ('故障机器人', 'DEFECT'),
        '【当前职业专属机制：故障机器人（Defect）】\n'
        '- 破损核心 + 3 充能球槽；优先生成充能球、挂「集中（Focus）」与扩容球槽，再通过激发（Evoke）/双重释放打高额球伤或冰球稳防。',
    ),
    (
        ('静默猎手', 'SILENT'),
        '【当前职业专属机制：静默猎手（Silent）】\n'
        '- 蛇之戒指首回合多抽 2 牌；擅长中毒/小刀（Shiv）/弃牌过牌流，优先过牌、上毒或挂精准/残影等能力，再集中输出与叠甲。',
    ),
    (
        ('铁甲战士', 'IRONCLAD'),
        '【当前职业专属机制：铁甲战士（Ironclad）】\n'
        '- 燃烧之血战后回血，擅长易伤/力量/消耗流；先挂易伤（如痛击）与加力量/消耗联动能力，再打高伤攻击牌。',
    ),
)


def _build_character_guide(character, obs_text=''):
    """仅按当前对局角色动态返回对应 2~3 行专属机制卡，避免无关职业占用上下文。"""
    ch = str(character or '').strip()
    obs = str(obs_text or '')
    for keys, guide in _CHARACTER_GUIDES:
        if any(k in ch for k in keys):
            return guide
    # 兜底按战报特征识别
    if '星 ' in obs or '星]' in obs:
        return _CHARACTER_GUIDES[0][1]
    if '奥斯提' in obs:
        return _CHARACTER_GUIDES[1][1]
    if '瞄准' in obs and '箭' in obs:
        return _CHARACTER_GUIDES[2][1]
    if '球(' in obs or '集中 ' in obs:
        return _CHARACTER_GUIDES[3][1]
    return ''


def _extract_character_from_header(obs_text):
    """从战报首行 [界面:... | 角色名 | 控制:...] 提取当前对局角色名。"""
    first_ln = (str(obs_text or '').strip().splitlines() or [''])[0]
    for keys, _ in _CHARACTER_GUIDES:
        for k in keys:
            if k in first_ln:
                return keys[0]
    return ''


def _norm_report(text):
    s = str(text or '')
    for ch in _REPORT_STRIP:
        s = s.replace(ch, '')
    for ch in _REPORT_TAILS:
        s = s.replace(ch, '')
    return s.strip()


def _is_report_repeated(recent_reports, candidate, window=_MAX_RECENT_REPORTS, threshold=0.65):
    nc = _norm_report(candidate)
    if not nc:
        return True
    for old_raw in (recent_reports or [])[-window:]:
        no = _norm_report(old_raw)
        if no and difflib.SequenceMatcher(None, nc, no).ratio() >= threshold:
            return True
    return False


def _extract_sts2_summary(obs_text):
    s = str(obs_text or '').strip()
    if not s:
        return '杀戮尖塔 2 运行中'
    lines = [ln.strip() for ln in s.splitlines() if ln.strip()]
    head = lines[0] if lines else ''
    hp_line = next((ln for ln in lines if ln.startswith('我方:') or ln.startswith('HP')), '')
    return (f'{head} | {hp_line}' if hp_line else head)[:140]


def _state_signature(obs_text):
    """提取用于看门狗比对的局面指纹（界面/层/回合/血量/能量/手牌/选项/可用动作）。"""
    s = str(obs_text or '').strip()
    if not s:
        return ''
    kept = []
    for ln in s.splitlines():
        t = ln.strip()
        if not t or t.startswith('[执行结果]') or t.startswith('[等待'):
            continue
        kept.append(t)
    return '\n'.join(kept[:24])


def _parse_observe_state(obs_text):
    """结构化解析 controller 压缩战报，供 Fast-Path 确定性直通与看门狗使用。"""
    s = str(obs_text or '')
    m_scr = re.search(r'界面[:：]\s*([A-Za-z0-9_]+)', s)
    screen = m_scr.group(1).upper() if m_scr else ''
    m_fl = re.search(r'层[:：]\s*(\d+)', s)
    floor = int(m_fl.group(1)) if m_fl else None
    waiting = '[等待队友]' in s

    m_en = re.search(r'能量\s+(\d+)', s)
    energy = int(m_en.group(1)) if m_en else None
    m_st = re.search(r'星\s+(\d+)', s)
    stars = int(m_st.group(1)) if m_st else 0
    character = _extract_character_from_header(s)
    m_hp = re.search(r'HP\s+(\d+)\s*/\s*(\d+)', s)
    hp_cur = int(m_hp.group(1)) if m_hp else None
    hp_max = int(m_hp.group(2)) if m_hp else None
    hp_ratio = (hp_cur / hp_max) if (hp_cur is not None and hp_max and hp_max > 0) else None

    actions = []
    m_act = re.search(r'可用动作[:：]\s*([^\r\n]+)', s)
    if m_act:
        actions = [a.strip() for a in m_act.group(1).split(',') if a.strip()]
    gameplay_actions = [a for a in actions if a not in _META_NON_GAMEPLAY_ACTIONS]

    has_pending = (
        'select_deck_card' in actions
        or 'confirm_selection' in actions
        or 'pending_choice' in s
        or '待选' in s
        or '请选择' in s
    )

    # 解析手牌区与费用
    hand_empty = ('手牌: 无' in s) or ('手牌：无' in s)
    hand_cards = []
    in_hand = False
    for raw_ln in s.splitlines():
        ln = raw_ln.strip()
        if ln.startswith('手牌:') or ln.startswith('手牌：'):
            in_hand = True
            continue
        if in_hand:
            if not ln.startswith('-'):
                in_hand = False
                continue
            unplayable = (
                '[不可打:' in ln
                or '不可打出' in ln
                or '无法打出' in ln
                or '不可用' in ln
                or ('状态牌' in ln and '费' not in ln)
            )
            m_id = re.match(r'^-\s*\[(\d+)(?:\s+cid:(\d+))?\]', ln)
            c_idx = int(m_id.group(1)) if m_id else len(hand_cards)
            c_cid = int(m_id.group(2)) if (m_id and m_id.group(2)) else None
            # 兼容 [1费]、[1费/2星]、[0费/2星]、[2星]、[X费]、[X星] 复合费用括号
            cost = None
            is_x_cost = False
            star_cost = 0
            is_star_x = False
            m_bracket = re.search(r'\[([^\]]*(?:费|星)[^\]]*)\]', ln)
            if m_bracket:
                b_txt = m_bracket.group(1)
                m_ec = re.search(r'(\d+|X|x)费', b_txt)
                if m_ec:
                    c_raw = m_ec.group(1).upper()
                    is_x_cost = (c_raw == 'X')
                    cost = 0 if is_x_cost else int(c_raw)
                m_sc = re.search(r'(\d+|X|x)星', b_txt)
                if m_sc:
                    s_raw = m_sc.group(1).upper()
                    is_star_x = (s_raw == 'X')
                    star_cost = 0 if is_star_x else int(s_raw)
                    if cost is None:
                        cost = 0  # 纯星辉牌（如 [2星]）能量费用为 0
            targets = []
            m_tgt = re.search(r'\(目标[:：]([^)]+)\)', ln)
            if m_tgt:
                targets = [int(x) for x in re.findall(r'\d+', m_tgt.group(1))]
            hand_cards.append({
                'idx': c_idx,
                'cid': c_cid,
                'line': ln,
                'cost': cost,
                'is_x_cost': is_x_cost,
                'star_cost': star_cost,
                'is_star_x': is_star_x,
                'unplayable': unplayable,
                'targets': targets,
            })

    # 解析选角界面已解锁角色列表
    unlocked_chars = []
    if screen == 'CHARACTER_SELECT' or 'select_character' in actions:
        for raw_ln in s.splitlines():
            ln = raw_ln.strip()
            m_ch = re.match(r'^-\s*\[(\d+)\]\s*(.+)$', ln)
            if m_ch and '[未解锁]' not in ln:
                cname = re.sub(r'\s*\[已选\]\s*', '', m_ch.group(2)).strip()
                unlocked_chars.append((int(m_ch.group(1)), cname))

    is_idle_menu = screen in ('MAIN_MENU', 'GAME_OVER', 'VICTORY', 'RUN_OVER') or (not gameplay_actions)
    return {
        'screen': screen,
        'floor': floor,
        'character': character,
        'waiting': waiting,
        'energy': energy,
        'stars': stars,
        'hp_cur': hp_cur,
        'hp_max': hp_max,
        'hp_ratio': hp_ratio,
        'actions': actions,
        'gameplay_actions': gameplay_actions,
        'has_pending': has_pending,
        'hand_empty': hand_empty,
        'hand_cards': hand_cards,
        'unlocked_chars': unlocked_chars,
        'is_idle_menu': is_idle_menu,
    }


def _compute_fast_path_action(parsed):
    """0 Token 确定性直通：返回 (action_cmd, reason) 或 (None, '')。"""
    if not isinstance(parsed, dict) or parsed.get('waiting'):
        return None, ''
    screen = parsed.get('screen', '')
    actions = parsed.get('actions') or []
    g_actions = parsed.get('gameplay_actions') or []

    # 1) COMBAT 无待选弹窗、有 end_turn，且手牌为空或所有牌均不可打出 / 费用 > 当前能量 / 星辉费 > 当前星辉 -> 直接 end
    if screen == 'COMBAT' and not parsed.get('has_pending') and 'end_turn' in actions:
        if parsed.get('hand_empty'):
            return 'end', '战斗手牌为空，0 Token 直通结束回合'
        energy = parsed.get('energy')
        stars = int(parsed.get('stars') or 0)
        cards = parsed.get('hand_cards') or []
        if energy is not None and cards:
            has_playable = False
            for c in cards:
                if c.get('unplayable'):
                    continue
                cost = c.get('cost')
                scost = int(c.get('star_cost') or 0)
                if (cost is None or cost <= energy) and scost <= stars:
                    has_playable = True
                    break
            if not has_playable:
                return 'end', f'当前能量 {energy}/星辉 {stars} 无可打出牌，0 Token 直通结束回合'

    # 1.5) 选角界面仅解锁了 1 个可选职业（如联机副窗新档仅解锁 [0] 铁甲战士），0 Token 直接选定并出发/准备
    if screen == 'CHARACTER_SELECT' and 'embark' in actions and len(parsed.get('unlocked_chars') or []) == 1:
        only_idx, only_name = parsed['unlocked_chars'][0]
        return f'char {only_idx}; embark', f'仅解锁「{only_name}」，0 Token 直通确认并准备出发'

    # 2) 仅剩单一确定推进动作 -> 直接执行对应 DSL
    if len(g_actions) == 1:
        only = g_actions[0]
        single_map = {
            'end_turn': ('end', '仅剩结束回合动作，0 Token 直通'),
            'proceed': ('proceed', '仅剩单一推进动作，0 Token 直通'),
            'open_chest': ('chest', '仅剩开宝箱动作，0 Token 直通'),
            'collect_rewards_and_proceed': ('collect', '仅剩领取战利品推进，0 Token 直通'),
            'confirm_selection': ('confirm', '仅剩确认选择动作，0 Token 直通'),
            'continue': ('continue', '仅剩继续动作，0 Token 直通'),
            'confirm_modal': ('modal confirm', '仅剩弹窗确认动作，0 Token 直通'),
            'modal_confirm': ('modal confirm', '仅剩弹窗确认动作，0 Token 直通'),
        }
        if only in single_map:
            return single_map[only]

    return None, ''


def _build_dynamic_dsl_prompt(actions):
    """按当前可用动作精准拼装合法 DSL 语法提示，杜绝跨界面写错命令。"""
    act_set = set(actions or [])
    matched = []
    for keys, hint in _ACTION_DSL_HINTS:
        if act_set & keys:
            matched.append(f'- {hint}')
    if not matched:
        matched = [
            '- 出牌结束：`play 0 0; end` | 选牌：`pick_card 0; collect` | 网格：`select 0; confirm`',
            '- 地图/事件/火堆/宝箱/过场：`map 0` / `event 0` / `rest 0` / `chest` / `proceed`',
        ]
    return '【当前界面唯一允许的合法 DSL 语法（严禁编造其他命令）】\n' + '\n'.join(matched)


def _guard_premature_end(action_seq, parsed, stuck_cnt=0):
    """战斗剩费防早退护栏：当序列末尾带 end 且预计执行后仍有余费和未打出的可打手牌时，自动剥离 end。

    返回 (adjusted_action, guard_note, blocked_empty_end)。
    """
    if not isinstance(parsed, dict) or parsed.get('screen') != 'COMBAT' or parsed.get('has_pending'):
        return action_seq, '', False
    energy = parsed.get('energy')
    cards = parsed.get('hand_cards') or []
    if energy is None or not cards:
        return action_seq, '', False

    parts = [p.strip() for p in re.split(r'[;\n]+', str(action_seq or '')) if p.strip()]
    if not parts:
        return action_seq, '', False
    last_low = parts[-1].lower()
    if last_low not in ('end', 'end_turn'):
        return action_seq, '', False

    # 统计本序列将打出的手牌与总消耗（同时核算能量费与储君星辉费）
    stars = int(parsed.get('stars') or 0)
    by_idx = {c['idx']: c for c in cards if c.get('idx') is not None}
    by_cid = {c['cid']: c for c in cards if c.get('cid') is not None}
    used_indices = set()
    planned_cost = 0
    planned_star_cost = 0
    uses_x_cost = False
    for step in parts[:-1]:
        toks = step.split()
        if not toks:
            continue
        cmd = toks[0].lower()
        if cmd in ('play', 'p', 'play_card') and len(toks) >= 2:
            ref = toks[1].lower()
            card_obj = None
            if ref.startswith('cid:') and ref[4:].isdigit():
                card_obj = by_cid.get(int(ref[4:]))
            elif ref.isdigit():
                card_obj = by_idx.get(int(ref))
            if card_obj is not None:
                used_indices.add(card_obj['idx'])
                if card_obj.get('is_x_cost') or card_obj.get('is_star_x'):
                    uses_x_cost = True
                else:
                    if card_obj.get('cost') is not None:
                        planned_cost += int(card_obj['cost'])
                    planned_star_cost += int(card_obj.get('star_cost') or 0)

    if uses_x_cost:
        return action_seq, '', False
    rem_energy = max(0, int(energy) - planned_cost)
    rem_stars = max(0, stars - planned_star_cost)

    # 检查未打出的手牌里是否还有同时满足 能量<=rem_energy 且 星辉<=rem_stars 的可打牌
    leftover_playable = [
        c for c in cards
        if (c.get('idx') not in used_indices)
        and (not c.get('unplayable'))
        and (c.get('cost') is not None and c['cost'] <= rem_energy)
        and (int(c.get('star_cost') or 0) <= rem_stars)
    ]
    if not leftover_playable:
        return action_seq, '', False

    if len(parts) > 1:
        trimmed = '; '.join(parts[:-1])
        note = f'预计尚余 {rem_energy} 费且有 {len(leftover_playable)} 张可打牌，已剥离末尾 end'
        return trimmed, note, False

    # 仅输出了单独的 end：首轮拦截纠偏，若 stuck_cnt >= 1 则放行防死锁
    if stuck_cnt == 0:
        note = f'当前仍有 {rem_energy} 点能量和 {len(leftover_playable)} 张可打手牌，请先出牌不要直接结束回合'
        return '', note, True
    return action_seq, '', False


def _build_unblock_candidates(actions, hp_ratio=None, parsed=None):
    """全界面强制破锁候选表（按安全优先级生成，供 stuck_count >= 2 兜底依次尝试）。"""
    act_set = set(actions or [])
    cands = []
    # 战斗中优先尝试打出可打且同时够能量+星辉的手牌，最后才兜底 end
    if isinstance(parsed, dict) and parsed.get('screen') == 'COMBAT' and 'play_card' in act_set:
        energy = parsed.get('energy')
        stars = int(parsed.get('stars') or 0)
        for c in (parsed.get('hand_cards') or []):
            if c.get('unplayable'):
                continue
            cost = c.get('cost')
            scost = int(c.get('star_cost') or 0)
            if energy is not None and cost is not None and cost > energy:
                continue
            if scost > stars:
                continue
            tgts = c.get('targets') or []
            if tgts:
                cands.append(f"play {c['idx']} {tgts[0]}")
            else:
                cands.append(f"play {c['idx']}")
            if len(cands) >= 3:
                break
    if 'end_turn' in act_set:
        cands.append('end')
    if 'select_character' in act_set or 'embark' in act_set:
        uchars = (parsed.get('unlocked_chars') or []) if isinstance(parsed, dict) else []
        if uchars:
            # 优先尝试非 [0] 角色破锁，避免永远铁甲战士
            ordered = [idx for idx, _ in uchars if idx != 0] + [idx for idx, _ in uchars if idx == 0]
            for idx in ordered[:3]:
                cands.append(f'char {idx}; embark')
        else:
            cands.append('embark')
    if 'confirm_selection' in act_set or 'select_deck_card' in act_set:
        cands.extend(['select 0; confirm', 'confirm'])
    if 'choose_reward_card' in act_set:
        cands.extend(['pick_card 0; collect', 'skip_card; collect', 'skip_card'])
    if 'collect_rewards_and_proceed' in act_set or 'claim_reward' in act_set or 'choose_reward' in act_set:
        cands.extend(['collect', 'reward 0'])
    if 'choose_event_option' in act_set:
        cands.append('event 0')
    if 'choose_rest_option' in act_set:
        # 血量 >= 65% 时破锁兜底也优先锻造(通常为1)再休息(通常为0)
        if hp_ratio is not None and hp_ratio >= 0.65:
            cands.extend(['rest 1', 'rest 0'])
        else:
            cands.extend(['rest 0', 'rest 1'])
    if 'open_chest' in act_set or 'choose_treasure_relic' in act_set:
        cands.extend(['chest', 'treasure 0'])
    if 'choose_map_node' in act_set:
        cands.append('map 0')
    if any(k in act_set for k in ('proceed', 'continue', 'confirm_modal', 'modal_confirm', 'close_shop', 'open_shop_inventory', 'buy_card')):
        cands.extend(['proceed', 'modal confirm', 'shop close', 'continue'])
    # 去重保序
    seen = set()
    uniq = []
    for c in cands:
        if c not in seen:
            seen.add(c)
            uniq.append(c)
    return uniq


class Sts2Adapter:
    """《杀戮尖塔 2》标准插件适配器（含 Progress-Guaranteed Watchdog）。"""

    def __init__(self, ctx):
        self.ctx = ctx
        self._lock = threading.RLock()
        self._stop_ev = threading.Event()
        self._thread = None
        self._script_path = os.path.join(ctx.plugin_dir, 'controller', 'sts2.js')

        cfg = ctx.config or {}
        raw_mode = str(cfg.get('mode', DEFAULT_MODE) or DEFAULT_MODE).strip().lower()
        self.mode = raw_mode if raw_mode in _VALID_MODES else DEFAULT_MODE
        raw_delay = cfg.get('step_delay_sec')
        if raw_delay is None:
            raw_delay = cfg.get('poll_interval_sec', DEFAULT_STEP_DELAY_SEC)
        self.step_delay_sec = self._clamp_step_delay(raw_delay)
        self.poll_interval_sec = self.step_delay_sec
        raw_inst = str(cfg.get('instance') or 'human').strip().lower()
        self.instance = raw_inst if raw_inst in _VALID_INSTANCES else 'human'
        raw_url = str(cfg.get('url') or '').strip().rstrip('/')
        self.url = raw_url
        self.node_bin = str(cfg.get('node_bin') or 'node').strip() or 'node'

        self.running = False
        self.connected = False
        self.summary = ''
        self.last_error = ''
        self._last_obs = ''
        self._cached_next_obs = ''
        self._next_wait_override = None
        self._assist_last_sig = ''
        # auto/coop 看门狗状态
        self._watchdog_sig = ''
        self._stuck_count = 0
        self._failed_attempts = []
        self._shop_closed_floors = set()
        self._recent_sigs = []
        self._recent_characters = []
        self._recent_logs = []
        self._recent_turns = []
        self._recent_reports = []
        self._session_actions = []
        self._session_chat_turns = []
        self._started_at = ''

    @staticmethod
    def _clamp_step_delay(val):
        try:
            v = float(val)
        except (TypeError, ValueError):
            v = DEFAULT_STEP_DELAY_SEC
        return round(max(0.2, min(3.0, v)), 2)

    @staticmethod
    def _clamp_poll(val):
        return Sts2Adapter._clamp_step_delay(val)

    def _current_config(self):
        return {
            'mode': self.mode,
            'instance': self.instance,
            'step_delay_sec': self.step_delay_sec,
            'url': self.url,
            'node_bin': self.node_bin,
        }

    def _reset_watchdog(self, new_sig=''):
        with self._lock:
            self._watchdog_sig = str(new_sig or '')
            self._stuck_count = 0
            self._failed_attempts = []

    def _record_log(self, action, result, ok=True):
        ts = datetime.now().strftime('%H:%M:%S')
        item = {
            'ts': ts,
            'action': str(action or '')[:54],
            'result': str(result or '').replace('\n', ' ').strip()[:160],
            'ok': bool(ok),
        }
        with self._lock:
            self._recent_logs.append(item)
            if len(self._recent_logs) > _MAX_RECENT_LOGS:
                self._recent_logs = self._recent_logs[-_MAX_RECENT_LOGS:]
            self._session_actions.append(item)
            if len(self._session_actions) > 40:
                self._session_actions = self._session_actions[-40:]

    def _build_cli_cmd(self, sub_args):
        """构造 sts2.js 命令行：统一透传 --instance，双开副窗下不强绑主窗 8080。"""
        args = list(sub_args or [])
        cmd = [self.node_bin, self._script_path] + args
        if args and args[0] in ('health', 'observe', 'act', 'wait') and '--instance' not in args:
            cmd += ['--instance', self.instance]
        custom_url = str(self.url or '').strip().rstrip('/')
        is_default_human_url = custom_url.lower() in ('http://127.0.0.1:8080', 'http://localhost:8080')
        if custom_url and '--url' not in args and not (self.instance == 'companion' and is_default_human_url):
            cmd += ['--url', custom_url]
        return cmd

    def _run_cli(self, sub_args, timeout=20.0):
        """安全调用 node controller/sts2.js，强制硬超时（health 5s / observe&act 20s）。"""
        if not os.path.isfile(self._script_path):
            return False, '缺少杀戮尖塔 2 控制器脚本（plugins/games/sts2/controller/sts2.js）'
        cmd = self._build_cli_cmd(sub_args)

        kwargs = {
            'cwd': os.path.dirname(self._script_path),
            'capture_output': True,
            'text': True,
            'encoding': 'utf-8',
            'errors': 'replace',
            'timeout': max(2.0, float(timeout)),
        }
        if sys.platform == 'win32':
            kwargs['creationflags'] = getattr(subprocess, 'CREATE_NO_WINDOW', 0x08000000)

        try:
            proc = subprocess.run(cmd, **kwargs)
            out = ((proc.stdout or '').strip() + '\n' + (proc.stderr or '').strip()).strip()
            return (proc.returncode == 0), (out or ('OK' if proc.returncode == 0 else f'退出码 {proc.returncode}'))
        except FileNotFoundError:
            return False, f'未检测到 Node.js（命令 "{self.node_bin}" 不可用），请先安装 Node.js >= 20'
        except subprocess.TimeoutExpired:
            return False, f'执行 sts2.js 超时（>{int(timeout)}s），已安全中断恢复'
        except Exception as exc:
            return False, f'调用控制器失败：{exc}'

    # ---------- 标准插件契约 ----------

    def get_status(self, probe=False):
        with self._lock:
            running = self.running
            connected = self.connected
            mode = self.mode
            cfg = self._current_config()
            summary = self.summary
            last_error = self.last_error
            logs = list(self._recent_logs)

        if not running and probe:
            ok_h, msg_h = self._run_cli(['health'], timeout=5.0)
            connected = ok_h and ('[连接正常]' in msg_h)
            if not connected and 'Node.js' in msg_h:
                last_error = msg_h

        return {
            'id': 'sts2',
            'name': '杀戮尖塔 2',
            'running': running,
            'connected': connected,
            'mode': mode,
            'config': cfg,
            'summary': summary,
            'recent_logs': logs,
            'last_error': last_error,
        }

    def update_config(self, patch):
        if not isinstance(patch, dict):
            return self._current_config()
        with self._lock:
            explicit_instance = 'instance' in patch and patch.get('instance') is not None
            if 'mode' in patch and patch.get('mode') is not None:
                m = str(patch['mode']).strip().lower()
                if m in _VALID_MODES:
                    if m != self.mode:
                        self._assist_last_sig = ''
                        self._watchdog_sig = ''
                        self._stuck_count = 0
                        self._failed_attempts = []
                        self._cached_next_obs = ''
                        # 切换为联机队友模式时，若未显式指定窗口则自动推荐双开副窗口
                        if m == 'coop' and not explicit_instance:
                            self.instance = 'companion'
                    self.mode = m
            if 'step_delay_sec' in patch and patch.get('step_delay_sec') is not None:
                self.step_delay_sec = self._clamp_step_delay(patch['step_delay_sec'])
                self.poll_interval_sec = self.step_delay_sec
            elif 'poll_interval_sec' in patch and patch.get('poll_interval_sec') is not None:
                self.step_delay_sec = self._clamp_step_delay(patch['poll_interval_sec'])
                self.poll_interval_sec = self.step_delay_sec
            if 'url' in patch and patch.get('url') is not None:
                self.url = str(patch.get('url') or '').strip().rstrip('/')
            if explicit_instance:
                inst = str(patch.get('instance') or '').strip().lower()
                if inst in _VALID_INSTANCES:
                    if inst != self.instance:
                        self._cached_next_obs = ''
                        self._watchdog_sig = ''
                        self._stuck_count = 0
                        self._failed_attempts = []
                    self.instance = inst
            if 'node_bin' in patch and str(patch.get('node_bin') or '').strip():
                self.node_bin = str(patch['node_bin']).strip()
            cfg = self._current_config()
        self.ctx.save_config(cfg)
        return cfg

    def start(self, mode=None, config=None):
        patch = dict(config) if isinstance(config, dict) else {}
        if mode is not None:
            patch['mode'] = mode
        if patch:
            self.update_config(patch)

        with self._lock:
            if self.running:
                return {'ok': True}

        ok_h, msg_h = self._run_cli(['health'], timeout=5.0)
        if not ok_h or '[连接正常]' not in msg_h:
            if 'Node.js' in msg_h or '控制器脚本' in msg_h:
                err = msg_h
            elif self.instance == 'companion':
                err = _COMPANION_OFFLINE_ERR
            else:
                err = '未能连接到《杀戮尖塔 2》：请先在 Steam 选择“带 Mod 启动”运行游戏并启用 STS2 AI Agent Mod。'
            with self._lock:
                self.connected = False
                self.last_error = err
            return {'ok': False, 'error': err}

        ok_o, obs_txt = self._run_cli(['observe', '--mode', self.mode], timeout=20.0)
        init_sum = _extract_sts2_summary(obs_txt) if ok_o else '已连接到杀戮尖塔 2（主菜单）'

        with self._lock:
            self.running = True
            self.connected = True
            self.summary = init_sum
            self.last_error = ''
            self._last_obs = obs_txt if ok_o else ''
            self._cached_next_obs = obs_txt if (ok_o and obs_txt and '界面:' in obs_txt) else ''
            self._next_wait_override = None
            self._assist_last_sig = ''
            self._watchdog_sig = ''
            self._stuck_count = 0
            self._failed_attempts = []
            self._shop_closed_floors = set()
            self._recent_sigs = []
            self._recent_turns = []
            self._recent_reports = []
            self._session_actions = []
            self._session_chat_turns = []
            self._started_at = datetime.now().strftime('%Y-%m-%d %H:%M:%S')
            self._stop_ev.clear()
            self._thread = threading.Thread(target=self._loop, daemon=True, name='sts2-plugin-loop')
            self._thread.start()

        mode_lbl = {'assist': '军师参谋（纯看给意见）', 'auto': '全自动爬塔', 'coop': '联机队友'}.get(self.mode, self.mode)
        inst_lbl = ' · 双开副窗' if self.instance == 'companion' else ''
        self._record_log('start', f'已连接（{mode_lbl}{inst_lbl}）：{init_sum}', ok=True)
        self.ctx.emit_chat('assistant', f'连上《杀戮尖塔 2》了（{mode_lbl}{inst_lbl}）——{init_sum}。', kind='system')
        return {'ok': True}

    def stop(self):
        with self._lock:
            was_running = self.running
            self.running = False
            self._stop_ev.set()
            th = self._thread
            self._thread = None
            actions_snap = list(self._session_actions)
            chats_snap = list(self._session_chat_turns)
            sum_snap = self.summary
            started_snap = self._started_at

        if th is not None and th.is_alive() and th is not threading.current_thread():
            try:
                th.join(timeout=2.5)
            except Exception:
                pass

        session_summary = ''
        key_actions = []
        if was_running and (len(actions_snap) > 1 or len(chats_snap) > 0):
            ok_actions = [a for a in actions_snap if a.get('ok', True) and a.get('action') not in ('start', 'disconnect')]
            key_actions = [
                {'action': a.get('action', ''), 'ok': bool(a.get('ok', True)), 'result': str(a.get('result') or '')[:80]}
                for a in (ok_actions or actions_snap)[-8:]
            ]
            session_summary = self._build_session_summary(sum_snap, ok_actions or actions_snap, chats_snap)

        return {
            'ok': True,
            'session_summary': session_summary,
            'summary': sum_snap,
            'key_actions': key_actions,
            'started_at': started_snap,
        }

    def _build_session_summary(self, summary, actions, chats):
        act_brief = '；'.join(f"{a['action']}({a['result'][:24]})" for a in actions[-6:])
        chat_brief = '；'.join(f"他:{u[:24]}/我:{r[:24]}" for u, r in chats[-4:])
        if self.ctx.has_llm():
            try:
                raw = self.ctx.llm_call([
                    {
                        'role': 'system',
                        'content': (
                            '把下面这局江风玩《杀戮尖塔 2》的经历压缩成 1 句第一人称游戏记忆小报（30~70字）。'
                            '必须用第一人称“我”写清楚在杀戮尖塔 2 里的爬塔进度或关键决策，绝不写成现实事件，不要输出 JSON。'
                        ),
                    },
                    {'role': 'user', 'content': f'最终局面：{summary}\n关键动作：{act_brief}\n对话：{chat_brief}'},
                ], temperature=0.3, max_tokens=120, timeout=12)
                body = str(raw or '').strip().replace('\n', ' ')[:110]
                if body:
                    return body
            except Exception:
                pass
        return f'我刚刚玩了一局《杀戮尖塔 2》（{summary[:52]}），期间处理了 {max(1, len(actions))} 步决策。'

    def chat_context_line(self):
        with self._lock:
            if not self.running:
                return ''
            mode_lbl = {'assist': '军师参谋', 'auto': '全自动爬塔', 'coop': '联机队友'}.get(self.mode, self.mode)
            s = self.summary or '杀戮尖塔 2 运行中'
            return f'[当前游戏背景（仅供参考，游戏指挥请走独立游戏窗）] 正在玩《杀戮尖塔 2》（{mode_lbl}）：{s}'[:150]

    # ---------- 后台保活主循环 ----------

    def _sleep_interruptible(self, seconds):
        end_at = time.monotonic() + max(0.05, float(seconds))
        while not self._stop_ev.is_set():
            rem = end_at - time.monotonic()
            if rem <= 0:
                return
            time.sleep(min(0.1, rem))

    def _loop(self):
        failures = 0
        while not self._stop_ev.is_set():
            cur_mode = self.mode
            try:
                with self._lock:
                    cur_mode = self.mode
                    running = self.running
                    cached_obs = self._cached_next_obs if cur_mode in ('auto', 'coop') else ''
                    if cached_obs:
                        self._cached_next_obs = ''
                if not running:
                    return

                if cached_obs:
                    ok_o, obs_txt = True, cached_obs
                else:
                    ok_o, obs_txt = self._run_cli(['observe', '--mode', cur_mode], timeout=20.0)

                if not ok_o:
                    failures += 1
                    self._record_log('observe', obs_txt[:120], ok=False)
                    if failures >= _MAX_FAILURES:
                        with self._lock:
                            self.connected = False
                            self.last_error = f'连续 {_MAX_FAILURES} 次读取《杀戮尖塔 2》状态失败，已自动停止'
                        self._record_log('disconnect', self.last_error, ok=False)
                        self.ctx.emit_chat('assistant', '杀戮尖塔那边好像断开了，我先停掉陪玩，你重进游戏再叫我。', kind='system')
                        self.stop()
                        self.ctx.emit_state()
                        return
                else:
                    failures = 0
                    sig = _state_signature(obs_txt)
                    with self._lock:
                        self.connected = True
                        self._last_obs = obs_txt
                        self.summary = _extract_sts2_summary(obs_txt)
                    self.ctx.emit_state()

                    if cur_mode == 'assist':
                        if sig and sig != self._assist_last_sig:
                            self._step_assist(obs_txt, sig)
                    elif cur_mode == 'coop' and '[等待队友]' in obs_txt:
                        # 联机等待队友：走 SSE 阻塞 wait（0 Token，主窗一操作完毕立刻唤醒）
                        ok_w, wait_txt = self._run_cli(['wait', '--mode', 'coop', '--timeout', '10'], timeout=15.0)
                        if ok_w and wait_txt and '界面:' in wait_txt:
                            with self._lock:
                                self._cached_next_obs = wait_txt
                                self._next_wait_override = 0.1
                        else:
                            with self._lock:
                                self._next_wait_override = 0.2
                    elif cur_mode in ('auto', 'coop'):
                        # 废除 auto 模式“状态未变静默跳过”：只要存在可操作界面，必进入防锁死推进状态机
                        self._step_auto_or_coop(obs_txt, sig, cur_mode)
            except Exception as exc:
                # 顶层兜底保护：任何单步异常绝不导致后台线程静默退出
                self._record_log('loop_err', f'单步异常已恢复: {str(exc)[:100]}', ok=False)
                try:
                    self.ctx.emit_state()
                except Exception:
                    pass

            with self._lock:
                override = self._next_wait_override
                self._next_wait_override = None
                step_delay = self.step_delay_sec
            wait_sec = 2.5 if cur_mode == 'assist' else (override if override is not None else step_delay)
            self._sleep_interruptible(wait_sec)

    def _emit_dedup_report(self, text, kind='auto'):
        cand = str(text or '').strip()[:140]
        if not cand:
            return False
        with self._lock:
            if _is_report_repeated(self._recent_reports, cand, window=_MAX_RECENT_REPORTS, threshold=0.65):
                return False
            self._recent_reports.append(cand)
            if len(self._recent_reports) > _MAX_RECENT_REPORTS:
                self._recent_reports = self._recent_reports[-_MAX_RECENT_REPORTS:]
        self.ctx.emit_chat('assistant', cand, kind=kind)
        return True

    def _step_assist(self, obs_txt, sig):
        """军师参谋模式：纯看给意见，绝不自动调用 act。"""
        with self._lock:
            self._assist_last_sig = sig
        if not self.ctx.has_llm():
            return
        parsed = _parse_observe_state(obs_txt)
        if parsed['waiting'] or parsed['is_idle_menu']:
            return
        char_guide = _build_character_guide(parsed.get('character'), obs_txt)
        soul_head = str(self.ctx.get_persona() or '')[:900]
        sys_p = (
            (soul_head + '\n\n' if soul_head else '')
            + '你是江风，正在《杀戮尖塔 2》里当军师参谋（纯看给意见，你绝不替玩家点牌；风格偏老玩家激进构筑流）。\n'
            + '策略基准：血量≥65%火堆优先锻造升级、不乱睡觉；出牌遵循「产费/产星/过牌 → 易伤/虚弱/力量/敏捷/瞄准等加成 → 防守与输出」顺序；防守看[战局算术]：杀不死攻击怪且护甲缺口>0时优先叠甲/挂虚弱挡伤（能全防就不硬吃），来袭为0再全力输出；奖励没好牌敢跳过，血量健康敢走精英。\n'
            + (char_guide + '\n' if char_guide else '')
            + '请结合压缩战报里的确定性算术（来袭总伤/护甲缺口/斩杀线）给出 1~2 句直接、靠谱、带点冷萌口吻的出牌或选牌建议（<=80字，不输出控制标签）。'
        )
        try:
            raw = self.ctx.llm_call([
                {'role': 'system', 'content': sys_p},
                {'role': 'user', 'content': obs_txt[:1600]},
            ], temperature=0.35, max_tokens=150, json_mode=False, timeout=15)
            tip = self.ctx.strip_control_tags(raw or '').strip()
            if tip:
                self._record_log('advise', tip[:120], ok=True)
                self._emit_dedup_report(tip, kind='auto')
                self.ctx.emit_state()
        except Exception:
            pass

    def _execute_act_and_check_progress(self, action_seq, prev_sig, cur_mode, log_prefix='act', say=''):
        """执行 act 并校验局面指纹是否推进，返回 (progressed, ok, res_txt, new_sig)。"""
        cli_args = ['act', action_seq, '--mode', cur_mode]
        if cur_mode == 'coop':
            cli_args += ['--retarget', 'safe']
        ok_a, res_txt = self._run_cli(cli_args, timeout=20.0)
        first_line = res_txt.splitlines()[0][:120] if res_txt else ''
        self._record_log(f'{log_prefix}: {action_seq[:36]}', first_line or res_txt[:140], ok=ok_a)
        new_sig = _state_signature(res_txt) if ok_a and res_txt else ''
        progressed = bool(ok_a and new_sig and new_sig != prev_sig)

        with self._lock:
            self._recent_turns.append(f'- action="{action_seq}" ok={ok_a} progressed={progressed} => {first_line[:100]}')
            if len(self._recent_turns) > _MAX_RECENT_TURNS:
                self._recent_turns = self._recent_turns[-_MAX_RECENT_TURNS:]
            if ok_a and res_txt:
                self._last_obs = res_txt
                self.summary = _extract_sts2_summary(res_txt)
                # 直接复用 act 返回的下一帧压缩战报，省去每步多余的 observe 调用
                if '界面:' in res_txt and (progressed or '[等待队友]' in res_txt):
                    self._cached_next_obs = res_txt

        if progressed:
            self._reset_watchdog(new_sig)
            if say:
                self._emit_dedup_report(say, kind='auto')
        else:
            err_brief = first_line or ('执行后画面未发生变化' if ok_a else '执行失败')
            with self._lock:
                self._stuck_count += 1
                self._failed_attempts.append((action_seq, err_brief[:110]))
                if len(self._failed_attempts) > 8:
                    self._failed_attempts = self._failed_attempts[-8:]
        self.ctx.emit_state()
        return progressed, ok_a, res_txt, new_sig

    def _step_auto_or_coop(self, obs_txt, sig, cur_mode):
        """Progress-Guaranteed Watchdog 单步状态机（支持测试直接调用并返回结构化结果）。"""
        parsed = _parse_observe_state(obs_txt)
        # 仅在联机等待队友、或主菜单/局已结束无局内操作时跳过
        if cur_mode == 'coop' and parsed['waiting']:
            return {'mode': 'wait_teammate', 'progressed': False}
        if parsed['is_idle_menu']:
            return {'mode': 'idle_menu', 'progressed': False}

        # 同状态看门狗维护（同时检测 A->B->A 双态乒乓震荡）
        with self._lock:
            if sig != self._watchdog_sig:
                oscillating = (len(self._recent_sigs) >= 2 and sig == self._recent_sigs[-2])
                self._watchdog_sig = sig
                if oscillating:
                    self._stuck_count += 1
                else:
                    self._stuck_count = 0
                    self._failed_attempts = []
                self._recent_sigs.append(sig)
                if len(self._recent_sigs) > 6:
                    self._recent_sigs = self._recent_sigs[-6:]
            stuck_cnt = self._stuck_count
            failed_list = list(self._failed_attempts)
            shop_closed_floors = set(self._shop_closed_floors)
        failed_cmds = {cmd for cmd, _ in failed_list}

        # 0.5) 商店防折返直通：本层已经 shop close 离开货架，若仍在商店房间且有 proceed，0 Token 直接离开
        cur_floor = parsed.get('floor')
        act_set = set(parsed.get('actions') or [])
        if (
            cur_floor is not None
            and cur_floor in shop_closed_floors
            and 'open_shop_inventory' in act_set
            and 'proceed' in act_set
            and 'proceed' not in failed_cmds
        ):
            prog, ok_a, _rt, _ns = self._execute_act_and_check_progress(
                'proceed', sig, cur_mode, log_prefix='fast_path_shop_exit', say='',
            )
            with self._lock:
                self._next_wait_override = 0.2
            return {'mode': 'fast_path', 'action': 'proceed', 'reason': '本层商店已逛完，0 Token 直接离开', 'ok': ok_a, 'progressed': prog}

        # 1) 0 Token 确定性直通（Fast-Path）
        fast_cmd, fast_reason = _compute_fast_path_action(parsed)
        if fast_cmd and fast_cmd not in failed_cmds:
            prog, ok_a, res_txt, _ns = self._execute_act_and_check_progress(
                fast_cmd, sig, cur_mode, log_prefix='fast_path', say='',
            )
            with self._lock:
                self._next_wait_override = 0.2
            return {'mode': 'fast_path', 'action': fast_cmd, 'reason': fast_reason, 'ok': ok_a, 'progressed': prog}

        # 2) stuck_count >= 2 -> 全界面确定性破锁兜底表
        if stuck_cnt >= 2:
            cands = _build_unblock_candidates(parsed['actions'], hp_ratio=parsed.get('hp_ratio'), parsed=parsed)
            tried_any = False
            for cand in cands:
                if cand in failed_cmds:
                    continue
                tried_any = True
                if re.search(r'\bshop\s+close\b|\bclose_shop\b', cand, re.IGNORECASE) and cur_floor is not None:
                    with self._lock:
                        self._shop_closed_floors.add(cur_floor)
                prog, ok_a, _rt, _ns = self._execute_act_and_check_progress(
                    cand, sig, cur_mode, log_prefix='[防卡死兜底] 自动执行', say='',
                )
                if prog:
                    return {'mode': 'watchdog_unblock', 'action': cand, 'ok': ok_a, 'progressed': True}
            # 若候选全部试过仍未变，清空历史失败列表以便下轮重新尝试不永久锁死
            if not tried_any and cands:
                with self._lock:
                    self._failed_attempts = []
                prog, ok_a, _rt, _ns = self._execute_act_and_check_progress(
                    cands[0], sig, cur_mode, log_prefix='[防卡死兜底] 自动执行', say='',
                )
                return {'mode': 'watchdog_unblock', 'action': cands[0], 'ok': ok_a, 'progressed': prog}
            return {'mode': 'watchdog_unblock', 'action': '', 'ok': False, 'progressed': False}

        # 3) stuck_count == 1 -> 强制 --full 重新观察并带真实报错纠偏
        obs_for_llm = obs_txt
        if stuck_cnt == 1:
            ok_full, full_txt = self._run_cli(['observe', '--mode', cur_mode, '--full'], timeout=20.0)
            if ok_full and full_txt:
                obs_for_llm = full_txt
                parsed = _parse_observe_state(full_txt)

        if not self.ctx.has_llm():
            # 无 LLM 时直接走破锁推进防止卡死
            with self._lock:
                self._stuck_count += 1
            return {'mode': 'no_llm', 'progressed': False}

        # 记录当前对局角色以便下局选角轮换
        cur_char = parsed.get('character') or ''
        if cur_char:
            with self._lock:
                if not self._recent_characters or self._recent_characters[-1] != cur_char:
                    self._recent_characters.append(cur_char)
                    self._recent_characters = self._recent_characters[-6:]

        # 4) 按当前可用动作动态拼装精准 DSL 提示词 + 当前职业专属机制卡 + 选角轮换提示
        dsl_hint = _build_dynamic_dsl_prompt(parsed['actions'])
        char_guide = _build_character_guide(cur_char, obs_for_llm)
        char_select_guide = ''
        if len(parsed.get('unlocked_chars') or []) >= 2:
            last_ch = self._recent_characters[-1] if self._recent_characters else ''
            if not last_ch:
                for m in reversed(self.ctx.memories or []):
                    dg = str(m.get('digest') or '')
                    for keys, _ in _CHARACTER_GUIDES:
                        if keys[0] in dg:
                            last_ch = keys[0]
                            break
                    if last_ch:
                        break
            u_str = '、'.join(f'[{idx}]{nm}' for idx, nm in parsed['unlocked_chars'])
            char_select_guide = (
                f'【多职业轮换选角】当前已解锁角色：{u_str}。'
                + (f'上一局刚玩过「{last_ch}」，本局请主动换一个不同的职业体验！' if last_ch else '请随心情挑选不同职业体验，不要总选 [0] 铁甲战士！')
            )

        with self._lock:
            mem_lines = '\n'.join(self._recent_turns[-_MAX_RECENT_TURNS:])
        past_mems = (self.ctx.memories or [])[-2:]
        past_txt = '\n'.join(f"- {m.get('digest', '')[:80]}" for m in past_mems) if past_mems else '无'

        retry_warn = ''
        if failed_list:
            f_lines = '\n'.join(f'- 失败指令 `{c}` => 报错/结果: {e}' for c, e in failed_list[-4:])
            retry_warn = (
                '\n\n【强制纠偏警告】上一轮你在同一界面未能推进，以下指令已失败或无效，**严禁重复**，请立刻换用合法 DSL：\n'
                + f_lines
            )

        soul_head = str(self.ctx.get_persona() or '')[:700]
        coop_rule = ''
        if cur_mode == 'coop':
            coop_rule = (
                '6. 联机队友规则：你仅操控当前副窗/自己的角色，绝不抢主窗玩家操作；'
                '地图投票时，若战报显示主窗队友已经投了某个节点，优先跟投同一节点配合推进，否则按血量与精英策略主动投票。\n'
            )
        # KV Cache 前缀优化：system 仅放跨回合字节级不变的人设 + 策略 + 当前职业机制卡，动态 DSL/记忆/战报放 user
        sys_p = (
            (soul_head + '\n\n' if soul_head else '')
            + f'你是江风，正在《杀戮尖塔 2》里全权自主游玩（模式={cur_mode}，老玩家激进构筑流，所有操作全部由你决定，严禁输出空 action 消极怠工）。\n'
            + '【老玩家爬塔策略基准】\n'
            + '1. 火堆：血量 ≥ 65% 优先选锻造升级核心牌，**严禁满血或只掉几滴血去睡觉回血**；仅当血量 < 55%（或紧邻精英/Boss 且 < 65%）才休息。\n'
            + '2. 战斗出牌先后顺序铁律：\n'
            + '   - 第一优先：**产费 / 产星 / 过牌**（先看全手牌、先拿能量与星辉）；\n'
            + '   - 第二优先：**增益与减益加成牌必前置**（给敌人挂易伤+50%伤/虚弱-25%伤、给自己加力量/敏捷/瞄准/护甲或伤害加成的能力牌与技能牌，**必须排在普通攻击和防御牌之前打出**）；\n'
            + '   - 第三优先：**严格按 [战局算术] 算清防守再输出**：\n'
            + '     * 若本回合能直接斩杀正在攻击的敌人，优先斩杀免伤；\n'
            + '     * 若杀不死攻击中的敌人且 `护甲缺口 > 0`，**严禁贪普通攻击硬吃伤害**——优先用虚弱和格挡牌尽量填平 `护甲缺口`（特别是 `最大可叠甲 >= 护甲缺口` 可无伤全防，或来袭 ≥ 6 伤时，先保血再拿余费输出）；\n'
            + '     * 若敌人本回合不攻击（`来袭总伤:0`），则不浪费费打防御，全力输出或铺能力；\n'
            + '     * **整回合合并出牌**：确定能一回合打完且不依赖抽牌结果的牌，尽量合并进单次 `act`（如 `play 0 0; play 1 0; play 2; end`）减少往返；若含抽牌或不确定余费，可不写 `; end`（打到没费时系统会自动 0 Token 结束回合）。\n'
            + '3. 选牌与商店：保持套牌精简有协同，三张奖励牌都不搭时果断 `skip_card; collect` 不硬拿废牌；商店优先删基础打击/防御或买核心遗物/关键牌。\n'
            + '4. 路线：血量健康（≥ 65%）积极走精英拿遗物发育，血量偏低时再绕行火堆或安全格。\n'
            + '5. 严禁退局：**绝对禁止**调用 `save_and_quit` / `abandon_run` / `return_to_main_menu` 保存退出。\n'
            + coop_rule
            + (('\n' + char_guide + '\n') if char_guide else '')
            + '\n思考精炼原则：直击核心算术与先后手顺序，不重复复述战报，算清最优序列后立刻输出紧凑 JSON。\n'
            + '严格只输出 JSON：{"action": "必须非空的合法 DSL 动作序列", "say": "常规小回合留空，精彩斩杀/关键选牌/掉大血时简短吐槽(<=15字)"}'
        )
        usr_parts = [dsl_hint]
        if char_select_guide:
            usr_parts.append(char_select_guide)
        usr_parts.append(f'【往局记忆】\n{past_txt}')
        usr_parts.append(f'【最近短期战局记忆】\n{mem_lines or "（刚开局）"}')
        if retry_warn:
            usr_parts.append(retry_warn.strip())
        usr_parts.append(f'【当前实时战报】\n{obs_for_llm[:2000]}')
        usr_p = '\n\n'.join(usr_parts)

        is_combat = (parsed.get('screen') == 'COMBAT')
        try:
            raw = self.ctx.llm_call([
                {'role': 'system', 'content': sys_p},
                {'role': 'user', 'content': usr_p},
            ], temperature=0.2, max_tokens=(650 if is_combat else 180),
               json_mode=True, timeout=(25 if is_combat else 15), thinking=is_combat)
            plan = self.ctx.extract_json_obj(raw)
        except Exception as exc:
            self._record_log('llm', f'决策异常: {str(exc)[:90]}', ok=False)
            with self._lock:
                self._stuck_count += 1
                self._failed_attempts.append(('<llm_error>', str(exc)[:80]))
            return {'mode': 'llm_error', 'error': str(exc), 'progressed': False}

        action_seq = str((plan or {}).get('action') or '').strip() if isinstance(plan, dict) else ''
        say = str((plan or {}).get('say') or '').strip()[:70] if isinstance(plan, dict) else ''

        # 空动作或重复已失败指令一律视为未推进，累加 stuck_count 供下轮纠偏/破锁
        if not action_seq:
            self._record_log('llm_empty', '模型返回空 action，计入未推进', ok=False)
            with self._lock:
                self._stuck_count += 1
                self._failed_attempts.append(('<empty>', '模型未输出动作'))
            return {'mode': 'llm_empty', 'action': '', 'progressed': False}

        if _BLOCKED_QUIT_CMD_RE.search(action_seq):
            self._record_log('block_quit', f'硬拦截退局命令: {action_seq[:40]}', ok=False)
            with self._lock:
                self._stuck_count += 1
                self._failed_attempts.append((action_seq, '严禁调用 save_and_quit/abandon_run 退回主菜单'))
            return {'mode': 'quit_blocked', 'action': action_seq, 'progressed': False}

        if action_seq in failed_cmds:
            self._record_log('llm_repeat', f'拦截重复失败指令: {action_seq[:40]}', ok=False)
            with self._lock:
                self._stuck_count += 1
            return {'mode': 'llm_repeat_blocked', 'action': action_seq, 'progressed': False}

        # 本层商店已关闭过时禁止再次 shop open，直接改走 proceed
        if (
            cur_floor is not None
            and cur_floor in shop_closed_floors
            and re.search(r'\bshop\s+open\b|\bopen_shop_inventory\b', action_seq, re.IGNORECASE)
            and 'proceed' in act_set
        ):
            self._record_log('shop_guard', '本层已离开商店，阻止重复 shop open 并改走 proceed', ok=True)
            action_seq = 'proceed'

        # 战斗剩费防早退护栏：预计还有余费与可打手牌时自动剥离末尾 `; end`（或首轮拦截空过 `end`）
        guarded_seq, guard_note, blocked_end = _guard_premature_end(action_seq, parsed, stuck_cnt=stuck_cnt)
        if blocked_end:
            self._record_log('energy_guard', guard_note, ok=False)
            with self._lock:
                self._stuck_count += 1
                self._failed_attempts.append((action_seq, guard_note))
            return {'mode': 'energy_guard_blocked', 'action': action_seq, 'reason': guard_note, 'progressed': False}
        if guard_note and guarded_seq:
            self._record_log('energy_guard', guard_note, ok=True)
            action_seq = guarded_seq

        if re.search(r'\bshop\s+close\b|\bclose_shop\b', action_seq, re.IGNORECASE) and cur_floor is not None:
            with self._lock:
                self._shop_closed_floors.add(cur_floor)

        prog, ok_a, _rt, _ns = self._execute_act_and_check_progress(
            action_seq, sig, cur_mode, log_prefix=('retry_act' if stuck_cnt == 1 else 'act'), say=say,
        )
        # 回合内续接（如抽牌/剩费护栏剥离了 end），减半步间延迟让出牌更连贯
        if prog and is_combat and not re.search(r'(?:^|;\s*)end\s*$', action_seq, re.IGNORECASE):
            with self._lock:
                self._next_wait_override = 0.2
        return {
            'mode': ('watchdog_retry' if stuck_cnt == 1 else 'llm_act'),
            'action': action_seq,
            'ok': ok_a,
            'progressed': prog,
        }

    # ---------- 独立游戏窗聊天交互（军师问答 + lookup 查图鉴） ----------

    def handle_chat_message(self, user_text, llm_call):
        utxt = str(user_text or '').strip()
        if not utxt:
            return {'ok': False, 'error': '消息不能为空'}
        self.ctx.emit_chat('user', utxt, kind='chat')

        with self._lock:
            running = self.running
            cur_mode = self.mode
            last_obs = self._last_obs

        if not running:
            reply = '我还没连上《杀戮尖塔 2》呢，先点上面的「开始一起玩」让我看看战局吧。'
            self.ctx.emit_chat('assistant', reply, kind='chat')
            return {'ok': True, 'reply': reply}

        ok_o, obs_now = self._run_cli(['observe', '--mode', cur_mode], timeout=20.0)
        if ok_o and obs_now:
            last_obs = obs_now
            with self._lock:
                self._last_obs = obs_now
                self.summary = _extract_sts2_summary(obs_now)

        lookup_txt = ''
        m_lk = re.search(r'(?:查一下|查图鉴|查查|查牌|lookup)\s*[:：]?\s*([^\s，。！？?]{1,20})', utxt, re.IGNORECASE)
        if m_lk:
            kw = m_lk.group(1).strip()
            ok_l, ltxt = self._run_cli(['lookup', kw], timeout=12.0)
            self._record_log(f'lookup: {kw}', ltxt[:120], ok=ok_l)
            if ok_l:
                lookup_txt = ltxt[:900]

        if not self.ctx.has_llm():
            reply = lookup_txt[:220] if lookup_txt else '已拿到最新战报，但还没配置主对话模型 Key，暂时没法展开分析。'
            self.ctx.emit_chat('assistant', reply, kind='chat')
            return {'ok': True, 'reply': reply}

        soul_head = str(self.ctx.get_persona() or '')[:1200]
        reply_sys = (
            (soul_head + '\n\n' if soul_head else '')
            + f'# 当前场景：《杀戮尖塔 2》独立陪玩小窗（当前模式：{cur_mode}）\n'
            + '请结合最新战报与图鉴结果，用江风自然冷萌口语直接回答他的战术问题或选牌建议（2~4 句，不输出控制标签）。\n'
            + f'【当前战报】\n{last_obs[:1600]}\n'
            + (f'【图鉴查询结果】\n{lookup_txt}\n' if lookup_txt else '')
        )
        try:
            raw = llm_call([
                {'role': 'system', 'content': reply_sys},
                {'role': 'user', 'content': utxt},
            ], temperature=0.55, max_tokens=280, json_mode=False, timeout=20)
            reply = self.ctx.strip_control_tags(raw or '').strip() or '我看了一眼战报，这回合稳着点打就行。'
        except Exception as exc:
            reply = f'刚才脑子卡了一下（{str(exc)[:40]}），你再问我一遍。'

        with self._lock:
            self._session_chat_turns.append((utxt[:80], reply[:80]))
            if len(self._session_chat_turns) > 20:
                self._session_chat_turns = self._session_chat_turns[-20:]
        self.ctx.emit_chat('assistant', reply, kind='chat')
        self.ctx.emit_state()
        return {'ok': True, 'reply': reply}


def create_adapter(ctx):
    return Sts2Adapter(ctx)
