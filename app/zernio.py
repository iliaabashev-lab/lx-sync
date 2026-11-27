import mimetypes
import os
import time
from pathlib import Path
import requests
API = 'https://zernio.com/api/v1'
TZ = 'Europe/Moscow'

class ZernioError(RuntimeError):
    pass

class Zernio:

    def __init__(self, key: str=None):
        self.key = key or os.getenv('ZERNIO_API_KEY')
        if not self.key:
            raise ZernioError('не задан секрет ZERNIO_API_KEY')
        self.s = requests.Session()
        self.s.headers['Authorization'] = f'Bearer {self.key}'
        self._account = os.getenv('ZERNIO_ACCOUNT_ID') or None

    def _req(self, method: str, path: str, **kw):
        kw.setdefault('timeout', 60)
        for attempt in range(4):
            try:
                r = self.s.request(method, f'{API}{path}', **kw)
            except requests.RequestException as e:
                if attempt == 3:
                    raise ZernioError(f'Zernio {path}: {e}')
                time.sleep(5 * (attempt + 1))
                continue
            if r.status_code in (429, 500, 502, 503, 504) and attempt < 3:
                time.sleep(float(r.headers.get('retry-after', 5 * (attempt + 1))))
                continue
            if r.status_code >= 400:
                raise ZernioError(f'Zernio {method} {path}: {r.status_code} {r.text[:300]}')
            return r.json() if r.content else {}
        raise ZernioError(f'Zernio {path}: нет ответа')

    def account_id(self) -> str:
        if self._account:
            return self._account
        accounts = self._req('GET', '/accounts').get('accounts', [])
        insta = [a for a in accounts if str(a.get('platform', '')).lower() == 'instagram']
        if not insta:
            raise ZernioError('в Zernio не подключён Instagram: подключи аккаунт в кабинете zernio.com')
        self._account = insta[0]['_id']
        return self._account

    def upload(self, path: Path) -> dict:
        path = Path(path)
        ctype = mimetypes.guess_type(path.name)[0] or ('video/mp4' if path.suffix == '.mp4' else 'image/jpeg')
        pre = self._req('POST', '/media/presign', json={'filename': path.name, 'contentType': ctype, 'size': path.stat().st_size})
        with open(path, 'rb') as f:
            r = requests.put(pre['uploadUrl'], data=f, headers={'Content-Type': ctype}, timeout=600)
        if r.status_code >= 300:
            raise ZernioError(f'загрузка {path.name} в хранилище: {r.status_code}')
        return {'url': pre['publicUrl'], 'type': 'video' if ctype.startswith('video') else 'image'}

    def schedule(self, caption: str, media: list, when_msk: str) -> str:
        items = [self.upload(m) for m in media]
        body = {'content': caption, 'mediaItems': items, 'scheduledFor': when_msk, 'timezone': TZ, 'platforms': [{'platform': 'instagram', 'accountId': self.account_id()}]}
        post = self._req('POST', '/posts', json=body).get('post', {})
        if not post.get('_id'):
            raise ZernioError('Zernio не вернул id поста')
        return post['_id']

    def analytics(self, from_date: str, limit: int=100, pages: int=3) -> list:
        out = []
        for page in range(1, pages + 1):
            data = self._req('GET', '/analytics', params={'accountId': self.account_id(), 'fromDate': from_date, 'source': 'late', 'limit': limit, 'page': page})
            items = data.get('posts', []) or []
            out += items
            if len(items) < limit:
                break
        return out

    def delete(self, post_id: str):
        self._req('DELETE', f'/posts/{post_id}')

    def status(self, post_id: str) -> dict:
        post = self._req('GET', f'/posts/{post_id}').get('post', {})
        err = post.get('error') or post.get('errorMessage') or ''
        for p in post.get('platforms', []) or []:
            err = err or p.get('error') or p.get('errorMessage') or ''
        return {'status': str(post.get('status', '')), 'error': str(err)[:300]}
