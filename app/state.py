import datetime as dt
from pathlib import Path
from .seal import seal_json, unseal_json
from .util import msk_today
SEEN_KEEP_DAYS = 45
FAKE_IDS = (None, '', 'dry', 'local')

def has_real_posts(plan: list) -> bool:
    return any((s.get('status') == 'scheduled' and s.get('post_id') not in FAKE_IDS for s in plan))

def apply_control(farm: dict, control: dict) -> dict:
    control = control or {}
    start = control.get('start_date')
    if start and start != farm.get('start_date'):
        farm['start_date'] = start
        farm['plans'] = {k: v for k, v in (farm.get('plans') or {}).items() if has_real_posts(v)}
    if control.get('cancel'):
        farm['cancel'] = list(control['cancel'])
    for date, kinds in (control.get('slot_at') or {}).items():
        for s in (farm.get('plans') or {}).get(date, []):
            if s['status'] == 'pending' and s['kind'] in kinds:
                s['at'] = int(kinds[s['kind']])
    farm['move'] = control.get('move') or {}
    for key in ('paused', 'level'):
        if key in control:
            farm[key] = control[key]
    return farm

def _load(path: Path, default):
    return unseal_json(path.read_bytes()) if path.exists() and path.stat().st_size > 16 else default

class State:

    def __init__(self, root: Path):
        self.root = Path(root)
        a = _load(self.root / 'a.bin', {})
        self.farm = apply_control(a.get('farm', {}) or {}, _load(self.root / 'k.bin', {}) or {})
        self.seen = a.get('seen', {}) or {}
        self.published = _load(self.root / 'b.bin', {'items': []}) or {'items': []}

    def ensure_start(self) -> str:
        if not self.farm.get('start_date'):
            self.farm['start_date'] = msk_today().isoformat()
        return self.farm['start_date']

    def day_number(self) -> int:
        start = dt.date.fromisoformat(self.ensure_start())
        return (msk_today() - start).days + 1

    def is_seen(self, key: str) -> bool:
        return key in self.seen

    def mark(self, key: str):
        self.seen[key] = msk_today().isoformat()

    def recent_topics(self, days: int=5) -> set:
        border = (msk_today() - dt.timedelta(days=days)).isoformat()
        out = {k[6:] for k, d in self.seen.items() if k.startswith('topic:') and d >= border}
        for it in self.published.get('items', []):
            if it.get('topic_key') and str(it.get('posted_at', ''))[:10] >= border:
                out.add(it['topic_key'])
        return out

    def log_run(self, entry: dict):
        runs = self.farm.setdefault('runs', [])
        runs.append(entry)
        del runs[:-40]

    def save(self):
        border = (msk_today() - dt.timedelta(days=SEEN_KEEP_DAYS)).isoformat()
        self.seen = {k: d for k, d in self.seen.items() if d >= border}
        self.root.mkdir(parents=True, exist_ok=True)
        (self.root / 'a.bin').write_bytes(seal_json({'farm': self.farm, 'seen': self.seen}))
