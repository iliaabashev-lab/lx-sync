import datetime as dt
import math
import os
import requests
from .. import config
from ..util import log, msk_today, parse_iso, utcnow
ACTOR = 'apify~instagram-hashtag-scraper'
TAGS = ['robot', 'humanoidrobot', 'robotics', 'unitree', 'bostondynamics', 'robotdog', 'роботы', 'робототехника', 'airobot', 'humanoid', 'teslaoptimus', 'figureai']
PER_TAG = 15
TAGS_PER_DAY = 3
MONTH_CAP = 1700

def rank_items(items: list, now: dt.datetime, seen=lambda key: False) -> list:
    out = []
    for it in items:
        if not isinstance(it, dict) or (it.get('productType') != 'clips' and it.get('type') != 'Video'):
            continue
        code = it.get('shortCode') or it.get('id')
        caption = str(it.get('caption') or '')
        if not code or not it.get('timestamp') or seen(f'ig:{code}'):
            continue
        if not config.TOPIC_RE.search(caption + ' ' + ' '.join(it.get('hashtags') or [])):
            continue
        age_h = max(1.0, (now - parse_iso(it['timestamp'])).total_seconds() / 3600)
        if age_h > config.VIDEO_MEGA_MAX_AGE_H:
            continue
        plays = int(it.get('videoPlayCount') or it.get('igPlayCount') or it.get('videoViewCount') or 0)
        likes, comments = (int(it.get('likesCount') or 0), int(it.get('commentsCount') or 0))
        if plays < 10000:
            continue
        velocity = plays / age_h
        engagement = (likes + 3 * comments) / max(1, plays)
        out.append({'key': f'ig:{code}', 'url': it.get('url', ''), 'owner': it.get('ownerUsername', ''), 'caption': caption[:500], 'plays': plays, 'likes': likes, 'comments': comments, 'age_h': round(age_h, 1), 'score': round(math.log10(velocity + 10) * (1 + min(engagement, 0.15) * 4), 3)})
    return sorted(out, key=lambda x: -x['score'])

def trending(state, limit: int=8) -> list:
    token = os.getenv('APIFY_TOKEN')
    if not token:
        log('APIFY_TOKEN не задан: радар трендов Instagram пропущен')
        return []
    month = msk_today().strftime('%Y-%m')
    book = state.farm.setdefault('apify', {})
    used = int(book.get(month, 0))
    if used + TAGS_PER_DAY * PER_TAG > MONTH_CAP:
        log(f'радар Instagram: месячный лимит Apify исчерпан ({used})')
        return []
    start = msk_today().toordinal() * TAGS_PER_DAY % len(TAGS)
    tags = [TAGS[(start + i) % len(TAGS)] for i in range(TAGS_PER_DAY)]
    try:
        r = requests.post(f'https://api.apify.com/v2/acts/{ACTOR}/run-sync-get-dataset-items', params={'timeout': 240}, headers={'Authorization': f'Bearer {token}'}, json={'hashtags': tags, 'resultsType': 'reels', 'resultsLimit': PER_TAG}, timeout=300)
    except requests.RequestException as e:
        log(f'радар Instagram: {e}')
        return []
    if r.status_code >= 300:
        log(f'радар Instagram: Apify {r.status_code} {r.text[:200]}')
        return []
    items = r.json() if r.content else []
    book[month] = used + len(items)
    state.farm['apify'] = {k: v for k, v in book.items() if k >= (msk_today() - dt.timedelta(days=62)).strftime('%Y-%m')}
    ranked = rank_items(items, utcnow(), state.is_seen)
    for t in ranked[:limit]:
        state.mark(t['key'])
    log(f"радар Instagram ({', '.join(tags)}): получено {len(items)}, свежих вирусных {len(ranked)}")
    return ranked[:limit]
