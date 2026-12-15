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
        from .media.foreign_reel import audio_bursts
        log(f'щелчки в звуке: {audio_bursts(reel)}')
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
