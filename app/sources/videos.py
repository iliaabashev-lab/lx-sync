import datetime as dt
import math
import os
import re
from pathlib import Path
import requests
from .. import config, prompts
from ..util import UA, get, hours_since, log, parse_iso, utcnow
YT = 'https://www.googleapis.com/youtube/v3'

def _iso_duration(s: str) -> int:
    m = re.fullmatch('P(?:(\\d+)D)?T?(?:(\\d+)H)?(?:(\\d+)M)?(?:(\\d+)S)?', s or '')
    if not m:
        return 0
    d, h, mi, se = (int(x or 0) for x in m.groups())
    return d * 86400 + h * 3600 + mi * 60 + se

def youtube(state, queries=None, max_age_h=None, limit_per_query=25, channels=None) -> list:
    key = os.getenv('YOUTUBE_API_KEY')
    if not key:
        log('YOUTUBE_API_KEY не задан: YouTube пропущен')
        return []
    max_age_h = max_age_h or config.VIDEO_MEGA_MAX_AGE_H
    after = (utcnow() - dt.timedelta(hours=max_age_h)).strftime('%Y-%m-%dT%H:%M:%SZ')
    ids = []
    searches = [{'q': q} for q in queries or config.YOUTUBE_QUERIES] if channels is None else [{'channelId': c, 'order': 'date'} for c in channels]
    for extra in searches:
        q = extra.get('q') or extra.get('channelId')
        r = get(f'{YT}/search', params={'part': 'id', 'type': 'video', 'order': 'viewCount', 'publishedAfter': after, 'videoDuration': 'short', 'maxResults': limit_per_query, 'key': key, **extra})
        if r.status_code != 200:
            log(f'YouTube поиск «{q}»: {r.status_code} {r.text[:150]}')
            if 'quota' in r.text.lower():
                break
            continue
        ids += [it['id']['videoId'] for it in r.json().get('items', []) if it.get('id', {}).get('videoId')]
    ids = [i for i in dict.fromkeys(ids) if not state.is_seen(f'yt:{i}')]
    out = []
    for i in range(0, len(ids), 50):
        r = get(f'{YT}/videos', params={'part': 'snippet,statistics,contentDetails', 'id': ','.join(ids[i:i + 50]), 'key': key})
        if r.status_code != 200:
            log(f'YouTube videos: {r.status_code}')
            continue
        for v in r.json().get('items', []):
            sn, stt = (v['snippet'], v.get('statistics', {}))
            out.append({'key': f"yt:{v['id']}", 'platform': 'youtube', 'url': f"https://www.youtube.com/watch?v={v['id']}", 'title': sn.get('title', ''), 'description': sn.get('description', '')[:500], 'channel': sn.get('channelTitle', ''), 'published': sn.get('publishedAt'), 'duration': _iso_duration(v.get('contentDetails', {}).get('duration')), 'views': int(stt.get('viewCount', 0)), 'likes': int(stt.get('likeCount', 0)), 'comments': int(stt.get('commentCount', 0))})
    log(f'YouTube: {len(out)} роликов')
    return out

def youtube_official(state) -> list:
    key = os.getenv('YOUTUBE_API_KEY')
    if not key:
        return []
    known = state.farm.setdefault('yt_channels', {})
    for name in config.OFFICIAL_CHANNELS:
        if name in known:
            continue
        r = get(f'{YT}/search', params={'part': 'snippet', 'q': name, 'type': 'channel', 'maxResults': 1, 'key': key})
        items = r.json().get('items', []) if r.status_code == 200 else []
        title = (items[0]['snippet'].get('channelTitle', '') if items else '').lower()
        known[name] = items[0]['snippet']['channelId'] if items and name.split()[0].lower() in title else ''
    ids = [c for c in known.values() if c]
    log(f'официальные каналы YouTube: {len(ids)}')
    out = youtube(state, max_age_h=30 * 24, limit_per_query=5, channels=ids) if ids else []
    for v in out:
        v['official'] = True
    return out

def reddit(state) -> list:
    cid, secret = (os.getenv('REDDIT_CLIENT_ID'), os.getenv('REDDIT_CLIENT_SECRET'))
    if not cid or not secret:
        log('REDDIT_CLIENT_ID не задан: Reddit пропущен')
        return []
    ua = 'robofarm/1.0 (content research)'
    try:
        tok = requests.post('https://www.reddit.com/api/v1/access_token', auth=(cid, secret), data={'grant_type': 'client_credentials'}, headers={'User-Agent': ua}, timeout=20).json()['access_token']
    except (requests.RequestException, KeyError, ValueError) as e:
        log(f'Reddit токен: {e}')
        return []
    out = []
    for sub in config.REDDIT_SUBS:
        r = get(f'https://oauth.reddit.com/r/{sub}/top', params={'t': 'week', 'limit': 60}, headers={'Authorization': f'bearer {tok}', 'User-Agent': ua})
        if r.status_code != 200:
            log(f'Reddit r/{sub}: {r.status_code}')
            continue
        for ch in r.json().get('data', {}).get('children', []):
            p = ch['data']
            vid = (p.get('media') or {}).get('reddit_video') or {}
            if not p.get('is_video') or not vid or p.get('over_18'):
                continue
            if not config.TOPIC_RE.search(p.get('title', '')):
                continue
            key = f"rd:{p['id']}"
            if state.is_seen(key):
                continue
            ups = int(p.get('ups', 0))
            out.append({'key': key, 'platform': 'reddit', 'url': 'https://www.reddit.com' + p['permalink'], 'title': p.get('title', ''), 'description': '', 'channel': f'r/{sub}', 'published': dt.datetime.fromtimestamp(p['created_utc'], dt.timezone.utc).isoformat(), 'duration': int(vid.get('duration', 0)), 'views': ups * 30, 'likes': ups, 'comments': int(p.get('num_comments', 0))})
    log(f'Reddit: {len(out)} роликов')
    return out

def rank(videos: list) -> list:
    keep = []
    for v in videos:
        if not config.REEL_MIN_SEC <= v['duration'] <= config.REEL_MAX_SEC:
            continue
        about = f"{v.get('title', '')} {v.get('description', '')[:300]}"
        if not config.REEL_SUBJECT_RE.search(about):
            continue
        age = max(1.0, hours_since(parse_iso(v['published'])))
        mega = v['views'] >= config.VIDEO_MEGA_MIN_VIEWS or v.get('trend')
        fresh_official = v.get('official') and age <= 30 * 24
        if age > config.VIDEO_MAX_AGE_H and (not (mega and age <= config.VIDEO_MEGA_MAX_AGE_H)) and (not fresh_official):
            continue
        velocity = v['views'] / age
        engagement = (v['likes'] + 3 * v['comments']) / max(1, v['views'])
        official = any((b in v['channel'].lower() for b in config.OFFICIAL_SOURCES))
        freshness = 1.0 if age <= 24 else 0.8 if age <= 72 else 0.5
        v['age_h'] = round(age, 1)
        v['score'] = round(math.log10(velocity + 10) * (1 + min(engagement, 0.15) * 4) * freshness * (1.25 if official else 1.0) * (1.6 if config.HUMANOID_RE.search(about) else 1.0) * (2.0 if v.get('official') else 1.0), 3)
        keep.append(v)
    return sorted(keep, key=lambda v: -v['score'])

def classify(llm, videos: list) -> list:
    if not videos:
        return []
    items = '\n'.join((f"{i}. id={v['key']} | канал: {v['channel']} | {v['title']} | {v['description'][:160]}" for i, v in enumerate(videos, 1)))
    try:
        res = llm.chat(prompts.VOICE, prompts.CLASSIFY_VIDEOS.format(items=items), temperature=0.2)
        verdict = {x['id']: x for x in res.get('videos', []) if isinstance(x, dict) and 'id' in x}
    except Exception as e:
        log(f'классификация роликов не удалась: {e}')
        return [v for v in videos if any((b in v['channel'].lower() for b in config.OFFICIAL_SOURCES))]
    out = []
    for v in videos:
        x = verdict.get(v['key'])
        if not x or not x.get('real') or float(x.get('score', 0)) < 6:
            continue
        v['speech_likely'] = bool(x.get('speech'))
        v['kind'] = 'fun' if x.get('kind') == 'fun' else 'science'
        v['subs_likely'] = bool(x.get('subs'))
        v['score'] = round(v['score'] * (0.5 + float(x['score']) / 10) * (0.6 if v['subs_likely'] else 1.0), 3)
        out.append(v)
    return sorted(out, key=lambda v: -v['score'])

def download(url: str, folder: Path, max_sec=None) -> Path:
    import yt_dlp
    folder.mkdir(parents=True, exist_ok=True)
    opts = {'format': 'bv*[height<=1920][ext=mp4]+ba[ext=m4a]/b[ext=mp4]/bv*+ba/b', 'outtmpl': str(folder / 'src.%(ext)s'), 'merge_output_format': 'mp4', 'quiet': True, 'no_warnings': True, 'noplaylist': True, 'max_filesize': 200 * 1024 * 1024, 'socket_timeout': 30, 'retries': 2, 'http_headers': {'User-Agent': UA}}
    if os.getenv('FFMPEG_DIR'):
        opts['ffmpeg_location'] = os.getenv('FFMPEG_DIR')
    cookies = os.getenv('YT_COOKIES_FILE')
    if cookies and Path(cookies).exists() and ('youtube.com' in url):
        opts['cookiefile'] = cookies
    if max_sec:
        opts['download_ranges'] = yt_dlp.utils.download_range_func(None, [(0, max_sec)])
    with yt_dlp.YoutubeDL(opts) as ydl:
        ydl.download([url])
    files = sorted(folder.glob('src.*'), key=lambda p: p.stat().st_size, reverse=True)
    files = [f for f in files if f.suffix in ('.mp4', '.mkv', '.webm', '.mov')]
    if not files:
        raise RuntimeError(f'yt-dlp ничего не скачал: {url}')
    return files[0]
