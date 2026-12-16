"""知识沉淀：把搜索结果写入 data/knowledge/搜录-*.md，同话题覆盖。

规则：
- 文件名按话题关键词（取搜索词的前两个专名词）
- 每条带【搜录 MM-DD】、时效性标记与显式起止定界注释，防止正文内含“【搜录”破坏去重
- 全部写入走 io_util.atomic_write_text 原子替换，绝不原地截断
- 纯手写文件（eu5/v3_knowledge.md）永远不动
"""
import os
import re
from datetime import datetime

from . import io_util

# 时效性分级：版本/强度/活动类=强，设定/背景类=弱
_VOLATILE_RE = re.compile(
    r'版本|强度|削弱|加强|实装|上线|更新|卡池|活动|复刻|节奏榜|胜率|'
    r'价格|降价|发售|发布|补丁|patch|meta|攻略')
_CTRL_WS_RE = re.compile(r'[\x00-\x1f\x7f]+')
_ENTRY_START = '<!-- kw_entry:start -->'
_ENTRY_END = '<!-- kw_entry:end -->'


def _timeliness(text):
    return '强（版本类内容，可能已变动，以他说的为准）' \
        if _VOLATILE_RE.search(text) else '弱（设定/背景类，基本稳定）'


def _clean_query(query):
    """清理 query 中的换行符与控制字符，避免破坏单行话题标题。"""
    s = _CTRL_WS_RE.sub(' ', str(query or ''))
    s = re.sub(r'\s+', ' ', s).strip()
    return s[:40]


def _clean_summary(summary_text):
    """剥离正文里可能冲突的内部定界注释，保证节替换边界稳定。"""
    s = str(summary_text or '').strip()
    s = s.replace(_ENTRY_START, '').replace(_ENTRY_END, '')
    return s.strip()


def _topic_slug(query):
    """从搜索词提取话题文件名：前两个 ≥3 字的词。"""
    terms = [t for t in re.findall(r'[\w]{3,}', query)]
    slug = '-'.join(terms[:2]) if terms else 'misc'
    return re.sub(r'[\\/:*?"<>|]', '', slug)[:30]


def save_search_result(data_dir, query, summary_text):
    """把搜索摘要原子沉淀为知识文件。返回写入路径（失败/空内容返回 None）。"""
    clean_body = _clean_summary(summary_text)
    if not data_dir or not clean_body:
        return None
    clean_q = _clean_query(query)
    if not clean_q:
        clean_q = '杂项'

    kdir = os.path.join(data_dir, 'knowledge')
    os.makedirs(kdir, exist_ok=True)

    slug = _topic_slug(clean_q)
    path = os.path.join(kdir, '搜录-%s.md' % slug)
    date = datetime.now().strftime('%m-%d')
    fresh = _timeliness(clean_body)

    block = '%s\n【搜录 %s】\n话题：%s\n时效性：%s\n%s\n%s' % (
        _ENTRY_START, date, clean_q, fresh, clean_body, _ENTRY_END)

    if os.path.exists(path):
        with open(path, encoding='utf-8', errors='replace') as f:
            old = f.read()
        # 优先按显式定界块精准替换，再兼容清理历史未加定界的旧段落
        marked_pat = re.compile(
            re.escape(_ENTRY_START) + r'\s*\n【搜录[^\n]*\n话题：'
            + re.escape(clean_q) + r'\n.*?' + re.escape(_ENTRY_END),
            re.S,
        )
        old = marked_pat.sub('', old)
        legacy_pat = re.compile(
            r'(?<!' + re.escape(_ENTRY_START) + r'\n)'
            r'【搜录[^\n]*\n话题：' + re.escape(clean_q)
            + r'\n.*?(?=\n\n(?:' + re.escape(_ENTRY_START) + r'|【搜录)|\Z)',
            re.S,
        )
        old = legacy_pat.sub('', old)
        old = re.sub(r'\n{3,}', '\n\n', old).rstrip()
        content = (old + '\n\n' + block + '\n') if old else ('# 搜录 · %s\n\n%s\n' % (slug, block))
    else:
        content = '# 搜录 · %s\n\n%s\n' % (slug, block)

    io_util.atomic_write_text(path, content, encoding='utf-8')
    # 知识库 mtime 缓存将自动失效（retrieve._load_knowledge 重载）
    return path
