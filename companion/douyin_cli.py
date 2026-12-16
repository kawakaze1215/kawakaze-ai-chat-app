# -*- coding: utf-8 -*-
"""抖音官方 CLI（douyin-open-cli）纯数据收发适配器。

红线：
- 仅通过 subprocess.run(..., shell=False) 调用外部 CLI，绝不引入第二层 Agent Harness；
- Windows 强制 CREATE_NO_WINDOW 防黑框闪烁；
- 授权失效/限流/未安装/超时全部归类返回，永不向调用方抛未捕获异常。
"""
import base64
import json
import os
import re
import shutil
import subprocess
import urllib.parse
import urllib.request

from . import io_util

STATUS_OK = 'ok'
STATUS_AUTH_EXPIRED = 'auth_expired'
STATUS_RATE_LIMITED = 'rate_limited'
STATUS_NOT_INSTALLED = 'not_installed'
STATUS_TIMEOUT = 'timeout'
STATUS_ERROR = 'error'

_CREATE_NO_WINDOW = 0x08000000 if os.name == 'nt' else 0

_AUTH_ERR_RE = re.compile(
    r'not\s*logged\s*in|unauthori[sz]ed|auth(?:entication)?\s*(?:expired|required|failed)|'
    r'login\s*(?:expired|required)|token\s*(?:expired|invalid)|invalid\s*(?:access_)?token|'
    r'access_token\s*无效|2800100[23]|扫码登录|未登录|登录已过期|授权已过期|请先登录',
    re.I,
)
_RATE_ERR_RE = re.compile(
    r'rate\s*limit|too\s*many\s*requests|429|captcha|verify|risk|风控|频繁|限流|验证码',
    re.I,
)

# 仅允许抖音系 CDN 域名下载视频封面（防 SSRF）
_COVER_HOST_SUFFIXES = (
    '.douyinpic.com',
    '.byteimg.com',
    '.pstatp.com',
    '.douyincdn.com',
    '.amemv.com',
    '.ibytedtos.com',
    '.snssdk.com',
    '.toutiaoimg.com',
    'douyinpic.com',
    'byteimg.com',
    'pstatp.com',
    'douyincdn.com',
)


def _dconf(conf):
    return (conf or {}).get('douyin') or {}


def is_enabled(conf):
    return bool(_dconf(conf).get('on', False))


def cli_executable(conf):
    raw = str(_dconf(conf).get('cli_path') or 'douyin-open-cli').strip()
    return raw or 'douyin-open-cli'


def cli_timeout(conf):
    try:
        return max(3.0, min(60.0, float(_dconf(conf).get('cli_timeout_sec', 12) or 12)))
    except (TypeError, ValueError):
        return 12.0


def _resolve_cli(exe):
    if os.path.isabs(exe) or os.sep in exe or '/' in exe:
        return exe if os.path.isfile(exe) else None
    found = shutil.which(exe)
    if found:
        return found
    # Windows 官方默认安装目录兜底（免重启终端直接可用）
    if os.name == 'nt' and exe.lower() in ('douyin-open-cli', 'douyin-open-cli.exe'):
        local_app = os.environ.get('LOCALAPPDATA') or ''
        if local_app:
            cand = os.path.join(local_app, 'douyin-open-cli', 'bin', 'douyin-open-cli.exe')
            if os.path.isfile(cand):
                return cand
    return None


def _classify_error(text, returncode=1):
    s = str(text or '')
    if _AUTH_ERR_RE.search(s):
        return STATUS_AUTH_EXPIRED
    if _RATE_ERR_RE.search(s):
        return STATUS_RATE_LIMITED
    if returncode in (401, 28001002, 28001003):
        return STATUS_AUTH_EXPIRED
    if returncode == 429:
        return STATUS_RATE_LIMITED
    return STATUS_ERROR


def run_cli(args, conf=None, runner=None, timeout=None):
    """安全执行 douyin-open-cli 子命令并解析 JSON 输出。

    返回统一字典：{'status': str, 'data': any, 'raw': str, 'error': str}
    """
    exe = cli_executable(conf)
    tmo = cli_timeout(conf) if timeout is None else float(timeout)
    cmd = [exe] + [str(a) for a in args]

    if runner is None:
        resolved = _resolve_cli(exe)
        if not resolved:
            return {
                'status': STATUS_NOT_INSTALLED,
                'data': None,
                'raw': '',
                'error': f'未找到 {exe}',
            }
        cmd[0] = resolved

    try:
        if runner is not None:
            proc = runner(cmd, tmo)
        else:
            proc = subprocess.run(
                cmd,
                shell=False,
                capture_output=True,
                text=True,
                encoding='utf-8',
                errors='replace',
                timeout=tmo,
                creationflags=_CREATE_NO_WINDOW,
            )
    except FileNotFoundError:
        return {'status': STATUS_NOT_INSTALLED, 'data': None, 'raw': '', 'error': f'未找到 {exe}'}
    except subprocess.TimeoutExpired:
        return {'status': STATUS_TIMEOUT, 'data': None, 'raw': '', 'error': f'CLI 超时 ({tmo}s)'}
    except Exception as exc:
        return {'status': STATUS_ERROR, 'data': None, 'raw': '', 'error': str(exc)}

    stdout = str(getattr(proc, 'stdout', '') or '').strip()
    stderr = str(getattr(proc, 'stderr', '') or '').strip()
    rc = int(getattr(proc, 'returncode', 0) or 0)
    combined = (stdout + '\n' + stderr).strip()

    if rc != 0:
        status = _classify_error(combined, rc)
        return {'status': status, 'data': None, 'raw': combined[:1000], 'error': (stderr or stdout or f'exit={rc}')[:300]}

    parsed = None
    if stdout:
        try:
            parsed = json.loads(stdout)
        except json.JSONDecodeError:
            parsed = io_util.extract_json_obj(stdout)

    if isinstance(parsed, dict):
        if parsed.get('ok') is False:
            err_obj = parsed.get('error') if isinstance(parsed.get('error'), dict) else {}
            msg = str(err_obj.get('message') or parsed.get('message') or parsed.get('msg') or '')
            st = _classify_error(msg + ' ' + str(err_obj.get('code') or ''), 1)
            return {'status': st, 'data': parsed, 'raw': stdout[:1000], 'error': msg[:300] or 'ok=false'}
        inner = parsed.get('data') if isinstance(parsed.get('data'), dict) else parsed
        code = inner.get('err_no', inner.get('status_code', inner.get('code', 0)))
        msg = str(inner.get('err_msg') or inner.get('message') or inner.get('msg') or '')
        if code not in (0, '0', None, True):
            st = _classify_error(msg, int(code) if str(code).lstrip('-').isdigit() else 1)
            return {'status': st, 'data': parsed, 'raw': stdout[:1000], 'error': msg[:300] or f'code={code}'}
        if _AUTH_ERR_RE.search(msg):
            return {'status': STATUS_AUTH_EXPIRED, 'data': parsed, 'raw': stdout[:1000], 'error': msg[:300]}
        if _RATE_ERR_RE.search(msg):
            return {'status': STATUS_RATE_LIMITED, 'data': parsed, 'raw': stdout[:1000], 'error': msg[:300]}

    return {'status': STATUS_OK, 'data': parsed, 'raw': stdout[:2000], 'error': ''}


def _unwrap_data(res):
    if not isinstance(res, dict) or res.get('status') != STATUS_OK:
        return {}
    d = res.get('data')
    for _ in range(4):
        if not isinstance(d, dict):
            break
        if isinstance(d.get('data'), dict):
            d = d['data']
        elif isinstance(d.get('result'), dict):
            d = d['result']
        else:
            break
    return d if isinstance(d, dict) else {}


def check_auth(conf=None, runner=None):
    """检查当前登录态（douyin-open-cli auth status --output json）。"""
    res = run_cli(['auth', 'status', '--output', 'json'], conf=conf, runner=runner)
    if res['status'] != STATUS_OK:
        return {'status': res['status'], 'self_id': '', 'nickname': '', 'error': res['error']}
    d = _unwrap_data(res)
    cred = str(d.get('credential_status') or '').strip().lower()
    logged = d.get('logged_in', d.get('authenticated', d.get('valid', True)))
    if logged is False or cred in ('credentials_missing', 'token_missing', 'expired'):
        return {'status': STATUS_AUTH_EXPIRED, 'self_id': '', 'nickname': '', 'error': cred or '未登录'}
    user = d.get('user') if isinstance(d.get('user'), dict) else d
    self_id = str(user.get('open_id') or user.get('uid') or user.get('sec_uid') or user.get('id') or '').strip()
    nick = str(user.get('nickname') or user.get('name') or '').strip()
    return {'status': STATUS_OK, 'self_id': self_id, 'nickname': nick, 'error': ''}


def list_dm_messages(conf=None, cursor='', limit=20, runner=None):
    """预留私信收件箱拉取（若当前 CLI 版本无 message 子命令则静默返回空列表，不报错）。"""
    args = ['message', 'list', '--limit', str(int(limit)), '--output', 'json']
    if cursor:
        args.extend(['--cursor', str(cursor)])
    res = run_cli(args, conf=conf, runner=runner)
    if res['status'] != STATUS_OK:
        return {'status': res['status'], 'messages': [], 'cursor': cursor, 'error': res['error']}
    d = _unwrap_data(res)
    raw_list = d.get('messages') or d.get('list') or d.get('items') or []
    if not isinstance(raw_list, list):
        raw_list = []
    out = []
    for it in raw_list:
        if not isinstance(it, dict):
            continue
        sender = it.get('sender') if isinstance(it.get('sender'), dict) else {}
        uid = str(
            it.get('from_uid') or it.get('sender_id') or it.get('open_id')
            or sender.get('uid') or sender.get('open_id') or ''
        ).strip()
        msg_id = str(it.get('message_id') or it.get('msg_id') or it.get('id') or '').strip()
        conv_id = str(it.get('conversation_id') or it.get('conv_id') or uid).strip()
        text = str(it.get('text') or it.get('content') or '').strip()
        video_id = str(it.get('video_id') or it.get('item_id') or '').strip()
        msg_type = str(it.get('msg_type') or it.get('type') or ('video' if video_id else 'text')).strip().lower()
        is_self = bool(it.get('is_self') or it.get('from_self'))
        out.append({
            'id': msg_id,
            'conversation_id': conv_id,
            'sender_id': uid,
            'sender_name': str(sender.get('nickname') or it.get('sender_name') or '').strip(),
            'type': msg_type,
            'text': text,
            'video_id': video_id,
            'ts': str(it.get('create_time') or it.get('ts') or ''),
            'is_self': is_self,
        })
    nxt = str(d.get('cursor') or d.get('next_cursor') or cursor or '')
    return {'status': STATUS_OK, 'messages': out, 'cursor': nxt, 'error': ''}


def send_dm(peer_id, text, conf=None, conversation_id='', runner=None):
    """发送一条抖音私信（由调用方保证频控与 dry_run）。"""
    args = ['message', 'send', '--to-uid', str(peer_id), '--text', str(text), '--output', 'json']
    if conversation_id:
        args.extend(['--conversation-id', str(conversation_id)])
    return run_cli(args, conf=conf, runner=runner)


def list_own_videos(conf=None, limit=5, runner=None):
    """获取自己近期发布的视频列表（douyin-open-cli video list --count N --output json）。"""
    cnt = max(1, min(30, int(limit)))
    res = run_cli(['video', 'list', '--count', str(cnt), '--output', 'json'], conf=conf, runner=runner)
    if res['status'] != STATUS_OK:
        return {'status': res['status'], 'videos': [], 'error': res['error']}
    d = _unwrap_data(res)
    vids = d.get('AwemeList') or d.get('videos') or d.get('video_list') or d.get('list') or d.get('items') or []
    if not isinstance(vids, list):
        vids = []
    out = []
    for v in vids:
        if not isinstance(v, dict):
            continue
        vid = str(v.get('item_id') or v.get('video_id') or v.get('aweme_id') or v.get('AwemeId') or v.get('id') or '').strip()
        if vid:
            out.append({
                'item_id': vid,
                'title': str(v.get('title') or v.get('desc') or v.get('Desc') or v.get('Title') or '').strip()[:120],
            })
    if not out:
        item_ids = d.get('ItemIds') or d.get('item_ids') or []
        if isinstance(item_ids, list):
            for raw_id in item_ids[:cnt]:
                vid = str(raw_id or '').strip()
                if not vid:
                    continue
                vi = get_video_info(vid, conf=conf, runner=runner)
                info = vi.get('info') if isinstance(vi, dict) else None
                ttl = ''
                if isinstance(info, dict):
                    ttl = str(info.get('title') or info.get('desc') or '').strip()[:120]
                out.append({'item_id': vid, 'title': ttl})
    return {'status': STATUS_OK, 'videos': out, 'error': ''}


def list_comments(item_id, conf=None, limit=20, runner=None):
    """获取指定作品下的评论列表（douyin-open-cli comment list --video-id ID --page-size N --page-token 0）。"""
    ps = max(1, min(50, int(limit)))
    res = run_cli(
        ['comment', 'list', '--video-id', str(item_id), '--page-size', str(ps), '--page-token', '0', '--output', 'json'],
        conf=conf, runner=runner,
    )
    if res['status'] != STATUS_OK:
        return {'status': res['status'], 'comments': [], 'error': res['error']}
    d = _unwrap_data(res)
    raw = d.get('CommentList') or d.get('comments') or d.get('comment_list') or d.get('list') or d.get('items') or []
    if not isinstance(raw, list):
        raw = []
    out = []
    for c in raw:
        if not isinstance(c, dict):
            continue
        u = c.get('user') if isinstance(c.get('user'), dict) else (c.get('User') if isinstance(c.get('User'), dict) else {})
        cid = str(c.get('comment_id') or c.get('CommentId') or c.get('cid') or c.get('id') or '').strip()
        cand_uids = []
        for cand in (
            u.get('unique_id'), u.get('UniqueId'),
            c.get('uid'), u.get('uid'),
            c.get('open_id'), u.get('open_id'), u.get('open_uid'),
            c.get('OpenUid'), u.get('OpenUid'), c.get('OpenId'),
        ):
            s = str(cand or '').strip()
            if s and s not in cand_uids:
                cand_uids.append(s)
        uid = cand_uids[0] if cand_uids else ''
        text = str(c.get('text') or c.get('Text') or c.get('content') or c.get('Content') or '').strip()
        try:
            lvl = max(1, int(c.get('level') or c.get('Level') or 1))
        except (TypeError, ValueError):
            lvl = 1
        pid = str(c.get('parent_id') or c.get('ParentId') or '').strip()
        if cid and text:
            out.append({
                'comment_id': cid,
                'item_id': str(item_id),
                'sender_id': uid,
                'sender_ids': cand_uids,
                'sender_name': str(u.get('nickname') or u.get('Nickname') or c.get('nickname') or c.get('Nickname') or '').strip(),
                'text': text,
                'level': lvl,
                'parent_id': pid,
                'replied': bool(c.get('replied') or c.get('Replied') or c.get('reply_count', 0) or c.get('ReplyCount', 0)),
                'is_self': bool(c.get('is_self') or c.get('IsSelf')),
            })
    return {'status': STATUS_OK, 'comments': out, 'error': ''}


def reply_comment(item_id, comment_id, text, conf=None, runner=None, level=1, parent_id=''):
    """以分身身份回复自己作品下的评论（douyin-open-cli avatar comment create --comment JSON --comment-text TEXT --yes）。"""
    def _num_or_str(val):
        s = str(val).strip()
        return int(s) if s.isdigit() else s

    try:
        lvl = max(1, int(level or 1))
    except (TypeError, ValueError):
        lvl = 1
    target = {
        'video_id': _num_or_str(item_id),
        'level': lvl,
        'comment_id': _num_or_str(comment_id),
    }
    if str(parent_id or '').strip():
        target['parent_id'] = _num_or_str(parent_id)
    return run_cli(
        [
            'avatar', 'comment', 'create',
            '--comment', json.dumps(target, ensure_ascii=False),
            '--comment-text', str(text),
            '--yes',
            '--output', 'json',
        ],
        conf=conf, runner=runner,
    )


def get_video_info(item_id, conf=None, runner=None):
    """获取单条抖音视频详情（douyin-open-cli video get --video-id ID --output json）。"""
    res = run_cli(['video', 'get', '--video-id', str(item_id), '--output', 'json'], conf=conf, runner=runner)
    if res['status'] != STATUS_OK:
        return {'status': res['status'], 'info': None, 'error': res['error']}
    d = _unwrap_data(res)
    vi = d.get('VideoInfo')
    if isinstance(vi, dict):
        entry = vi.get(str(item_id))
        if not isinstance(entry, dict) and vi:
            entry = next((v for v in vi.values() if isinstance(v, dict)), None)
        if isinstance(entry, dict) and ('ItemInfo' in entry or 'RelatedUserInfo' in entry):
            item_info = entry.get('ItemInfo') if isinstance(entry.get('ItemInfo'), dict) else {}
            base = item_info.get('BaseInfo') if isinstance(item_info.get('BaseInfo'), dict) else {}
            vinfo = item_info.get('VideoInfo') if isinstance(item_info.get('VideoInfo'), dict) else {}
            cov_obj = vinfo.get('Cover') if isinstance(vinfo.get('Cover'), dict) else {}
            urls = cov_obj.get('UrlList') or cov_obj.get('url_list') or []
            cover = urls[0] if isinstance(urls, list) and urls else ''
            rel = entry.get('RelatedUserInfo') if isinstance(entry.get('RelatedUserInfo'), dict) else {}
            author_name = ''
            for uentry in rel.values():
                if isinstance(uentry, dict):
                    ub = uentry.get('BaseInfo') if isinstance(uentry.get('BaseInfo'), dict) else uentry
                    author_name = str(ub.get('Nickname') or ub.get('nickname') or '').strip()
                    if author_name:
                        break
            desc = str(base.get('Desc') or base.get('desc') or '').strip()[:200]
            title = str(base.get('ItemTitle') or base.get('Title') or desc).strip()[:150]
            return {
                'status': STATUS_OK,
                'info': {
                    'item_id': str(base.get('Id') or item_id),
                    'title': title,
                    'author': author_name[:60],
                    'desc': desc,
                    'cover_url': str(cover or '').strip(),
                },
                'error': '',
            }
        d = entry if isinstance(entry, dict) else d
    elif isinstance(vi, list) and vi:
        d = vi[0]
    elif isinstance(d.get('video_info'), dict):
        d = d['video_info']
    if not isinstance(d, dict) or not d:
        return {'status': STATUS_ERROR, 'info': None, 'error': '空视频详情'}
    author = d.get('author') if isinstance(d.get('author'), dict) else {}
    cover = d.get('cover_url') or d.get('cover') or ''
    if isinstance(cover, dict):
        urls = cover.get('url_list') or []
        cover = urls[0] if urls else ''
    elif isinstance(cover, list):
        cover = cover[0] if cover else ''
    return {
        'status': STATUS_OK,
        'info': {
            'item_id': str(d.get('item_id') or d.get('video_id') or item_id),
            'title': str(d.get('title') or d.get('desc') or '').strip()[:150],
            'author': str(author.get('nickname') or d.get('author_name') or '').strip()[:60],
            'desc': str(d.get('desc') or d.get('summary') or '').strip()[:200],
            'cover_url': str(cover or '').strip(),
        },
        'error': '',
    }


def get_user_profile(conf=None, runner=None):
    """读取当前授权抖音账号资料（douyin-open-cli user profile --output json）。"""
    res = run_cli(['user', 'profile', '--output', 'json'], conf=conf, runner=runner)
    if res['status'] != STATUS_OK:
        return {'status': res['status'], 'profile': None, 'error': res['error']}
    d = _unwrap_data(res)
    u = d.get('UserInfo') if isinstance(d.get('UserInfo'), dict) else (d.get('user_info') if isinstance(d.get('user_info'), dict) else d)
    if not isinstance(u, dict) or not u:
        return {'status': STATUS_ERROR, 'profile': None, 'error': '空资料'}
    return {
        'status': STATUS_OK,
        'profile': {
            'open_uid': str(u.get('OpenUid') or u.get('open_id') or '').strip(),
            'nickname': str(u.get('Nickname') or u.get('nickname') or '').strip(),
            'unique_id': str(u.get('UniqueId') or u.get('ShortId') or u.get('unique_id') or '').strip(),
            'follower_count': int(u.get('FollowerCount') or u.get('follower_count') or 0),
            'following_count': int(u.get('FollowingCount') or u.get('following_count') or 0),
            'aweme_count': int(u.get('AwemeCount') or u.get('aweme_count') or 0),
        },
        'error': '',
    }


def _extract_aweme_list(d, count):
    raw = (
        d.get('AwemeList') or d.get('Items') or d.get('videos')
        or d.get('video_list') or d.get('list') or d.get('items') or []
    )
    if not isinstance(raw, list):
        return []
    out = []
    for v in raw[:count]:
        if not isinstance(v, dict):
            continue
        author = v.get('Author') if isinstance(v.get('Author'), dict) else (v.get('author') if isinstance(v.get('author'), dict) else {})
        title = io_util.strip_control_tags(v.get('Desc') or v.get('Title') or v.get('title') or v.get('desc') or '')[:100]
        aname = io_util.strip_control_tags(author.get('Nickname') or author.get('nickname') or v.get('author_name') or '')[:40]
        if title:
            out.append({'title': title, 'author': aname})
    return out


def search_videos(keyword, conf=None, count=3, runner=None):
    """纯只读拉取近期观看/收藏/点赞抖音视频（严禁点赞/关注/评论）。"""
    cnt = max(1, min(30, int(count)))
    for args in (
        ['history', 'video', '--count', str(cnt), '--output', 'json'],
        ['user', 'favorites', '--count', str(cnt), '--output', 'json'],
        ['user', 'likes', '--count', str(cnt), '--output', 'json'],
    ):
        res = run_cli(args, conf=conf, runner=runner)
        if res['status'] != STATUS_OK:
            continue
        d = _unwrap_data(res)
        out = _extract_aweme_list(d, cnt)
        if out:
            return {'status': STATUS_OK, 'videos': out, 'error': ''}
        # 若仅返回了 ID 映射（ItemDateMap / ItemIds），尝试 video get 兜底查详情
        cand_ids = list(d.get('ItemIds') or [])
        if not cand_ids and isinstance(d.get('ItemDateMap'), dict):
            cand_ids = list(d['ItemDateMap'].keys())
        for vid in cand_ids[:cnt]:
            vi = get_video_info(vid, conf=conf, runner=runner)
            info = vi.get('info') if isinstance(vi, dict) else None
            if isinstance(info, dict) and info.get('title'):
                out.append({'title': info['title'], 'author': info.get('author', '')})
        if out:
            return {'status': STATUS_OK, 'videos': out, 'error': ''}
    return {'status': STATUS_OK, 'videos': [], 'error': ''}


def fetch_douyin_feed_summary(conf=None, count=5, runner=None):
    """供对话中被问起抖音/刷视频/作品评论时即时拉取真实账号状态、自己作品及评论（纯只读）。"""
    auth = check_auth(conf=conf, runner=runner)
    if auth['status'] != STATUS_OK:
        return {'ok': False, 'status': auth['status'], 'profile': None, 'videos': [], 'own_videos': [], 'error': auth.get('error', '')}
    prof_res = get_user_profile(conf=conf, runner=runner)
    if isinstance(prof_res, dict) and prof_res.get('status') == STATUS_AUTH_EXPIRED:
        return {'ok': False, 'status': STATUS_AUTH_EXPIRED, 'profile': None, 'videos': [], 'own_videos': [], 'error': prof_res.get('error', '')}
    prof = prof_res.get('profile') if isinstance(prof_res, dict) else None

    own_res = list_own_videos(conf=conf, limit=5, runner=runner)
    if isinstance(own_res, dict) and own_res.get('status') == STATUS_AUTH_EXPIRED:
        return {'ok': False, 'status': STATUS_AUTH_EXPIRED, 'profile': prof, 'videos': [], 'own_videos': [], 'error': own_res.get('error', '')}
    own_videos = []
    for ov in (own_res.get('videos') or [])[:3]:
        item = dict(ov)
        c_res = list_comments(ov['item_id'], conf=conf, limit=5, runner=runner)
        item['comments'] = c_res.get('comments') or [] if isinstance(c_res, dict) else []
        own_videos.append(item)

    vids_res = search_videos('', conf=conf, count=count, runner=runner)
    if isinstance(vids_res, dict) and vids_res.get('status') == STATUS_AUTH_EXPIRED:
        return {'ok': False, 'status': STATUS_AUTH_EXPIRED, 'profile': prof, 'videos': [], 'own_videos': own_videos, 'error': vids_res.get('error', '')}
    vids = vids_res.get('videos') if isinstance(vids_res, dict) else []
    return {
        'ok': True,
        'status': STATUS_OK,
        'profile': prof,
        'videos': vids,
        'own_videos': own_videos,
        'error': '',
    }


def _is_allowed_cover_url(url):
    try:
        parsed = urllib.parse.urlparse(str(url or '').strip())
    except Exception:
        return False
    if parsed.scheme.lower() not in ('http', 'https') or not parsed.hostname:
        return False
    host = parsed.hostname.lower()
    return any(host == suf.lstrip('.') or host.endswith(suf) for suf in _COVER_HOST_SUFFIXES)


def download_cover_data_url(url, max_bytes=5 * 1024 * 1024, timeout=8.0):
    """内存下载白名单抖音 CDN 封面图转 data URL（不落盘 data/images/）。失败返回 ''。"""
    if not _is_allowed_cover_url(url):
        return ''
    try:
        req = urllib.request.Request(
            str(url).strip(),
            headers={'User-Agent': 'Kawakaze-Douyin-Relay/1.0'},
        )
        with urllib.request.urlopen(req, timeout=float(timeout)) as resp:
            ctype = str(resp.headers.get('Content-Type') or 'image/jpeg').split(';')[0].strip().lower()
            if ctype not in ('image/jpeg', 'image/jpg', 'image/png', 'image/webp'):
                ctype = 'image/jpeg'
            chunks = []
            total = 0
            while True:
                chunk = resp.read(65536)
                if not chunk:
                    break
                total += len(chunk)
                if total > max_bytes:
                    return ''
                chunks.append(chunk)
        raw = b''.join(chunks)
        if not raw:
            return ''
        return f"data:{ctype};base64,{base64.b64encode(raw).decode('ascii')}"
    except Exception:
        return ''
