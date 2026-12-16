# -*- coding: utf-8 -*-
"""动态本地天气与变天温和提醒（2026-11-28）。

特点：
1. 纯标准库、免 API Key：绕过系统代理直连国内公网 IP 定位当地真实城市，
   再用 Open-Meteo 拉取实时天气与当日最高/最低温；
2. 零卡顿：定位结果缓存 6 小时、天气缓存 30 分钟，任一网络异常静默降级；
3. 三处联动：
   - 画框动态天空可视化数据源（`current()`）；
   - 主对话 & 主动搭话极简现场天气背景（`context_line()` / `proactive_bg_line()`）；
   - 下雨/下雪/寒风突变时，受 6h 冷却与每日最多 1 次约束触发温和提醒；
   - 当日日记提供真实天气素材（`diary_line()`）。
"""
import json
import math
import os
import re
import threading
import urllib.parse
import urllib.request
from datetime import datetime

from . import io_util

_TS_FMT = '%Y-%m-%d %H:%M:%S'
_CACHE_FILE = 'weather_cache.json'
_GEO_TTL_SECS = 6 * 3600

# WMO 天气码 -> (前端动效类别, 中文简述)
_WMO_MAP = {
    0: ('clear', '晴'),
    1: ('clear', '少云'),
    2: ('cloudy', '多云'),
    3: ('overcast', '阴'),
    45: ('fog', '雾'),
    48: ('fog', '雾'),
    51: ('rain', '毛毛雨'),
    53: ('rain', '毛毛雨'),
    55: ('rain', '毛毛雨'),
    56: ('rain', '冻毛毛雨'),
    57: ('rain', '冻毛毛雨'),
    61: ('rain', '小雨'),
    63: ('rain', '中雨'),
    65: ('rain', '大雨'),
    66: ('rain', '冻雨'),
    67: ('rain', '冻雨'),
    71: ('snow', '小雪'),
    73: ('snow', '中雪'),
    75: ('snow', '大雪'),
    77: ('snow', '雪粒'),
    80: ('rain', '阵雨'),
    81: ('rain', '阵雨'),
    82: ('rain', '暴雨'),
    85: ('snow', '阵雪'),
    86: ('snow', '大阵雪'),
    95: ('storm', '雷阵雨'),
    96: ('storm', '雷阵雨'),
    99: ('storm', '雷阵雨'),
}

_PRECIP_KINDS = frozenset({'rain', 'storm', 'snow'})
_CITY_SUFFIX_RE = re.compile(r'(?:特别行政区|自治区|自治州|地区|市|省|县)$')


def is_enabled(conf):
    try:
        return bool(((conf or {}).get('weather') or {}).get('on', True))
    except Exception:
        return True


def refresh_minutes(conf):
    try:
        m = int(((conf or {}).get('weather') or {}).get('refresh_minutes', 30))
        return max(5, m)
    except (TypeError, ValueError):
        return 30


def alert_enabled(conf):
    try:
        return bool(((conf or {}).get('weather') or {}).get('alert_on', True))
    except Exception:
        return True


def alert_cooldown_hours(conf):
    try:
        h = float(((conf or {}).get('weather') or {}).get('alert_cooldown_hours', 6))
        return max(1.0, h)
    except (TypeError, ValueError):
        return 6.0


def map_wmo(code):
    """将 WMO 天气编码映射为 (kind, desc)。"""
    try:
        c = int(code)
    except (TypeError, ValueError):
        return 'clear', '晴'
    if c in _WMO_MAP:
        return _WMO_MAP[c]
    if 50 <= c <= 69 or 80 <= c <= 82:
        return 'rain', '雨'
    if 70 <= c <= 79 or 85 <= c <= 86:
        return 'snow', '雪'
    if 90 <= c <= 99:
        return 'storm', '雷阵雨'
    if 40 <= c <= 49:
        return 'fog', '雾'
    return 'cloudy', '多云'


def _cache_path(data_dir):
    return os.path.join(data_dir, _CACHE_FILE)


def _atomic_write(path, data):
    io_util.atomic_write_json(path, data)


def _safe_float(val, default=None):
    if val is None or isinstance(val, bool):
        return default
    try:
        f = float(val)
    except (TypeError, ValueError):
        return default
    return f if math.isfinite(f) else default


def _is_snap_fresh(snap, max_age_hours=3.0, now=None):
    if not isinstance(snap, dict):
        return False
    ts = _parse_ts(snap.get('ts'))
    if ts is None:
        return False
    now = now or datetime.now()
    age = (now - ts).total_seconds()
    return -300.0 <= age <= max_age_hours * 3600.0


def _load_cache(data_dir):
    if not data_dir:
        return {}
    try:
        with open(_cache_path(data_dir), encoding='utf-8') as f:
            raw = json.load(f)
        return raw if isinstance(raw, dict) else {}
    except Exception:
        return {}


def _clean_city(name):
    s = str(name or '').strip()
    if not s:
        return ''
    cleaned = _CITY_SUFFIX_RE.sub('', s).strip()
    return cleaned or s


def _parse_ts(ts_str):
    if not ts_str:
        return None
    try:
        return datetime.strptime(str(ts_str)[:19], _TS_FMT)
    except ValueError:
        return None


def _detect_local_city_ip():
    """尊重系统代理配置查询 IP 归属地（优先 HTTPS），返回城市名（失败静默返回 ''）。"""
    try:
        req = urllib.request.Request(
            'https://whois.pconline.com.cn/ipJson.jsp?json=true',
            headers={'User-Agent': 'Mozilla/5.0'},
        )
        with urllib.request.urlopen(req, timeout=5) as resp:
            raw = resp.read(1024 * 1024).decode('gbk', errors='ignore')
        m = re.search(r'\{[\s\S]*\}', raw)
        if not m:
            return ''
        data = json.loads(m.group(0))
        city = _clean_city(data.get('city')) or _clean_city(data.get('pro'))
        return city
    except Exception:
        return ''


def _geocode_city(city_name):
    """通过 Open-Meteo Geocoding 获取城市经纬度 (city, lat, lon)，失败返回 None。"""
    q = _clean_city(city_name)
    if not q:
        return None
    try:
        url = (
            'https://geocoding-api.open-meteo.com/v1/search?name='
            + urllib.parse.quote(q)
            + '&count=1&language=zh'
        )
        req = urllib.request.Request(url, headers={'User-Agent': 'Kawakaze/1.0'})
        with urllib.request.urlopen(req, timeout=6) as resp:
            data = json.loads(resp.read().decode('utf-8'))
        results = data.get('results') or []
        if not results:
            return None
        r0 = results[0]
        lat = float(r0['latitude'])
        lon = float(r0['longitude'])
        name = _clean_city(r0.get('name')) or q
        return {'city': name, 'lat': lat, 'lon': lon}
    except Exception:
        return None


def _fallback_geo(conf):
    wconf = (conf or {}).get('weather') or {}
    city = _clean_city(wconf.get('fallback_city') or '南京') or '南京'
    try:
        lat = float(wconf.get('fallback_lat', 32.0617))
    except (TypeError, ValueError):
        lat = 32.0617
    try:
        lon = float(wconf.get('fallback_lon', 118.7778))
    except (TypeError, ValueError):
        lon = 118.7778
    return {'city': city, 'lat': lat, 'lon': lon}


def _fetch_open_meteo(lat, lon):
    """向 Open-Meteo 拉取实时天气与当日高低温，失败返回 None。"""
    url = (
        'https://api.open-meteo.com/v1/forecast'
        '?latitude=%.4f&longitude=%.4f'
        '&current=temperature_2m,apparent_temperature,weather_code,wind_speed_10m,is_day'
        '&daily=temperature_2m_max,temperature_2m_min'
        '&forecast_days=1&timezone=auto'
    ) % (float(lat), float(lon))
    try:
        req = urllib.request.Request(url, headers={'User-Agent': 'Kawakaze/1.0'})
        with urllib.request.urlopen(req, timeout=7) as resp:
            data = json.loads(resp.read().decode('utf-8'))
        cur = data.get('current')
        if not isinstance(cur, dict):
            return None
        daily = data.get('daily') or {}
        tmax_list = daily.get('temperature_2m_max') or []
        tmin_list = daily.get('temperature_2m_min') or []
        code = int(cur.get('weather_code', 0))
        kind, desc = map_wmo(code)
        temp = float(cur.get('temperature_2m', 0.0))
        apparent = float(cur.get('apparent_temperature', temp))
        wind = float(cur.get('wind_speed_10m', 0.0))
        return {
            'code': code,
            'kind': kind,
            'desc': desc,
            'temp': round(temp, 1),
            'apparent_temp': round(apparent, 1),
            'wind_speed': round(wind, 1),
            'is_day': int(cur.get('is_day', 1)),
            'temp_max': round(float(tmax_list[0]), 1) if tmax_list else None,
            'temp_min': round(float(tmin_list[0]), 1) if tmin_list else None,
        }
    except Exception:
        return None


class WeatherTracker:
    """线程安全的当地天气追踪与变天提醒状态机。"""

    def __init__(self, data_dir):
        self.data_dir = data_dir
        self._lock = threading.Lock()
        self._pending_alert = None

    def _resolve_geo(self, conf, cache, force=False, now=None):
        now = now or datetime.now()
        wconf = (conf or {}).get('weather') or {}
        manual_city = _clean_city(wconf.get('city'))
        geo = cache.get('geo') if isinstance(cache.get('geo'), dict) else None

        if manual_city:
            if (not force and geo and geo.get('mode') == 'manual'
                    and geo.get('query') == manual_city):
                return geo
            hit = _geocode_city(manual_city)
            if hit:
                hit['mode'] = 'manual'
                hit['query'] = manual_city
                hit['ts'] = now.strftime(_TS_FMT)
                return hit
            fb = _fallback_geo(conf)
            fb['city'] = manual_city
            fb['mode'] = 'manual_fallback'
            fb['query'] = manual_city
            fb['ts'] = now.strftime(_TS_FMT)
            return fb

        # 自动定位模式：检查 6 小时缓存
        if not force and geo and geo.get('mode') == 'auto':
            gts = _parse_ts(geo.get('ts'))
            if gts and (now - gts).total_seconds() < _GEO_TTL_SECS:
                return geo

        detected = _detect_local_city_ip()
        if detected:
            hit = _geocode_city(detected)
            if hit:
                hit['mode'] = 'auto'
                hit['query'] = detected
                hit['ts'] = now.strftime(_TS_FMT)
                return hit

        if geo and geo.get('lat') is not None and geo.get('lon') is not None:
            return geo

        fb = _fallback_geo(conf)
        fb['mode'] = 'fallback'
        fb['ts'] = now.strftime(_TS_FMT)
        return fb

    def current(self, conf=None):
        """只读返回最新缓存天气快照字典，关闭或无缓存返回 None。"""
        if conf is not None and not is_enabled(conf):
            return None
        with self._lock:
            cache = _load_cache(self.data_dir)
            cur = cache.get('current')
            return dict(cur) if isinstance(cur, dict) else None

    def needs_refresh(self, conf=None, now=None):
        if not is_enabled(conf):
            return False
        now = now or datetime.now()
        with self._lock:
            cache = _load_cache(self.data_dir)
            cur = cache.get('current')
            if not isinstance(cur, dict):
                return True
            ts = _parse_ts(cur.get('ts'))
            if ts is None:
                return True
            return (now - ts).total_seconds() >= refresh_minutes(conf) * 60

    def _alert_cooldown_ok(self, cache, conf, now):
        today = now.strftime('%Y-%m-%d')
        if str(cache.get('last_alert_date') or '') == today:
            return False
        last_ts = _parse_ts(cache.get('last_alert_ts'))
        if last_ts is not None:
            cd_secs = alert_cooldown_hours(conf) * 3600.0
            if (now - last_ts).total_seconds() < cd_secs:
                return False
        return True

    def _maybe_stage_alert(self, cache, prev_kind, snap, conf, now):
        if not alert_enabled(conf):
            return
        if not (8 <= now.hour <= 22 and (now.hour < 22 or now.minute <= 30)):
            return
        if not self._alert_cooldown_ok(cache, conf, now):
            return

        kind = snap.get('kind', '')
        desc = snap.get('desc', '')
        city = snap.get('city', '')
        temp_f = _safe_float(snap.get('temp'), 0.0)
        temp = int(round(temp_f))
        apparent = _safe_float(snap.get('apparent_temp'), temp_f)
        wind = _safe_float(snap.get('wind_speed'), 0.0)

        hint = ''
        if kind in _PRECIP_KINDS and (prev_kind != kind or not prev_kind):
            if kind == 'snow':
                hint = (
                    '窗外（%s）这会儿飘起%s了（%d°C），可以顺口叮嘱他一句多穿点、'
                    '注意防滑，自然简短，像住在一起顺眼看了眼窗外，别像天气预报'
                ) % (city, desc, temp)
            elif kind == 'storm':
                hint = (
                    '窗外（%s）正在打雷下%s（%d°C），可以顺口关心一句别往外跑、'
                    '出门记得带伞，自然简短，像住在一起顺眼看了眼窗外，别像天气预报'
                ) % (city, desc, temp)
            else:
                verb = '下起' if prev_kind and prev_kind not in _PRECIP_KINDS else '在下'
                hint = (
                    '窗外（%s）%s%s了（%d°C），可以顺口关心一句出门别忘带伞或者别淋着，'
                    '自然简短，像住在一起顺眼看了眼窗外，别像天气预报'
                ) % (city, verb, desc, temp)
        elif apparent <= 3.0 and wind >= 22.0:
            hint = (
                '外面（%s）这会儿刮大风挺冷的（体感约 %d°C），可以顺口让他出门裹厚点，'
                '自然简短，别像天气预报'
            ) % (city, int(round(apparent)))

        if hint:
            self._pending_alert = hint

    def refresh(self, conf=None, force=False, now=None):
        """刷新天气缓存（受节流保护，force=True 立即拉取）。返回最新快照或 None。"""
        if not is_enabled(conf):
            return None
        now = now or datetime.now()

        with self._lock:
            cache = _load_cache(self.data_dir)
            cur = cache.get('current') if isinstance(cache.get('current'), dict) else None
            if not force and cur is not None:
                ts = _parse_ts(cur.get('ts'))
                if ts is not None and (now - ts).total_seconds() < refresh_minutes(conf) * 60:
                    return dict(cur)

        geo = self._resolve_geo(conf, cache, force=force, now=now)
        meteo = _fetch_open_meteo(geo['lat'], geo['lon'])
        if not meteo:
            return dict(cur) if cur else None

        snap = dict(meteo)
        snap['city'] = geo['city']
        snap['lat'] = round(float(geo['lat']), 4)
        snap['lon'] = round(float(geo['lon']), 4)
        snap['ts'] = now.strftime(_TS_FMT)
        snap['date'] = now.strftime('%Y-%m-%d')

        with self._lock:
            latest_cache = _load_cache(self.data_dir)
            prev_cur = latest_cache.get('current') if isinstance(latest_cache.get('current'), dict) else {}
            prev_kind = str(latest_cache.get('last_kind') or prev_cur.get('kind') or '')
            latest_cache['geo'] = geo
            latest_cache['current'] = snap
            latest_cache['last_kind'] = snap['kind']
            self._maybe_stage_alert(latest_cache, prev_kind, snap, conf, now)
            try:
                _atomic_write(_cache_path(self.data_dir), latest_cache)
            except Exception:
                pass
        return dict(snap)

    def consume_alert_hint(self, conf=None, now=None):
        """消费一次待发送的变天提醒；已消费或无提醒返回 ''。"""
        if not is_enabled(conf) or not alert_enabled(conf):
            return ''
        now = now or datetime.now()
        with self._lock:
            hint = self._pending_alert
            if not hint:
                return ''
            cache = _load_cache(self.data_dir)
            if not self._alert_cooldown_ok(cache, conf, now):
                self._pending_alert = None
                return ''
            self._pending_alert = None
            cache['last_alert_ts'] = now.strftime(_TS_FMT)
            cache['last_alert_date'] = now.strftime('%Y-%m-%d')
            try:
                _atomic_write(_cache_path(self.data_dir), cache)
            except Exception:
                pass
            return hint

    def context_line(self, conf=None, snap=None, now=None):
        """主对话极简现场天气背景（失效/过旧时返回 ''；即使显式传入 snap 也强制校验 3h 新鲜度）。"""
        cur = snap if isinstance(snap, dict) else self.current(conf)
        if not cur:
            return ''
        return context_line(self.data_dir, conf, snap=cur, now=now)


def _fresh_cached_snap(data_dir, conf=None, max_age_hours=3.0, now=None):
    if not data_dir or not is_enabled(conf):
        return None
    cache = _load_cache(data_dir)
    cur = cache.get('current')
    if not _is_snap_fresh(cur, max_age_hours=max_age_hours, now=now):
        return None
    return cur


def fresh_snapshot(data_dir, conf=None, max_age_hours=3.0, now=None):
    """纯只读获取 3 小时新鲜窗内的当地天气快照（含 temp/kind/desc/wind_speed 等字段）。"""
    return _fresh_cached_snap(data_dir, conf=conf, max_age_hours=max_age_hours, now=now)


def context_line(data_dir, conf=None, snap=None, now=None):
    """供主对话上下文使用的当地实时天气提示（强制校验 3 小时新鲜窗口与安全温度解析）。"""
    if not is_enabled(conf):
        return ''
    if isinstance(snap, dict):
        cur = snap if _is_snap_fresh(snap, max_age_hours=3.0, now=now) else None
    else:
        cur = _fresh_cached_snap(data_dir, conf, max_age_hours=3.0, now=now)
    if not cur:
        return ''
    city = str(cur.get('city') or '').strip()
    desc = str(cur.get('desc') or '').strip()
    if not desc:
        return ''
    temp_f = _safe_float(cur.get('temp'), None)
    loc = ('（%s）' % city) if city else ''
    if temp_f is not None:
        return '窗外当地天气%s：%s，%d°C（仅作自然背景，别刻意播报，聊到出门或冷暖时自然带一句）' % (
            loc, desc, int(round(temp_f)))
    return '窗外当地天气%s：%s（仅作自然背景，别刻意播报，聊到出门或冷暖时自然带一句）' % (
        loc, desc)


def proactive_bg_line(data_dir, conf=None, now=None):
    """供主动搭话使用的轻量天气背景。"""
    if not is_enabled(conf):
        return ''
    cur = _fresh_cached_snap(data_dir, conf, max_age_hours=3.0, now=now)
    if not cur:
        return ''
    city = str(cur.get('city') or '').strip()
    desc = str(cur.get('desc') or '').strip()
    if not desc:
        return ''
    temp_f = _safe_float(cur.get('temp'), None)
    loc = ('（%s）' % city) if city else ''
    if temp_f is not None:
        return '当地此刻天气%s：%s，%d°C（问候或闲聊时若下雨或天冷可顺口叮嘱一句，没必要硬提）' % (
            loc, desc, int(round(temp_f)))
    return '当地此刻天气%s：%s（问候或闲聊时若下雨或天冷可顺口叮嘱一句，没必要硬提）' % (
        loc, desc)


def diary_line(data_dir, date_str):
    """供每日日记使用的当日真实天气记录（仅当缓存日期等于 date_str 时返回）。"""
    if not data_dir or not date_str:
        return ''
    cache = _load_cache(data_dir)
    cur = cache.get('current')
    if not isinstance(cur, dict):
        return ''
    if str(cur.get('date') or '') != str(date_str):
        return ''
    city = str(cur.get('city') or '').strip()
    desc = str(cur.get('desc') or '').strip()
    if not desc:
        return ''
    tmin = _safe_float(cur.get('temp_min'), None)
    tmax = _safe_float(cur.get('temp_max'), None)
    loc = ('（%s）' % city) if city else ''
    if tmin is not None and tmax is not None:
        return '当地天气%s：%s，%d~%d°C' % (
            loc, desc, int(round(tmin)), int(round(tmax)))
    temp_f = _safe_float(cur.get('temp'), None)
    if temp_f is not None:
        return '当地天气%s：%s，%d°C' % (loc, desc, int(round(temp_f)))
    return '当地天气%s：%s' % (loc, desc)
