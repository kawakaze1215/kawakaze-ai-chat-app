"""搜索触发检测：模型判定版。

两层闸门：
1. 零成本正则闸（粗筛）：话里没有任何专名候选词 → 直接不判，
   连模型调用都省掉。
2. 模型判定（精判）：把话+本地知识命中情况交给 chat 模型，
   返回 {"need_search": bool, "query": str, "reason": str}。

判定标准写在 JUDGE_PROMPT（固定前缀，吃缓存命中价，约免费）。
"""
import re

from . import io_util

# ---- 第一道闸：粗筛 ----
# 话里必须出现"话题候选"才值得判：≥2 连续汉字/字母数字词
# 纯寒暄（好累/吃饭/晚安类）直接跳过（修正字符集误用：用词组交替匹配替代 [...] 单字池）
_TRIVIAL_RE = re.compile(
    r'^(?:[\s，。！？,.!?~嗯哦唔啊呢吧哈嘿呀诶欸呵呵的了呀]+'
    r'|(?:好累|累了|吃饭|睡觉|晚安|早安|想你|爱你|抱抱|开心|难过|烦死了|无聊'
    r'|在吗|我在|睡醒|起来了|打了|打完了|赢了|输了|没'
    r'|今天|明天|昨天|上午|下午|晚上|早上|现在|刚才|一会儿|等会儿'
    r'|是|去|来|干什么|怎么样|咋样|吗|吧|呢|啊))+$'
)


_TOPIC_SEG_RE = re.compile(r'[a-zA-Z0-9_]+|[\u4e00-\u9fff]+')


def _parse_bool(val):
    """严格布尔解析：修复 "false"/"0"/"no" 被 bool() 误判为 True（#93）。"""
    if isinstance(val, bool):
        return val
    if isinstance(val, (int, float)):
        return bool(val)
    return str(val or '').strip().lower() in ('true', '1', 'yes')


def _has_topic_words(text):
    """话里是否有值得判定的词：英文/数字 ≥2，或汉字段 ≥2 且非纯寒暄。"""
    if _TRIVIAL_RE.match(text.strip()):
        return False
    for seg in _TOPIC_SEG_RE.findall(text):
        if len(seg) >= 2:
            return True
    return False


# ---- 第二道闸：模型判定（联合路由：联网搜索 + 隐含回忆补查） ----
JUDGE_PROMPT = '''你是对话前置路由判定器。同时判断两件事：
1) 这句话是否需要联网搜索（need_search）；
2) 这句话是否隐含回忆往事、追问以前聊过的细节/原话、或查询历史时间段旧账的意图（need_memory_lookup）。

一、need_search 判定标准：
需要搜索（need_search=true）：
1. 提到具体的游戏、软件、作品、产品、人物、事件等专名，且属于"新事物/近期动态"——新版本、新干员、新发售、更新、削弱、活动、赛事、价格等
2. 问"现在/最新/这版本怎么样了"这类时效性问题
3. 他说的事实与本地已有知识明显矛盾（本地知识可能过期）
4. 问某个具体游戏角色/干员/单位的强度、玩法、评价、上不上——即使话里带"你觉得"，这类问题的事实基础是游戏数据，需要搜索
5. 上一轮搜索过的话题他继续追问/澄清（如"XX的YY啊"）——补搜
不需要搜索（need_search=false）：
1. 日常闲聊、情绪表达、关心、玩笑（无论提到什么词）
2. 话题在本地知识中已有覆盖，且没有要"最新"的意思
3. 询问对方（她）本人的看法、经历、感受——但若同时出现具体游戏专名或强度、玩法、评价类词，仍需要搜索（这些属于游戏话题）
4. 抽象讨论、感想、吹水
5. 话太短没有实际话题

二、need_memory_lookup 判定标准：
需要记忆补查（need_memory_lookup=true）：
1. 隐含追问以前聊过的具体事件、后续进展、决定或原话细节（即使没说"上次/之前"，如"那个毕业论文的实验跑通了吗""那本书买了吗""你推荐的那个店叫啥来着"）
2. 明确或隐含询问过去某个时间段的旧事、承诺、约定或历史偏好
不需要记忆补查（need_memory_lookup=false）：
1. 普通当下闲聊、日常起居、吐槽、天气、正在做的事（如"又在打电动不去种菜吗""明天不也下雪吗""想爬塔了"）
2. 紧接上一轮对话的自然承接，不涉及翻查更早的历史记录

输出严格 JSON（无其他文字）：
{{"need_search": true/false, "query": "搜索词（仅 need_search=true 时给，8~20字，保留专名和时效词）", "reason": "原因（5字内）", "need_memory_lookup": true/false}}

最近对话（上一轮，供理解当前这句的指代）：
{recent}

本地已命中的知识（他有这些资料，覆盖了就不用搜）：
{kb}

他现在的原话：
{text}'''


def detect(user_text, kb_hits, mem_hits=None):
    """零成本粗筛。返回 (needs_judge, pre_reason)。

    True = 话里有话题词，值得花一次模型判定；
    False = 纯寒暄/无话题，直接不搜。
    """
    if not user_text.strip() or not _has_topic_words(user_text):
        return False, 'trivial'
    return True, 'topic'


def judge_route(client, user_text, kb_hits, recent=None):
    """模型精判（联合路由）。返回 dict:
    {'need_search': bool, 'query': str, 'reason': str, 'need_memory_lookup': bool}。

    recent: 最近一轮对话原文（"他：…\n她：…"），让判定器理解澄清句/追问的指代。
    任何异常均安全降级为不搜、不补查。
    """
    fallback = {
        'need_search': False,
        'query': '',
        'reason': 'judge_failed',
        'need_memory_lookup': False,
    }
    kb = '\n'.join((kb_hits or [])[:3]) or '（无）'
    recent_txt = (recent or '（无）')[:400]
    prompt = JUDGE_PROMPT.format(
        kb=kb[:800], text=user_text[:300], recent=recent_txt)
    try:
        raw = client.judge(prompt)
        data = io_util.extract_json_obj(raw)
        if not isinstance(data, dict):
            return fallback
        need = _parse_bool(data.get('need_search'))
        query = str(data.get('query') or '')[:60]
        reason = str(data.get('reason') or '')[:20]
        need_mem = _parse_bool(data.get('need_memory_lookup'))
        return {
            'need_search': need,
            'query': query,
            'reason': reason,
            'need_memory_lookup': need_mem,
        }
    except Exception:
        return fallback


def judge(client, user_text, kb_hits, recent=None):
    """向后兼容封装：返回 (need_search, query, reason)。"""
    res = judge_route(client, user_text, kb_hits, recent=recent)
    return res['need_search'], res['query'], res['reason']
