import os
from pathlib import Path
from . import config
from .media import ff
from .sources import videos
from .state import State
from .util import ROOT, log

def main():
    st = State(Path(os.getenv('STATE_DIR', ROOT / 'data')))
    rd = videos.reddit(st)
    log(f'Reddit: кандидатов {len(rd)}')
    for v in rd[:12]:
        log(f"  {v['channel']} | {v['duration']} с | ↑{v['likes']} | {v['title'][:70]}")
    out = Path(os.getenv('RUNNER_TEMP', '.')) / 'srccheck'
    ok = 0
    for v in sorted(rd, key=lambda x: -x['likes'])[:3]:
        try:
            f = videos.download(v['url'], out / v['key'].replace(':', '_'))
            info = ff.probe(f)
            ok += 1
            log(f"скачано: {v['url']} → {info['w']}×{info['h']}, {info['duration']:.0f} с, звук {info['audio']}")
        except Exception as e:
            log(f"не скачано: {v['url']}: {str(e)[:200]}")
    log(f'итог: скачано {ok} из {min(3, len(rd))}')
if __name__ == '__main__':
    main()
