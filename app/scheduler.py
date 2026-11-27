import random
PEAKS = [(0, 12 * 60, 0.5), (12 * 60, 14 * 60 + 30, 1.25), (14 * 60 + 30, 18 * 60, 0.7), (18 * 60, 22 * 60 + 30, 1.5), (22 * 60 + 30, 24 * 60, 0.6)]

def interleave(n_post: int, n_reel: int, rng: random.Random, first: str=None) -> list:
    out, kinds = ([], {'post': n_post, 'reel': n_reel})
    turn = first or rng.choice(['post', 'reel']) if n_post and n_reel else 'post' if n_post else 'reel'
    while kinds['post'] + kinds['reel']:
        if kinds[turn] == 0:
            turn = 'reel' if turn == 'post' else 'post'
        out.append(turn)
        kinds[turn] -= 1
        turn = 'reel' if turn == 'post' else 'post'
    return out

def _segments(window: tuple) -> list:
    segs = []
    for a, b, w in PEAKS:
        lo, hi = (max(a, window[0]), min(b, window[1]))
        if hi > lo:
            segs.append((lo, hi, w))
    return segs or [(window[0], window[1], 1.0)]

def _at_mass(segs: list, u: float) -> float:
    total = sum(((b - a) * w for a, b, w in segs))
    left = u * total
    for a, b, w in segs:
        mass = (b - a) * w
        if left <= mass:
            return a + left / w
        left -= mass
    return segs[-1][1] - 1

def gap_for(n: int) -> int:
    return max(60, 600 // max(1, n))

def _not_round(at: int, rng: random.Random, window: tuple) -> int:
    if at % 5 == 0:
        at += rng.choice([-2, -1, 1, 2])
    return min(max(at, window[0] + 1), window[1] - 2)

def plan_day(n_post: int, n_reel: int, window: tuple, rng: random.Random, first: str=None, min_gap: int=None) -> list:
    kinds = interleave(n_post, n_reel, rng, first)
    if not kinds:
        return []
    segs = _segments(window)
    n = len(kinds)
    gap = gap_for(n) if min_gap is None else min_gap
    times = []
    for _ in range(80):
        times = sorted((_not_round(int(_at_mass(segs, (i + rng.uniform(0.2, 0.8)) / n)), rng, window) for i in range(n)))
        if all((b - a >= gap for a, b in zip(times, times[1:]))):
            break
    else:
        step = (window[1] - window[0]) / n
        j = max(0.0, (step - gap - 6) / 2)
        times = [_not_round(int(window[0] + step * (i + 0.5) + rng.uniform(-j, j)), rng, window) for i in range(n)]
    return [{'at': t, 'kind': k, 'status': 'pending'} for t, k in zip(times, kinds)]
LIVE = ('pending', 'scheduled', 'done')

def over_quota(plan: list, n_post: int, n_reel: int, now_at: int=-1) -> list:
    out = []
    for kind, limit in (('post', n_post), ('reel', n_reel)):
        mine = [s for s in plan if s.get('real_kind', s['kind']) == kind and s['status'] in LIVE]
        movable = sorted((s for s in mine if s['status'] != 'done' and s['at'] > now_at), key=lambda s: s['at'], reverse=True)
        out += movable[:max(0, len(mine) - max(0, limit))]
    return out
