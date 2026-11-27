import calendar
import datetime as dt
import html
import math
import re
from urllib.parse import urlsplit
import feedparser
import trafilatura
from .. import config
from ..util import get, hours_since, log
WORD_RE = re.compile('[a-zа-яё0-9]{3,}', re.I)
STOP = {'the', 'and', 'for', 'with', 'that', 'this', 'from', 'its', 'new', 'has', 'have', 'will', 'are', 'was', 'robot', 'robots', 'robotics', 'humanoid', 'humanoids', 'как', 'что', 'для', 'это', 'робот', 'роботы'}

def _clean(s: str) -> str:
    return re.sub('\\s+', ' ', html.unescape(re.sub('<[^>]+>', ' ', s or ''))).strip()

def canonical(url: str) -> str:
    p = urlsplit(url)
    return f"{p.netloc.lower().removeprefix('www.')}{p.path.rstrip('/')}"

def _tokens(s: str) -> set:
    return {w.lower() for w in WORD_RE.findall(s)} - STOP

def fetch_items(state) -> list:
    items = []
    for url in config.RSS_FEEDS:
        try:
            r = get(url, timeout=20)
            if r.status_code != 200:
                log(f'RSS {r.status_code}: {url}')
                continue
            feed = feedparser.parse(r.content)
        except Exception as e:
            log(f'RSS ошибка {url}: {e}')
            continue
        source = _clean(feed.feed.get('title', '')) or urlsplit(url).netloc
        for e in feed.entries[:80]:
            t = e.get('published_parsed') or e.get('updated_parsed')
            if not t or not e.get('link'):
                continue
            published = dt.datetime.fromtimestamp(calendar.timegm(t), dt.timezone.utc)
            age = hours_since(published)
            if age > config.NEWS_HARD_MAX_AGE_H:
                continue
            title, summary = (_clean(e.get('title', '')), _clean(e.get('summary', ''))[:600])
            if not config.TOPIC_RE.search(f'{title} {summary}'):
                continue
            key = 'news:' + canonical(e.link)
            if state.is_seen(key):
                continue
            items.append({'key': key, 'url': e.link, 'title': title, 'summary': summary, 'source': source, 'published': published.isoformat(), 'age_h': round(age, 1)})
    log(f'RSS: {len(items)} свежих материалов по теме')
    return items

def cluster(items: list) -> list:
    clusters = []
    for it in sorted(items, key=lambda x: x['age_h']):
        tok = _tokens(it['title'])
        best, best_sim = (None, 0.0)
        for c in clusters:
            inter = len(tok & c['tokens'])
            sim = inter / max(1, len(tok | c['tokens']))
            if (sim >= 0.3 or inter >= 3) and sim > best_sim:
                best, best_sim = (c, sim)
        if best:
            best['items'].append(it)
            best['tokens'] |= tok
        else:
            clusters.append({'items': [it], 'tokens': set(tok)})
    for c in clusters:
        sources = {i['source'] for i in c['items']}
        age = min((i['age_h'] for i in c['items']))
        text = ' '.join((i['title'] + ' ' + i['summary'] for i in c['items'])).lower()
        brand = any((b in text for b in config.OFFICIAL_SOURCES))
        fresh = 1.0 if age <= 24 else 0.7 if age <= config.NEWS_MAX_AGE_H else 0.25
        c['score'] = round((1 + math.log2(len(sources))) * fresh * (1.3 if brand else 1.0), 3)
        c['age_h'] = age
        del c['tokens']
    return sorted(clusters, key=lambda c: -c['score'])

def extract(url: str) -> dict:
    try:
        r = get(url, timeout=25)
        if r.status_code != 200:
            return {'text': '', 'image': None}
        page = r.text
    except Exception as e:
        log(f'статья недоступна {url}: {e}')
        return {'text': '', 'image': None}
    text = trafilatura.extract(page, include_comments=False, include_tables=False, favor_precision=True) or ''
    image = None
    meta = trafilatura.extract_metadata(page)
    if meta is not None and getattr(meta, 'image', None):
        image = meta.image
    if not image:
        m = re.search('<meta[^>]+property=["\\\']og:image["\\\'][^>]+content=["\\\']([^"\\\']+)', page)
        image = m.group(1) if m else None
    return {'text': text[:6000], 'image': image}
