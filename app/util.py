import datetime as dt
import hashlib
import json
import os
import re
import subprocess
import sys
import time
from pathlib import Path
import requests
from . import config
ROOT = Path(__file__).resolve().parent.parent
UA = 'Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0 Safari/537.36'

def log(*parts):
    print(time.strftime('%H:%M:%S'), *parts, flush=True)

def utcnow() -> dt.datetime:
    return dt.datetime.now(dt.timezone.utc)

def msk_now() -> dt.datetime:
    return utcnow() + dt.timedelta(hours=config.MSK_OFFSET_H)

def msk_today() -> dt.date:
    return msk_now().date()

def parse_iso(s: str) -> dt.datetime:
    d = dt.datetime.fromisoformat(s.replace('Z', '+00:00'))
    return d if d.tzinfo else d.replace(tzinfo=dt.timezone.utc)

def hours_since(d: dt.datetime) -> float:
    return max(0.0, (utcnow() - d).total_seconds() / 3600)

def short_hash(s: str, n: int=8) -> str:
    return hashlib.sha1(s.encode('utf-8')).hexdigest()[:n]

def slug(s: str, n: int=40) -> str:
    s = re.sub('[^a-z0-9]+', '-', s.lower()).strip('-')
    return s[:n] or 'x'

def jload(path, default=None):
    p = Path(path)
    if not p.exists():
        return default
    return json.loads(p.read_text('utf-8'))

def jsave(path, data):
    p = Path(path)
    p.parent.mkdir(parents=True, exist_ok=True)
    tmp = p.with_suffix(p.suffix + '.tmp')
    tmp.write_text(json.dumps(data, ensure_ascii=False, indent=1), 'utf-8')
    tmp.replace(p)
_session = None

def http() -> requests.Session:
    global _session
    if _session is None:
        _session = requests.Session()
        _session.headers['User-Agent'] = UA
    return _session

def get(url, **kw):
    kw.setdefault('timeout', 25)
    last = None
    for attempt in range(3):
        try:
            r = http().get(url, **kw)
            if r.status_code < 500:
                return r
            last = RuntimeError(f'{r.status_code} {url}')
        except requests.RequestException as e:
            last = e
        time.sleep(2 + attempt * 3)
    raise last

def download(url, dest, max_mb=25) -> Path:
    dest = Path(dest)
    with http().get(url, stream=True, timeout=30) as r:
        r.raise_for_status()
        size = 0
        with open(dest, 'wb') as f:
            for chunk in r.iter_content(1 << 16):
                size += len(chunk)
                if size > max_mb * 1024 * 1024:
                    raise RuntimeError(f'файл больше {max_mb} МБ: {url}')
                f.write(chunk)
    return dest

def run(cmd, timeout=600) -> str:
    r = subprocess.run([str(c) for c in cmd], capture_output=True, text=True, encoding='utf-8', errors='replace', timeout=timeout)
    if r.returncode != 0:
        raise RuntimeError(f'{Path(str(cmd[0])).name} код {r.returncode}: {r.stderr[-1500:]}')
    return r.stdout

def notify(text: str):
    token, chat = (os.getenv('TG_BOT_TOKEN'), os.getenv('TG_CHAT_ID'))
    log('[уведомление]', text)
    if not token or not chat:
        return
    try:
        requests.post(f'https://api.telegram.org/bot{token}/sendMessage', json={'chat_id': chat, 'text': text[:4000], 'disable_web_page_preview': True}, timeout=15)
    except requests.RequestException as e:
        print('Telegram недоступен:', e, file=sys.stderr)
