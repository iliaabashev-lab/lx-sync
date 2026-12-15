import argparse
import datetime as dt
import json
import os
import random
import shutil
import sys
import time
import traceback
import zipfile
from pathlib import Path
from urllib.parse import urlsplit
from . import antislop, config, perf, prompts, scheduler
from .ghqueue import GitHub, parse_asset_name
from .llm import LLM
from .media import ff, foreign_reel, images, original_reel
from .seal import seal, unseal
from .sources import insta_trends, news, videos
from .state import State
from .util import ROOT, download, hours_since, log, msk_now, msk_today, notify, short_hash, slug, utcnow
from .zernio import Zernio, ZernioError
BASE_TAGS = ['роботы', 'робототехника']

def make_caption(text: str, credit: str, tags: list) -> str:
    tags = list(dict.fromkeys([t.replace(' ', '').replace('#', '') for t in tags if t] + BASE_TAGS))[:5]
    tail = (f'\n\n{credit}' if credit else '') + '\n\n' + ' '.join(('#' + t for t in tags))
    room = config.IG_CAPTION_LIMIT - len(tail) - 10
    body = text.strip()
    if len(body) > room:
        body = body[:room].rsplit('\n\n', 1)[0]
    return body + tail

class Builder:

    def __init__(self, args):
        self.args = args
        self.t0 = time.time()
        self.state = State(Path(os.getenv('STATE_DIR', ROOT / 'data')))
        self.llm = LLM()
        self.work = Path(os.getenv('RUNNER_TEMP', ROOT / 'tmp')) / 'farm'
        shutil.rmtree(self.work, ignore_errors=True)
        self.work.mkdir(parents=True, exist_ok=True)
        self.out = ROOT / 'out'
        self.gh = None if args.local else GitHub(os.getenv('GH_REPO') or os.getenv('GITHUB_REPOSITORY'), os.getenv('GITHUB_TOKEN'))
        self.release = self.gh.queue_release(config.QUEUE_TAG) if self.gh else None
        self.zernio = None
        self.made = {'post': 0, 'reel': 0, 'original': 0}
        self.scheduled = []
        self.errors = []
        self.recent = self.state.recent_topics()
        self.stories = []
        self.story_cursor = 0
        self.spill = False
        self.wanted = []

    def minutes(self) -> float:
        return (time.time() - self.t0) / 60

    def budget_ok(self) -> bool:
        if self.minutes() < config.RUN_BUDGET_MIN:
            return True
        log(f'бюджет прогона {config.RUN_BUDGET_MIN} мин исчерпан')
        return False

    def level(self) -> int:
        return int(self.state.farm.get('level') or config.DEFAULT_LEVEL)

    def quota_on(self, date: dt.date) -> dict:
        start = dt.date.fromisoformat(self.state.ensure_start())
        return config.quota_for_day(max(1, (date - start).days + 1), self.level())

    def day_plan(self, date: dt.date) -> list:
        plans = self.state.farm.setdefault('plans', {})
        key = date.isoformat()
        if key not in plans:
            quota = self.quota_on(date)
            window = config.WINDOW_MSK
            if date == msk_today():
                now = msk_now()
                window = (max(window[0], now.hour * 60 + now.minute + 45), window[1])
            plans[key] = scheduler.plan_day(quota['post'], quota['reel'], window, random.Random(f"{key}-{os.getenv('GITHUB_REPOSITORY', '')}"), first='post')
            log(f'план на {key}: ' + ', '.join((f"{s['at'] // 60:02d}:{s['at'] % 60:02d} {s['kind']}" for s in plans[key])))
        border = (msk_today() - dt.timedelta(days=7)).isoformat()
        self.state.farm['plans'] = {k: v for k, v in plans.items() if k >= border}
        return self.state.farm['plans'][key]

    def free_slots(self, kind: str=None) -> list:
        now = msk_now()
        lead = now.hour * 60 + now.minute + config.SCHEDULE_LEAD_MIN
        days = [(msk_today(), lead)] + ([(msk_today() + dt.timedelta(days=1), 0)] if self.spill else [])
        out = []
        for date, min_at in days:
            for s in self.day_plan(date):
                if s['status'] == 'pending' and s['at'] >= min_at and (kind is None or s['kind'] == kind):
                    out.append((date, s))
        return out

    def check_previous(self):
        now = msk_now()
        for date, plan in self.state.farm.get('plans', {}).items():
            for s in plan:
                if s['status'] != 'scheduled' or s.get('post_id') in (None, '', 'dry', 'local') or (not self.zernio):
                    continue
                at = dt.datetime.combine(dt.date.fromisoformat(date), dt.time(s['at'] // 60, s['at'] % 60))
                future = at > now.replace(tzinfo=None) + dt.timedelta(minutes=config.SCHEDULE_LEAD_MIN)
                if not future and at > now.replace(tzinfo=None) - dt.timedelta(minutes=10):
                    continue
                try:
                    st = self.zernio.status(s['post_id'])
                except ZernioError as e:
                    if future and ' 404 ' in str(e):
                        st = {'status': 'cancelled', 'error': ''}
                    else:
                        log(f"статус {s['post_id']}: {e}")
                        continue
                if future:
                    if st['status'] in ('cancelled', 'draft', 'deleted'):
                        log(f"пост {s['post_id']} снят в Zernio вручную: слот {date} {s['at']} свободен")
                        for k in ('post_id', 'title', 'topic_key', 'real_kind', 'format'):
                            s.pop(k, None)
                        s['status'] = 'pending'
                    continue
                if st['status'] == 'published':
                    s['status'] = 'done'
                elif st['status'] in ('failed', 'error', 'partial'):
                    s['status'] = 'failed'
                    notify(f"Публикация {date} {s['at'] // 60:02d}:{s['at'] % 60:02d} «{s.get('title', '')[:60]}» не вышла: {st['error'] or st['status']}")

    def enforce_quota(self, paused: bool):
        now, today = (msk_now(), msk_today())
        start = dt.date.fromisoformat(self.state.ensure_start())
        removed, gone = (set(), [])
        for key, plan in self.state.farm.get('plans', {}).items():
            date = dt.date.fromisoformat(key)
            if date < today:
                continue
            q = {'post': 0, 'reel': 0} if paused or date < start else self.quota_on(date)
            now_at = now.hour * 60 + now.minute + 3 if date == today else -1
            for s in scheduler.over_quota(plan, q['post'], q['reel'], now_at):
                pid = s.get('post_id')
                if s['status'] == 'scheduled' and pid not in (None, '', 'dry', 'local'):
                    if not self.zernio:
                        log(f"без ключа Zernio не снять публикацию {key} {s['at']}")
                        continue
                    try:
                        self.zernio.delete(pid)
                    except ZernioError as e:
                        log(f'не удалось снять {pid}: {e}')
                        continue
                    removed.add(pid)
                    gone.append(f"{key[8:]}.{key[5:7]} {s['at'] // 60:02d}:{s['at'] % 60:02d} {s.get('title', '')[:60]}")
                plan.remove(s)
        if removed:
            hist = self.state.farm.get('history', [])
            self.state.farm['history'] = [h for h in hist if h.get('post_id') not in removed]
        if gone:
            log(f'снято из Zernio: {len(gone)}')
            notify(f"Ферма роботов: сняты с публикации ({('пауза' if paused else 'сверх нормы')}):\n" + '\n'.join(gone))

    def cancel_requested(self):
        want = set(self.state.farm.get('cancel') or [])
        done = set(self.state.farm.get('cancelled') or [])
        for key, plan in self.state.farm.get('plans', {}).items():
            for s in plan:
                pid = s.get('post_id')
                if pid in want and pid not in done and (s['status'] == 'scheduled'):
                    try:
                        self.zernio.delete(pid)
                    except ZernioError as e:
                        if ' 404 ' not in str(e):
                            log(f'не удалось снять {pid}: {e}')
                            continue
                    log(f"снято по просьбе владельца: {key} {s.get('title', '')[:60]}")
                    for k in ('post_id', 'title', 'topic_key', 'real_kind', 'format'):
                        s.pop(k, None)
                    s['status'] = 'pending'
                    if str(pid) in (self.state.farm.get('move') or {}):
                        s['at'] = int(self.state.farm['move'][str(pid)])
                        log(f"слот перенесён на {s['at'] // 60:02d}:{s['at'] % 60:02d}")
                    done.add(pid)
        self.state.farm['cancelled'] = sorted(done)[-50:]

    def release_dry(self):
        now = msk_now()
        cur = (msk_today().isoformat(), now.hour * 60 + now.minute + config.SCHEDULE_LEAD_MIN)
        for key, plan in self.state.farm.get('plans', {}).items():
            for s in plan:
                if s.get('post_id') == 'dry' and (key, s['at']) > cur:
                    for k in ('post_id', 'title', 'topic_key', 'real_kind', 'format'):
                        s.pop(k, None)
                    s['status'] = 'pending'

    def zernio_ready(self) -> bool:
        try:
            self.zernio.account_id()
            log('Zernio: Instagram подключён')
            return True
        except ZernioError as e:
            notify(f'Ферма роботов: {e}')
            return False

    def sync_analytics(self):
        today = msk_today()
        if not self.zernio or self.state.farm.get('analytics_on') == today.isoformat():
            return
        self.state.farm['analytics_on'] = today.isoformat()
        try:
            posts = self.zernio.analytics((today - dt.timedelta(days=21)).isoformat())
        except ZernioError as e:
            log(f'статистика Zernio недоступна: {str(e)[:200]}')
            return
        n = perf.attach_stats(self.state.farm.get('history', []), posts)
        log(f'статистика: в Zernio {len(posts)} публикаций, сопоставлено с нашими {n}')

    def weekly_report(self, day: int):
        today = msk_today()
        if today.weekday() != 0 or day < 8 or self.state.farm.get('report_on') == today.isoformat():
            return
        self.state.farm['report_on'] = today.isoformat()
        notify(perf.weekly_report(self.state.farm.get('history', []), self.state.farm.get('plans', {}), today, day, self.level()))

    def clean_queue(self):
        if not self.gh:
            return
        for a in self.gh.list_assets(self.release):
            p = parse_asset_name(a['name'])
            if p and hours_since(p[1]) > config.PACKAGE_TTL_H.get(p[0], 24):
                log(f"просрочен, удаляю: {a['name']}")
                self.gh.delete_asset(a['id'])

    def ship(self, kind: str, built: dict, source_keys: list, title: str, score: float) -> bool:
        free = self.free_slots(kind) or self.free_slots()
        for k in source_keys:
            self.state.mark(k)
        topic = slug(built.get('topic_key') or title, 60)
        self.state.mark('topic:' + topic)
        self.recent.add(topic)
        if not free:
            log(f'свободного времени нет, не публикую: {title[:70]}')
            return False
        date, slot = free[0]
        when = f"{date.isoformat()}T{slot['at'] // 60:02d}:{slot['at'] % 60:02d}:{random.randint(3, 57):02d}"
        caption = make_caption(built['caption'], built.get('credit', ''), built.get('hashtags', []))
        if self.zernio:
            post_id = self.zernio.schedule(caption, built['media'], when)
        elif not self.args.local:
            post_id = 'dry'
            log(f"пробный прогон, в Zernio не отправлено ({len(built['media'])} файл.): {caption[:600]!r}")
        else:
            folder = self.out / f"{when.replace(':', '-')}_{kind}"
            folder.mkdir(parents=True, exist_ok=True)
            for i, m in enumerate(built['media'], 1):
                shutil.copy(m, folder / f'{i}{Path(m).suffix}')
            (folder / 'caption.txt').write_text(caption, 'utf-8')
            post_id = 'local'
        slot.update({'status': 'scheduled', 'post_id': post_id, 'title': title[:100], 'topic_key': topic, 'real_kind': kind, 'format': built['format']})
        history = self.state.farm.setdefault('history', [])
        history.append({'when': when, 'kind': kind, 'format': built['format'], 'title': title[:100], 'topic_key': topic, 'post_id': post_id, 'extra': built.get('meta', {})})
        del history[:-400]
        self.scheduled.append(f"{when[11:16]} {('пост' if kind == 'post' else 'Reels')}: {title[:60]}")
        log(f'✓ запланировано на {when} МСК: {title[:70]}')
        return True

    def plan_stories(self, n: int):
        if n <= 0:
            return
        clusters = news.cluster(news.fetch_items(self.state))[:20]
        if not clusters:
            self.errors.append('нет свежих новостей по теме')
            return
        listing = '\n'.join((f"{i}. [{len({x['source'] for x in c['items']})} ист., {c['age_h']:.0f} ч] " + ' | '.join((x['title'] for x in c['items'][:2])) + f" :: {c['items'][0]['summary'][:140]}" for i, c in enumerate(clusters, 1)))
        try:
            res = self.llm.chat(prompts.VOICE, prompts.PICK_STORIES.format(n=n, recent=', '.join(sorted(self.recent)) or 'ничего', items=listing, stats=perf.digest(self.state.farm.get('history', []), msk_today())), temperature=0.4)
            picked = res.get('stories', [])
        except Exception as e:
            log(f'отбор историй без LLM: {str(e)[:150]}')
            picked = [{'cluster': i, 'format': 'long' if i % 2 else 'short', 'angle': 'новость', 'topic_key': slug(c['items'][0]['title'], 60)} for i, c in enumerate(clusters[:n + 2], 1)]
        for s in picked:
            try:
                c = clusters[int(s['cluster']) - 1]
            except (KeyError, ValueError, IndexError, TypeError):
                continue
            key = slug(str(s.get('topic_key', '')), 60)
            if key in self.recent or any((x is c for x, _ in self.stories)):
                continue
            s['topic_key'] = key
            self.stories.append((c, s))
        log(f'историй выбрано: {len(self.stories)}')

    def next_story(self):
        if self.story_cursor >= len(self.stories):
            return None
        self.story_cursor += 1
        return self.stories[self.story_cursor - 1]

    def gather(self, cluster: dict, tag: str):
        facts, photos, keys, sources = ('', [], [], [])
        for k, it in enumerate(cluster['items'][:3]):
            ex = news.extract(it['url'])
            body = ex['text'] or it['summary']
            facts += f"Источник: {it['source']} ({it['published'][:10]})\nЗаголовок: {it['title']}\n{body}\n\n"
            keys.append(it['key'])
            sources.append(it['source'])
            if ex['image']:
                try:
                    p = download(ex['image'], self.work / f'{tag}_img{k}', max_mb=12)
                    if images.load_photo(p) is not None:
                        photos.append((p, urlsplit(it['url']).netloc.removeprefix('www.')))
                except Exception as e:
                    log(f'фото недоступно: {e}')
        return (facts, photos, keys, list(dict.fromkeys(sources)))

    def build_post(self, cluster, s) -> bool:
        tag = 'p' + short_hash(s['topic_key'])
        facts, photos, keys, sources = self.gather(cluster, tag)
        if len(facts) < 500:
            raise antislop.Rejected('мало фактуры')
        fmt = 'long' if s.get('format') == 'long' and len(facts) >= 1800 else 'short'
        rng = config.LONG_POST_CHARS if fmt == 'long' else config.SHORT_POST_CHARS
        slides_rule = 'ровно 2 слайда: title 2–5 слов, text до 150 знаков с одним фактом, figure: одна ключевая цифра из фактов с единицей («$16 000», «1,3 м», «30 кг») или пустая строка' if fmt == 'long' else 'пустой список []'
        draft = self.llm.chat(prompts.VOICE, prompts.WRITE_POST.format(format=fmt, angle=s.get('angle', 'новость'), min_len=rng[0], max_len=rng[1], style=antislop.STYLE_RULES, slides_rule=slides_rule, facts=facts[:9000]), temperature=0.9, deep=True)
        text, rep = antislop.polish(self.llm, str(draft.get('text', '')), fmt, facts, rng, gate=config.SLOP_GATE)
        text = antislop.question_last(text)

        def clean(v, limit):
            v = ' '.join(str(v or '').split()).strip(' .')
            if not v or len(v) > limit or antislop.scan(v, 'caption').hard or antislop.unsupported_numbers(v, facts):
                return ''
            return v
        cover = clean(draft.get('cover_title'), 48) or ' '.join(text.split('\n')[0].split()[:6]).strip(' .,:')
        kicker = clean(draft.get('kicker'), 16) or ('РАЗБОР' if fmt == 'long' else 'НОВОСТЬ')
        low = text.lower()
        if 'сша' in kicker.lower() and (not ('сша' in low or 'америк' in low)):
            kicker = 'РАЗБОР' if fmt == 'long' else 'НОВОСТЬ'
        slides = []
        for sl in (draft.get('slides') or [])[:2] if fmt == 'long' else []:
            if not isinstance(sl, dict):
                continue
            title, body, fig = (clean(sl.get('title'), 40), clean(sl.get('text'), 170), clean(sl.get('figure'), 14))
            if title and body:
                slides.append((title, body, fig))
        n = 1 + len(slides)
        loaded = [(images.load_photo(p), dom) for p, dom in photos]
        loaded = [(im, dom) for im, dom in loaded if im is not None]
        files = []
        cover_photo, dom0 = loaded[0] if loaded else (None, '')
        f = self.work / f'{tag}_1.jpg'
        images.cover_slide(cover_photo, cover, kicker, f'фото: {dom0}' if dom0 else '', f'1/{n}' if n > 1 else '', f)
        files.append(f)
        for i, (title, body, fig) in enumerate(slides, 2):
            own = len(loaded) > i - 1
            ph, dom = loaded[i - 1] if own else (cover_photo, dom0)
            f = self.work / f'{tag}_{i}.jpg'
            images.fact_slide(ph, title, body, fig, f'{i}/{n}', f'фото: {dom}' if ph is not None else '', f, detail=not own)
            files.append(f)
        built = {'media': files, 'format': 'carousel' if n > 1 else 'single', 'caption': text, 'credit': 'Источники: ' + ', '.join(sources[:3]), 'hashtags': draft.get('hashtags', []), 'topic_key': s['topic_key'], 'meta': {'format': fmt, 'slop_score': rep.score, 'angle': s.get('angle')}}
        return self.ship('post', built, keys, cluster['items'][0]['title'], cluster['score'])

    def build_foreign(self, n):
        if n <= 0:
            return
        n += self.made['reel']
        trend_videos = []
        trends = insta_trends.trending(self.state)
        queries = self.trend_queries(trends) if trends else []
        if queries:
            trend_videos = videos.youtube(self.state, queries=queries[:4], max_age_h=config.VIDEO_MEGA_MAX_AGE_H, limit_per_query=8)
            for v in trend_videos:
                v['trend'] = True
        pool = {}
        for v in videos.youtube(self.state) + videos.youtube_official(self.state) + videos.reddit(self.state) + trend_videos:
            if v['key'] in pool and pool[v['key']].get('trend'):
                continue
            pool[v['key']] = v
        cands = videos.rank(list(pool.values()))
        for v in cands:
            if v.get('trend'):
                v['score'] = round(v['score'] * 1.6, 3)
        cands = sorted(cands, key=lambda v: -v['score'])[:30]
        cands = videos.classify(self.llm, cands)
        log(f'роликов после отбора: {len(cands)}')
        yt_blocked = not os.getenv('YT_COOKIES_FILE')
        if yt_blocked:
            self.wanted = [v for v in cands if v['platform'] == 'youtube'][:30]
        cands = [v for v in cands if not (yt_blocked and v['platform'] == 'youtube')]
        attempts = 0
        for v in cands:
            if self.made['reel'] >= n or attempts >= n * 3 or (not self.budget_ok()):
                break
            attempts += 1
            try:
                built = foreign_reel.build(self.llm, v, self.work / f"r_{short_hash(v['key'])}")
                if built['topic_key'] in self.recent:
                    log(f"тема уже была: {built['topic_key']}")
                    self.state.mark(v['key'])
                    continue
                if self.ship('reel', built, [v['key']], v['title'], v['score']):
                    self.made['reel'] += 1
            except Exception as e:
                self.state.mark(v['key'])
                self.errors.append(f"ролик {v['url']}: {str(e)[:200]}")
                log(traceback.format_exc()[-1500:])

    def trend_queries(self, trends: list) -> list:
        items = '\n'.join((f"{i}. @{t['owner']} | {t['plays']} просмотров за {t['age_h']:.0f} ч | {t['caption'][:300]}" for i, t in enumerate(trends, 1)))
        try:
            res = self.llm.chat(prompts.VOICE, prompts.TREND_QUERIES.format(items=items), temperature=0.2)
        except Exception as e:
            log(f'запросы по трендам Instagram не составлены: {str(e)[:150]}')
            return []
        queries = list(dict.fromkeys((str(q).strip() for q in res.get('queries', []) if str(q).strip())))
        log(f'первоисточники трендов Instagram ищу по запросам: {queries}')
        return queries

    def write_wanted(self):
        keep = ('key', 'platform', 'url', 'title', 'description', 'channel', 'published', 'duration', 'views', 'likes', 'comments', 'score', 'speech_likely', 'kind', 'subs_likely', 'official')
        data = {'at': utcnow().isoformat(), 'videos': [{k: v.get(k) for k in keep} for v in self.wanted]}
        Path(self.state.root).mkdir(parents=True, exist_ok=True)
        (Path(self.state.root) / 'c.bin').write_bytes(seal(json.dumps(data, ensure_ascii=False).encode()))
        log(f'для ПК: {len(self.wanted)} роликов YouTube в data/c.bin')

    def consume_raw(self, n):
        if not self.gh:
            return
        raws = []
        for a in self.gh.list_assets(self.release):
            p = parse_asset_name(a['name'])
            if p and p[0] == 'raw':
                raws.append((p[1], a))
        log(f'запас роликов с ПК в облаке: {len(raws)}, сегодня беру до {n}')
        if raws and n > 0:
            ff.ensure_fonts()
        for _, a in sorted(raws, key=lambda x: x[0]):
            if self.made['reel'] >= n or not self.budget_ok():
                return
            folder = self.work / f"raw_{a['name'][:-4]}"
            folder.mkdir(parents=True, exist_ok=True)
            z = folder / 'raw.zip'
            down = False
            try:
                self.gh.download_asset(a, z)
                z.write_bytes(unseal(z.read_bytes()))
                with zipfile.ZipFile(z) as f:
                    f.extractall(folder)
                video = json.loads((folder / 'meta.json').read_text('utf-8'))
                if self.state.is_seen(video['key']) and (not video.get('redo')):
                    log(f"повтор, пропускаю: {video.get('title', '')[:60]}")
                    continue
                self.state.mark(video['key'])
                built = foreign_reel.build(self.llm, video, folder / 'work', src=folder / 'video.mp4')
                if self.ship('reel', built, [video['key']], video['title'], video.get('score', 1)):
                    self.made['reel'] += 1
                    self.preview(built, video['key'])
            except Exception as e:
                self.errors.append(f"сырьё {a['name']}: {str(e)[:200]}")
                log(traceback.format_exc()[-1500:])
                down = 'недоступн' in str(e) or '429' in str(e) or '503' in str(e)
            finally:
                if not down:
                    try:
                        self.gh.delete_asset(a['id'])
                    except Exception as e:
                        log(f"не удалил сырьё {a['name']}: {str(e)[:120]}")
            if down:
                log('Gemini недоступен: ролик остался в запасе, сборка Reels отложена')
                return

    def preview(self, built, key):
        try:
            reel = Path(built['media'][0])
            jpg = self.work / f'preview_{utcnow():%m%d%H%M}_{short_hash(key)}.jpg'
            d = max(1.0, ff.probe(reel)['duration'])
            ff.ffmpeg(['-i', reel, '-vf', f'fps={6 / d:.5f},scale=360:-2,tile=6x1', '-frames:v', '1', jpg])
            self.gh.upload_asset(self.gh.queue_release('v0'), jpg, jpg.name)
            log(f'превью: {jpg.name}')
        except Exception as e:
            log(f'превью не сделано: {str(e)[:150]}')

    def build_originals(self, n):
        while self.made['original'] < n and self.budget_ok() and self.free_slots():
            st = self.next_story()
            if st is None:
                self.errors.append('для собственных Reels не хватило историй')
                return
            cluster, s = st
            try:
                facts, photos, keys, _ = self.gather(cluster, 'o' + short_hash(s['topic_key']))
                built = original_reel.build(self.llm, s, facts, [p for p, _ in photos], self.state, self.work / f"o_{short_hash(s['topic_key'])}")
                if self.ship('reel', built, keys, cluster['items'][0]['title'], cluster['score']):
                    self.made['original'] += 1
            except Exception as e:
                self.errors.append(f"свой Reels «{s['topic_key']}»: {str(e)[:200]}")
                log(traceback.format_exc()[-1500:])

    def run(self):
        a = self.args
        manual = a.posts is not None
        sync_only = manual and (not (a.posts or a.reels or a.originals))
        day = self.state.day_number()
        paused = bool(self.state.farm.get('paused'))
        if not a.local and os.getenv('ZERNIO_API_KEY'):
            self.zernio = Zernio()
        elif not a.local:
            log('ZERNIO_API_KEY не задан: пробный прогон, публикации собираются, но никуда не отправляются')
        if self.zernio:
            self.release_dry()
            self.cancel_requested()
        if not manual or sync_only:
            self.enforce_quota(paused)
        self.check_previous()
        if sync_only or (not manual and (paused or day < 1)):
            if sync_only and self.zernio:
                self.zernio_ready()
            log(f"{('пауза' if paused else 'до старта' if day < 1 else 'сверка нормы')} (день {day}): сборка не нужна")
            self.state.save()
            return
        if self.zernio and (not self.zernio_ready()):
            self.state.save()
            return
        if not manual:
            self.sync_analytics()
            self.weekly_report(day)
        quota = self.quota_on(msk_today())
        self.spill = manual
        self.check_previous()
        self.clean_queue()
        free_post, free_reel = (len(self.free_slots('post')), len(self.free_slots('reel')))
        if manual:
            free_post, free_reel = (min(free_post, a.posts), min(free_reel, a.reels or 0))
        need_orig = min(a.originals or 0, free_reel) if manual else min(quota['original'], free_reel)
        need_foreign = free_reel - need_orig
        self.consume_raw(free_reel - need_orig)
        need_foreign = max(0, need_foreign - self.made['reel'])
        log(f'день {day}, норма {quota}, свободно постов {free_post}, Reels {free_reel} → собрать постов {free_post}, чужих Reels {need_foreign}, своих {need_orig}')
        if free_post + need_orig + need_foreign:
            ff.ensure_fonts()
        try:
            self.plan_stories(free_post + need_orig + 2 if free_post + need_orig else 0)
        except Exception as e:
            self.errors.append(f'отбор историй: {str(e)[:200]}')
            log(traceback.format_exc()[-1500:])
        while self.made['post'] < free_post and self.budget_ok():
            st = self.next_story()
            if st is None:
                self.errors.append(f"постов собрано {self.made['post']} из {free_post}: кончились истории")
                break
            try:
                if self.build_post(*st):
                    self.made['post'] += 1
            except Exception as e:
                self.errors.append(f"пост «{st[1]['topic_key']}»: {str(e)[:200]}")
                log(traceback.format_exc()[-1500:])
        try:
            self.build_foreign(need_foreign)
        except Exception as e:
            self.errors.append(f'поиск роликов: {str(e)[:200]}')
            log(traceback.format_exc()[-1500:])
        self.build_originals(need_orig)
        if self.gh and (self.wanted or not manual):
            self.write_wanted()
        summary = {'date': utcnow().isoformat()[:16], 'day': day, 'quota': quota, 'made': self.made, 'scheduled': self.scheduled, 'errors': self.errors[:12], 'minutes': round(self.minutes(), 1), 'llm_calls': self.llm.calls}
        self.state.log_run(summary)
        self.state.save()
        log(json.dumps(summary, ensure_ascii=False))
        dry = '' if self.zernio or a.local else ' (пробный прогон: ключа Zernio нет, в Instagram ничего не ушло)'
        if self.scheduled:
            notify(f'Ферма роботов, день {day}: запланировано{dry}\n' + '\n'.join(self.scheduled) + ('\nОшибки:\n' + '\n'.join(self.errors[:4]) if self.errors else ''))
        elif self.errors and day >= 1:
            notify(f'Ферма роботов, день {day}: ничего не запланировано.\n' + '\n'.join(self.errors[:6]))

def main():
    p = argparse.ArgumentParser()
    p.add_argument('--posts', type=int)
    p.add_argument('--reels', type=int)
    p.add_argument('--originals', type=int)
    p.add_argument('--local', action='store_true')
    args = p.parse_args()
    try:
        Builder(args).run()
    except ZernioError as e:
        notify(f'Ферма роботов: Zernio не принял публикацию: {e}')
        raise
    except Exception as e:
        notify(f'Ферма роботов: прогон упал: {e}')
        raise
if __name__ == '__main__':
    sys.exit(main())
