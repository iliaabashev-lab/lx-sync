import argparse
import datetime as dt
import json
import os
import shutil
import sys
import time
import traceback
import zipfile
from pathlib import Path
from urllib.parse import urlsplit
from . import antislop, config, prompts
from .ghqueue import GitHub, asset_name, parse_asset_name
from .llm import LLM
from .media import ff, foreign_reel, images, original_reel
from .seal import seal, unseal
from .sources import news, videos
from .state import State
from .util import ROOT, download, hours_since, log, notify, short_hash, slug, utcnow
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
        self.made = {'post': 0, 'reel': 0, 'original': 0}
        self.errors = []
        self.recent = self.state.recent_topics()
        self.stories = []
        self.story_cursor = 0

    def minutes(self) -> float:
        return (time.time() - self.t0) / 60

    def budget_ok(self) -> bool:
        if self.minutes() < config.RUN_BUDGET_MIN:
            return True
        log(f'бюджет прогона {config.RUN_BUDGET_MIN} мин исчерпан')
        return False

    def queue_counts(self) -> dict:
        counts = {'post': 0, 'reel': 0, 'raw': 0}
        if not self.gh:
            return counts
        for a in self.gh.list_assets(self.release):
            p = parse_asset_name(a['name'])
            if not p:
                continue
            kind, built, _ = p
            if hours_since(built) > config.PACKAGE_TTL_H.get(kind, 48):
                log(f"просрочен, удаляю: {a['name']}")
                self.gh.delete_asset(a['id'])
            else:
                counts[kind] = counts.get(kind, 0) + 1
        return counts

    def ship(self, kind: str, built: dict, source_keys: list, title: str, score: float):
        now = utcnow()
        pid = short_hash(f'{kind}{title}{now.isoformat()}')
        folder = self.work / f'pkg_{pid}'
        folder.mkdir(parents=True, exist_ok=True)
        files = []
        for i, m in enumerate(built['media'], 1):
            name = f'{i}{Path(m).suffix}'
            shutil.copy(m, folder / name)
            files.append(name)
        meta = {'id': pid, 'kind': kind, 'format': built['format'], 'files': files, 'caption': make_caption(built['caption'], built.get('credit', ''), built.get('hashtags', [])), 'topic_key': slug(built.get('topic_key') or title, 60), 'source_keys': source_keys, 'title': title[:120], 'score': score, 'built_at': now.isoformat(), 'expires_at': (now + dt.timedelta(hours=config.PACKAGE_TTL_H[kind])).isoformat(), 'extra': built.get('meta', {})}
        (folder / 'meta.json').write_text(json.dumps(meta, ensure_ascii=False, indent=1), 'utf-8')
        name = asset_name(kind, now, pid)
        zpath = self.work / name
        with zipfile.ZipFile(zpath, 'w', zipfile.ZIP_STORED) as z:
            for f in folder.iterdir():
                z.write(f, f.name)
        zpath.write_bytes(seal(zpath.read_bytes()))
        if self.gh:
            self.gh.upload_asset(self.release, zpath, name)
        else:
            self.out.mkdir(exist_ok=True)
            shutil.copy(zpath, self.out / name)
        for k in source_keys:
            self.state.mark(k)
        self.state.mark('topic:' + meta['topic_key'])
        self.recent.add(meta['topic_key'])
        log(f'✓ в очереди {name}: {title[:70]}')

    def plan_stories(self, n: int):
        if n <= 0:
            return
        clusters = news.cluster(news.fetch_items(self.state))[:20]
        if not clusters:
            self.errors.append('нет свежих новостей по теме')
            return
        listing = '\n'.join((f"{i}. [{len({x['source'] for x in c['items']})} ист., {c['age_h']:.0f} ч] " + ' | '.join((x['title'] for x in c['items'][:2])) + f" :: {c['items'][0]['summary'][:140]}" for i, c in enumerate(clusters, 1)))
        try:
            res = self.llm.chat(prompts.VOICE, prompts.PICK_STORIES.format(n=n, recent=', '.join(sorted(self.recent)) or 'ничего', items=listing), temperature=0.4)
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

    def build_post(self, cluster, s):
        tag = 'p' + short_hash(s['topic_key'])
        facts, photos, keys, sources = self.gather(cluster, tag)
        if len(facts) < 500:
            raise antislop.Rejected('мало фактуры')
        fmt = 'long' if s.get('format') == 'long' and len(facts) >= 1800 else 'short'
        rng = config.LONG_POST_CHARS if fmt == 'long' else config.SHORT_POST_CHARS
        slides_rule = 'ровно 2 слайда: title 2–5 слов, text до 150 знаков с одним фактом, figure: одна ключевая цифра из фактов с единицей («$16 000», «1,3 м», «30 кг») или пустая строка' if fmt == 'long' else 'пустой список []'
        draft = self.llm.chat(prompts.VOICE, prompts.WRITE_POST.format(format=fmt, angle=s.get('angle', 'новость'), min_len=rng[0], max_len=rng[1], style=antislop.STYLE_RULES, slides_rule=slides_rule, facts=facts[:9000]), temperature=0.9, deep=True)
        text, rep = antislop.polish(self.llm, str(draft.get('text', '')), fmt, facts, rng, gate=config.SLOP_GATE)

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
        self.ship('post', built, keys, cluster['items'][0]['title'], cluster['score'])

    def build_foreign(self, n):
        if n <= 0:
            return
        n += self.made['reel']
        cands = videos.rank(videos.youtube(self.state) + videos.reddit(self.state))[:30]
        cands = videos.classify(self.llm, cands)
        log(f'роликов после отбора: {len(cands)}')
        yt_blocked = not os.getenv('YT_COOKIES_FILE')
        wanted = [v for v in cands if v['platform'] == 'youtube'] if yt_blocked else []
        if self.gh and wanted:
            self.gh_put_wanted(wanted[:12])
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
                self.ship('reel', built, [v['key']], v['title'], v['score'])
                self.made['reel'] += 1
            except Exception as e:
                self.state.mark(v['key'])
                self.errors.append(f"ролик {v['url']}: {str(e)[:200]}")
                log(traceback.format_exc()[-1500:])

    def gh_put_wanted(self, wanted):
        keep = ('key', 'platform', 'url', 'title', 'description', 'channel', 'published', 'duration', 'views', 'likes', 'comments', 'score', 'speech_likely')
        data = {'at': utcnow().isoformat(), 'videos': [{k: v.get(k) for k in keep} for v in wanted]}
        Path(self.state.root).mkdir(parents=True, exist_ok=True)
        (Path(self.state.root) / 'c.bin').write_bytes(seal(json.dumps(data, ensure_ascii=False).encode()))
        log(f'для ПК: {len(wanted)} роликов YouTube в data/c.bin')

    def consume_raw(self, n):
        if not self.gh:
            return
        raws = []
        for a in self.gh.list_assets(self.release):
            p = parse_asset_name(a['name'])
            if p and p[0] == 'raw':
                raws.append((p[1], a))
        if raws:
            ff.ensure_fonts()
        for _, a in sorted(raws, key=lambda x: x[0]):
            if self.made['reel'] >= n or not self.budget_ok():
                return
            folder = self.work / f"raw_{a['name'][:-4]}"
            folder.mkdir(parents=True, exist_ok=True)
            z = folder / 'raw.zip'
            try:
                self.gh.download_asset(a, z)
                z.write_bytes(unseal(z.read_bytes()))
                with zipfile.ZipFile(z) as f:
                    f.extractall(folder)
                video = json.loads((folder / 'meta.json').read_text('utf-8'))
                self.state.mark(video['key'])
                built = foreign_reel.build(self.llm, video, folder / 'work', src=folder / 'video.mp4')
                self.ship('reel', built, [video['key']], video['title'], video.get('score', 1))
                self.made['reel'] += 1
            except Exception as e:
                self.errors.append(f"сырьё {a['name']}: {str(e)[:200]}")
                log(traceback.format_exc()[-1500:])
            finally:
                self.gh.delete_asset(a['id'])

    def build_originals(self, n):
        while self.made['original'] < n and self.budget_ok():
            st = self.next_story()
            if st is None:
                self.errors.append('для собственных Reels не хватило историй')
                return
            cluster, s = st
            try:
                facts, photos, keys, _ = self.gather(cluster, 'o' + short_hash(s['topic_key']))
                built = original_reel.build(self.llm, s, facts, [p for p, _ in photos], self.state, self.work / f"o_{short_hash(s['topic_key'])}")
                self.ship('reel', built, keys, cluster['items'][0]['title'], cluster['score'])
                self.made['original'] += 1
            except Exception as e:
                self.errors.append(f"свой Reels «{s['topic_key']}»: {str(e)[:200]}")
                log(traceback.format_exc()[-1500:])

    def run(self):
        a = self.args
        day = self.state.day_number()
        quota = config.quota_for_day(day)
        if a.posts is not None:
            quota = {'post': a.posts, 'reel': a.reels or 0, 'original': a.originals or 0}
        counts = self.queue_counts()
        need_post = max(0, quota['post'] - counts['post'])
        need_reel = max(0, quota['reel'] - counts['reel'])
        need_orig = min(quota['original'], need_reel)
        need_foreign = need_reel - need_orig
        self.consume_raw(10)
        need_foreign = max(0, need_foreign - self.made['reel'])
        log(f'день {day}, норма {quota}, в очереди {counts} → собрать постов {need_post}, чужих Reels {need_foreign}, своих {need_orig}')
        if need_post + need_orig + need_foreign:
            ff.ensure_fonts()
        try:
            self.plan_stories(need_post + need_orig + 2 if need_post + need_orig else 0)
        except Exception as e:
            self.errors.append(f'отбор историй: {str(e)[:200]}')
            log(traceback.format_exc()[-1500:])
        while self.made['post'] < need_post and self.budget_ok():
            st = self.next_story()
            if st is None:
                self.errors.append(f"постов собрано {self.made['post']} из {need_post}: кончились истории")
                break
            try:
                self.build_post(*st)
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
        shortfall = need_foreign - self.made['reel']
        if shortfall > 0 and day >= 15:
            self.build_originals(need_orig + shortfall)
        summary = {'date': utcnow().isoformat()[:16], 'day': day, 'quota': quota, 'queue_before': counts, 'made': self.made, 'errors': self.errors[:12], 'minutes': round(self.minutes(), 1), 'llm_calls': self.llm.calls}
        self.state.log_run(summary)
        self.state.save()
        log(json.dumps(summary, ensure_ascii=False))
        short = self.made['post'] < need_post or self.made['reel'] + self.made['original'] < need_foreign + need_orig
        if short and day >= 1:
            notify(f"Ферма роботов, день {day}: собрано постов {self.made['post']}/{need_post}, Reels {self.made['reel'] + self.made['original']}/{need_foreign + need_orig}.\n" + '\n'.join(self.errors[:6]))

def main():
    p = argparse.ArgumentParser()
    p.add_argument('--posts', type=int)
    p.add_argument('--reels', type=int)
    p.add_argument('--originals', type=int)
    p.add_argument('--local', action='store_true')
    args = p.parse_args()
    try:
        Builder(args).run()
    except Exception as e:
        notify(f'Ферма роботов: ночной прогон упал: {e}')
        raise
if __name__ == '__main__':
    sys.exit(main())
