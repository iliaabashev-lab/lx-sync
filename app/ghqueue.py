import base64
import datetime as dt
import re
import time
from pathlib import Path
import requests
from .seal import seal_json, unseal_json
KIND_CODE = {'post': 'a', 'reel': 'b', 'raw': 'r'}
CODE_KIND = {v: k for k, v in KIND_CODE.items()}
API = 'https://api.github.com'

class GitHub:

    def __init__(self, repo: str, token: str):
        if not repo or not token:
            raise RuntimeError('нужны GH_REPO (владелец/имя) и токен GitHub')
        self.repo = repo
        self.s = requests.Session()
        self.s.headers.update({'Authorization': f'Bearer {token}', 'Accept': 'application/vnd.github+json', 'X-GitHub-Api-Version': '2022-11-28'})

    def _req(self, method, url, ok=(200, 201, 204), **kw):
        kw.setdefault('timeout', 60)
        for attempt in range(4):
            r = self.s.request(method, url, **kw)
            if r.status_code in ok:
                return r
            if r.status_code in (502, 503, 504) or (r.status_code == 403 and 'rate limit' in r.text.lower()):
                time.sleep(5 * (attempt + 1))
                continue
            raise RuntimeError(f"GitHub {method} {url.split('?')[0]} → {r.status_code}: {r.text[:300]}")
        raise RuntimeError(f'GitHub {method} {url} не ответил после повторов')

    def queue_release(self, tag: str) -> dict:
        r = self.s.get(f'{API}/repos/{self.repo}/releases/tags/{tag}', timeout=30)
        if r.status_code == 200:
            return r.json()
        if r.status_code != 404:
            raise RuntimeError(f'GitHub релиз {tag}: {r.status_code} {r.text[:200]}')
        return self._req('POST', f'{API}/repos/{self.repo}/releases', json={'tag_name': tag, 'name': tag, 'prerelease': True, 'body': ''}).json()

    def list_assets(self, release: dict) -> list:
        out, page = ([], 1)
        while True:
            r = self._req('GET', f"{API}/repos/{self.repo}/releases/{release['id']}/assets", params={'per_page': 100, 'page': page})
            chunk = r.json()
            out += chunk
            if len(chunk) < 100:
                return out
            page += 1

    def upload_asset(self, release: dict, path: Path, name: str) -> dict:
        url = f"https://uploads.github.com/repos/{self.repo}/releases/{release['id']}/assets"
        with open(path, 'rb') as f:
            return self._req('POST', url, params={'name': name}, data=f, headers={'Content-Type': 'application/octet-stream'}, timeout=900).json()

    def delete_asset(self, asset_id: int):
        self._req('DELETE', f'{API}/repos/{self.repo}/releases/assets/{asset_id}', ok=(204, 404))

    def download_asset(self, asset: dict, dest: Path) -> Path:
        r = self._req('GET', asset['url'], headers={'Accept': 'application/octet-stream'}, stream=True, timeout=300)
        with open(dest, 'wb') as f:
            for chunk in r.iter_content(1 << 16):
                f.write(chunk)
        return dest

    def put_text(self, path: str, text: str, message: str='update'):
        r = self.s.get(f'{API}/repos/{self.repo}/contents/{path}', timeout=30)
        body = {'message': message, 'content': base64.b64encode(text.encode()).decode()}
        if r.status_code == 200:
            body['sha'] = r.json()['sha']
        self._req('PUT', f'{API}/repos/{self.repo}/contents/{path}', json=body)

    def read_json(self, path: str, default=None):
        r = self.s.get(f'{API}/repos/{self.repo}/contents/{path}', timeout=30)
        if r.status_code == 404:
            return (default, None)
        if r.status_code != 200:
            raise RuntimeError(f'GitHub чтение {path}: {r.status_code}')
        d = r.json()
        raw = base64.b64decode(d['content'])
        return (unseal_json(raw) if len(raw) > 16 else default, d['sha'])

    def update_json(self, path: str, mutate, message: str='update', default=None):
        for _ in range(5):
            data, sha = self.read_json(path, default)
            data = mutate(data)
            body = {'message': message, 'content': base64.b64encode(seal_json(data)).decode()}
            if sha:
                body['sha'] = sha
            r = self.s.put(f'{API}/repos/{self.repo}/contents/{path}', json=body, timeout=30)
            if r.status_code in (200, 201):
                return data
            if r.status_code not in (409, 422):
                raise RuntimeError(f'GitHub запись {path}: {r.status_code} {r.text[:200]}')
            time.sleep(3)
        raise RuntimeError(f'не удалось записать {path}: конфликт версий')
NAME_RE = re.compile('^(\\d{10})([abr])([0-9a-f]{8})\\.bin$')

def asset_name(kind: str, built: dt.datetime, pid: str) -> str:
    return f"{built.strftime('%y%m%d%H%M')}{KIND_CODE[kind]}{pid}.bin"

def parse_asset_name(name: str):
    m = NAME_RE.match(name)
    if not m:
        return None
    built = dt.datetime.strptime(m.group(1), '%y%m%d%H%M').replace(tzinfo=dt.timezone.utc)
    return (CODE_KIND[m.group(2)], built, m.group(3))
