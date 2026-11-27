import datetime as dt
from . import config
METRICS = ('views', 'reach', 'impressions', 'likes', 'comments', 'shares', 'saves')
FAKE_IDS = (None, '', 'dry', 'local')

def _num(n) -> str:
    return f'{int(n):,}'.replace(',', ' ')

def _msk_to_utc(when: str) -> dt.datetime:
    return dt.datetime.fromisoformat(when[:19]) - dt.timedelta(hours=config.MSK_OFFSET_H)

def _utc(stamp):
    try:
        t = dt.datetime.fromisoformat(str(stamp).replace('Z', '+00:00'))
    except ValueError:
        return None
    return t.astimezone(dt.timezone.utc).replace(tzinfo=None) if t.tzinfo else t

def attach_stats(history: list, posts: list) -> int:
    ours = [h for h in history if h.get('post_id') not in FAKE_IDS and h.get('when')]
    by_id = {h['post_id']: h for h in ours}
    done = set()
    for p in posts or []:
        a = p.get('analytics') if isinstance(p, dict) else None
        if not isinstance(a, dict) or not a:
            continue
        h = next((by_id[i] for i in (p.get('latePostId'), p.get('postId'), p.get('_id'), p.get('id')) if isinstance(i, str) and i in by_id), None)
        if h is None:
            t = _utc(p.get('publishedAt') or '')
            near = [x for x in ours if id(x) not in done and abs((_msk_to_utc(x['when']) - t).total_seconds()) <= 1200] if t else []
            h = near[0] if len(near) == 1 else None
        if h is None:
            continue
        h['stats'] = {k: int(a.get(k) or 0) for k in METRICS}
        h['stats']['er'] = round(float(a.get('engagementRate') or 0), 2)
        done.add(id(h))
    return len(done)

def value(h: dict) -> int:
    s = h.get('stats') or {}
    keys = ('views', 'reach', 'impressions') if h.get('kind') == 'reel' else ('reach', 'impressions', 'views')
    return next((s[k] for k in keys if s.get(k)), 0)

def label(h: dict) -> str:
    extra = h.get('extra') or {}
    if h.get('kind') == 'reel':
        return 'свой Reels' if extra.get('original') else 'Reels'
    return 'длинный пост' if extra.get('format') == 'long' else 'короткий пост'

def digest(history: list, today: dt.date, days: int=21) -> str:
    lo, hi = ((today - dt.timedelta(days=days)).isoformat(), (today - dt.timedelta(days=1)).isoformat())
    rows = sorted((h for h in history if h.get('stats') and lo <= h.get('when', '')[:10] < hi), key=value, reverse=True)
    if len(rows) < 4:
        return 'Статистики наших публикаций пока мало: выбирай по силе инфоповода.'
    k = min(3, len(rows) // 2)

    def show(h):
        return f"«{h.get('title', '')[:70]}» ({label(h)}, {_num(value(h))})"
    groups = {}
    for h in rows:
        groups.setdefault(label(h), []).append(value(h))
    by_format = '; '.join((f'{name}: в среднем {_num(sum(v) / len(v))} ({len(v)} шт.)' for name, v in sorted(groups.items(), key=lambda kv: -sum(kv[1]) / len(kv[1]))))
    return f"Как зашли наши публикации за 3 недели (Reels по просмотрам, посты по охвату).\nЛучше всего: {'; '.join((show(h) for h in rows[:k]))}.\nХуже всего: {'; '.join((show(h) for h in rows[-k:][::-1]))}.\nПо форматам: {by_format}.\nТемы и форматы, похожие на лучшие, ставь выше, похожие на слабые ниже. Сами истории не повторяй."

def week_summary(history: list, plans: dict, today: dt.date) -> dict:
    a, b = ((today - dt.timedelta(days=7)).isoformat(), today.isoformat())
    c = (today - dt.timedelta(days=14)).isoformat()
    slots = [s for d, plan in plans.items() if a <= d < b for s in plan]

    def vals(kind, lo, hi):
        return [value(h) for h in history if h.get('kind') == kind and h.get('stats') and (lo <= h.get('when', '')[:10] < hi)]

    def avg(v):
        return sum(v) // len(v) if v else None
    week = [h for h in history if h.get('stats') and a <= h.get('when', '')[:10] < b]
    best = max(week, key=value, default=None)
    reels = vals('reel', a, b)
    return {'done': sum((s['status'] == 'done' for s in slots)), 'failed': sum((s['status'] == 'failed' for s in slots)), 'empty': sum((s['status'] == 'pending' for s in slots)), 'n_reel': len(reels), 'reel_avg': avg(reels), 'reel_prev': avg(vals('reel', c, a)), 'post_avg': avg(vals('post', a, b)), 'post_prev': avg(vals('post', c, a)), 'best': best and {'title': best.get('title', ''), 'label': label(best), 'value': value(best)}}

def advice(day: int, level: int, s: dict, today: dt.date) -> str:
    down = max(1, level - 1)
    if s['failed'] >= 2:
        return f"Не вышло {s['failed']} публикаций. Открой в Instagram «Статус аккаунта»: если там есть ограничения, снизь норму командой norma {down}."
    if s['reel_prev'] and s['reel_avg'] is not None and (s['reel_avg'] < s['reel_prev'] * 0.5):
        tail = f'снизь норму на неделю: norma {down}.' if level > 1 else 'норма уже минимальная: поставь ферму на паузу на 2–3 дня (farm-off), потом farm-on (разгон начнётся заново).'
        return f"Просмотры Reels упали больше чем вдвое ({_num(s['reel_prev'])} → {_num(s['reel_avg'])}). Так бывает при скрытом ограничении показа: " + tail
    q = config.quota_for_day(day, level)
    for d in range(day + 1, day + 15):
        nq = config.quota_for_day(d, level)
        if (nq['post'], nq['reel']) != (q['post'], q['reel']):
            when = today + dt.timedelta(days=d - day)
            return f"Идёт разгон: с {when:%d.%m} норма сама станет {nq['post']}+{nq['reel']}."
    if level >= 5:
        return 'Норма максимальная (5+5): держи её, пока нет предупреждений.'
    if day >= 43 and s['failed'] == 0 and (s['n_reel'] >= 4) and s['reel_prev'] and (s['reel_avg'] >= s['reel_prev'] * 0.9):
        return f'Сбоев нет, просмотры Reels не падают. Если в Instagram не было предупреждений, норму можно поднять до {level + 1}+{level + 1}: norma {level + 1}.'
    return f"Держи норму {q['post']}+{q['reel']}."

def weekly_report(history: list, plans: dict, today: dt.date, day: int, level: int) -> str:
    s = week_summary(history, plans, today)
    q = config.quota_for_day(day, level)
    lines = [f"Ферма роботов, итоги недели (день {day}, норма {q['post']}+{q['reel']}).", f"Вышло публикаций: {s['done']}" + (f", не вышло: {s['failed']}" if s['failed'] else '') + (f", пустых слотов (не хватило материала): {s['empty']}" if s['empty'] else '') + '.']
    if s['reel_avg'] is not None:
        lines.append(f"Reels: в среднем {_num(s['reel_avg'])} просмотров" + (f", неделей раньше {_num(s['reel_prev'])}" if s['reel_prev'] is not None else '') + '.')
    if s['post_avg'] is not None:
        lines.append(f"Посты: средний охват {_num(s['post_avg'])}" + (f", неделей раньше {_num(s['post_prev'])}" if s['post_prev'] is not None else '') + '.')
    if s['best']:
        lines.append(f"Лучшее: «{s['best']['title'][:70]}» ({s['best']['label']}, {_num(s['best']['value'])}).")
    if s['reel_avg'] is None and s['post_avg'] is None:
        lines.append('Просмотров пока нет: Zernio не отдал статистику.')
    lines.append(advice(day, level, s, today))
    return '\n'.join(lines)
