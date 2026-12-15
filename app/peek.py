import os
import time
from pathlib import Path
from .ghqueue import GitHub
from .media import ff
from .util import download, log
from .zernio import Zernio

def main():
    pid = os.environ['PEEK_ID']
    post = Zernio()._req('GET', f'/posts/{pid}').get('post', {})
    items = post.get('mediaItems') or []
    url = next((m.get('url') for m in items if m.get('url')), None)
    log(f"пост {pid}: статус {post.get('status')}, файлов {len(items)}")
    if not url:
        log(f'в посте нет ссылки на видео: {list(post)[:20]}')
        return
    out = Path(os.getenv('RUNNER_TEMP', '.'))
    reel = out / 'peek.mp4'
    download(url, reel, max_mb=300)
    d = max(1.0, ff.probe(reel)['duration'])
    try:
        import subprocess
        import numpy as np
        raw = subprocess.run([ff.FF, '-v', 'error', '-i', str(reel), '-ac', '1', '-ar', '48000', '-f', 's16le', '-'], capture_output=True, timeout=300).stdout
        x = np.frombuffer(raw, dtype=np.int16).astype(np.float32) / 32768
        k = len(x) // 480
        db = 20 * np.log10(np.sqrt((x[:k * 480].reshape(k, 480) ** 2).mean(1)) + 1e-09)
        hp = np.diff(x, prepend=0)[:k * 480].reshape(k, 480)
        hdb = 20 * np.log10(np.sqrt((hp ** 2).mean(1)) + 1e-09)
        hits = [i / 100 for i in range(5, k - 5) if db[i] - np.median(np.r_[db[i - 5:i - 1], db[i + 2:i + 6]]) > 12 and db[i] > -45 and (hdb[i] - db[i] > -9)]
        log(f'всплески шума в звуке: {len(hits)} {hits[:12]}')
    except Exception as e:
        log(f'замер звука не удался: {str(e)[:120]}')
    jpg = out / f'preview_{int(time.time())}_{pid[-6:]}.jpg'
    ff.ffmpeg(['-i', reel, '-vf', f'fps={30 / d:.5f},scale=216:-2,tile=10x3', '-frames:v', '1', jpg])
    gh = GitHub(os.getenv('GITHUB_REPOSITORY'), os.getenv('GITHUB_TOKEN'))
    gh.upload_asset(gh.queue_release('v0'), jpg, jpg.name)
    try:
        from .seal import seal
        wav = out / 'peek.wav'
        import subprocess
        subprocess.run([ff.FF, '-v', 'error', '-y', '-i', str(reel), '-ac', '1', '-ar', '48000', str(wav)], timeout=300)
        sw = out / f'audio_{pid[-6:]}.bin'
        sw.write_bytes(seal(wav.read_bytes()))
        gh.upload_asset(gh.queue_release('v0'), sw, sw.name)
    except Exception as e:
        log(f'звук не выложен: {str(e)[:120]}')
    log(f'превью: {jpg.name}, {ff.probe(reel)}')
if __name__ == '__main__':
    main()
