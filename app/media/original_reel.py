import os
from pathlib import Path
from .. import antislop, config, prompts, tts
from ..sources import videos
from ..util import log
from . import ff, images
GAP = 0.18

def make_script(llm, facts: str) -> dict:
    sc = llm.chat(prompts.VOICE, prompts.ORIGINAL_SCRIPT.format(style=antislop.STYLE_RULES, facts=facts), temperature=0.85, deep=True)
    beats = [b for b in sc.get('beats', []) if isinstance(b, dict) and str(b.get('voice', '')).strip()]
    lines = [str(sc.get('hook', '')).strip()] + [str(b['voice']).strip() for b in beats] + [str(sc.get('question', '')).strip()]
    if len(beats) < 3 or not lines[0] or (not lines[-1]):
        raise antislop.Rejected('сценарий без хука, вопроса или шагов')
    for attempt in range(3):
        rep = antislop.check('\n\n'.join(lines), 'script', facts)
        if rep.passed(config.SLOP_GATE):
            break
        if attempt == 2:
            raise antislop.Rejected(f'сценарий не прошёл анти-слоп: {rep.as_prompt()[:400]}')
        fix = llm.chat('Ты строгий редактор озвучки. Ответ только JSON.', f'{antislop.STYLE_RULES}\n\n{antislop.OVERCORRECTION}\n\nФакты:\n{facts[:6000]}\n\nСтроки озвучки (по порядку):\n' + '\n'.join((f'{i}. {l}' for i, l in enumerate(lines))) + f'\n\nНайдено:\n{rep.as_prompt()}\n\nИсправь найденное, число строк не меняй, последняя строка остаётся вопросом. Ответ: {{"lines": ["…"]}}', temperature=0.4)
        new = [str(x).strip() for x in fix.get('lines', [])]
        if len(new) == len(lines) and all(new):
            lines = new
    sc['lines'] = lines
    sc['beats'] = beats
    return sc

def _voice_edge(lines, work: Path) -> list:
    parts, t = ([], 0.0)
    for i, text in enumerate(lines):
        mp3 = work / f'l{i}.mp3'
        words = tts.synth(text, mp3)
        d = ff.audio_duration(mp3)
        parts.append({'file': mp3, 'start': t, 'len': d, 'words': words, 'text': text})
        t += d + GAP
    return parts

def _voice_premium(llm, lines, work: Path):
    if not getattr(llm, 'gkey', None):
        raise RuntimeError('нет ключа Gemini')
    from .. import stt
    wav = work / 'voice_full.wav'
    tts.gemini_synth(llm.gkey, '\n'.join(lines), wav)
    total = ff.audio_duration(wav)
    words = [w for w in stt.transcribe(wav, words=True, language='ru')['words'] if w['text']]
    if len(words) < len(lines) * 2:
        raise RuntimeError(f'Whisper нашёл в озвучке только {len(words)} слов')
    char_total = sum((len(w['text']) for w in words))
    line_total = sum((len(l) for l in lines))
    groups, idx, acc, run = ([], 0, 0, 0)
    for li, line in enumerate(lines):
        run += len(line)
        target = run / line_total * char_total
        grp = []
        while idx < len(words) and (li == len(lines) - 1 or acc + len(words[idx]['text']) / 2 <= target):
            grp.append(words[idx])
            acc += len(words[idx]['text'])
            idx += 1
        if not grp:
            raise RuntimeError('не удалось разложить озвучку по строкам')
        groups.append(grp)
    parts = []
    for li, grp in enumerate(groups):
        start = 0.0 if li == 0 else max(0.0, grp[0]['start'] - 0.06)
        end = total if li == len(groups) - 1 else max(start + 0.5, groups[li + 1][0]['start'] - 0.06)
        parts.append({'file': wav, 'start': start, 'len': end - start - GAP, 'text': lines[li], 'words': [{'start': w['start'] - start, 'end': w['end'] - start, 'text': w['text']} for w in grp]})
    return (parts, total, wav)

def find_footage(state, query: str, limit: int=3) -> list:
    found = videos.youtube(state, queries=[query], max_age_h=24 * 21, limit_per_query=10)
    found = [v for v in found if 8 <= v['duration'] <= 1200]
    found.sort(key=lambda v: (-any((b in v['channel'].lower() for b in config.OFFICIAL_SOURCES)), -v['views']))
    return found[:limit]

def _footage(query: str, state, work: Path) -> list:
    clips = []
    for v in find_footage(state, query, 4):
        try:
            path = videos.download(v['url'], work / f'clip{len(clips)}', max_sec=60)
            info = ff.probe(path)
            if info['duration'] >= 4:
                clips.append({'path': path, 'info': info, 'channel': v['channel'], 'used': 0.0})
        except Exception as e:
            log(f"съёмка недоступна {v['url']}: {e}")
        if len(clips) == 2:
            break
    return clips

def _verified(llm, clips: list, work: Path) -> list:
    from .foreign_reel import verify_real
    out = []
    for k, c in enumerate(clips):
        try:
            info = ff.probe(c['path'])
            if info['duration'] < 4:
                continue
            verify_real(llm, c.get('video', {}), Path(c['path']), info['duration'], work / f'chk{k}')
            out.append({'path': Path(c['path']), 'info': info, 'channel': c.get('channel', ''), 'used': 0.0})
        except Exception as e:
            log(f'съёмка отброшена: {str(e)[:160]}')
    return out

def _photo_variants(stills: list) -> list:
    if len(stills) != 1:
        return stills
    ph = stills[0]
    w, h = ph.size
    return [ph, images.detail_crop(ph, w, h, zoom=1.5, cx=0.35, cy=0.5), images.detail_crop(ph, w, h, zoom=1.7, cx=0.65, cy=0.45)]

def build(llm, story: dict, facts: str, photos: list, state, work: Path, script: dict=None, clips: list=None) -> dict:
    work.mkdir(parents=True, exist_ok=True)
    (work / 'chk0').mkdir(parents=True, exist_ok=True)
    sc = script if script and script.get('lines') else make_script(llm, facts)
    lines = sc['lines']
    if clips is None:
        query = str(sc.get('search_query') or story.get('topic_key', 'humanoid robot'))
        clips = _footage(query, state, work) if os.getenv('YT_COOKIES_FILE') else []
    else:
        for k in range(len(clips)):
            (work / f'chk{k}').mkdir(parents=True, exist_ok=True)
        clips = _verified(llm, clips, work)
    stills = _photo_variants([p for p in (images.load_photo(x) for x in photos) if p is not None])
    if not clips and (not stills):
        raise RuntimeError('для ролика нет ни съёмок, ни фото')
    try:
        parts, total, voice_src = _voice_premium(llm, lines, work)
        log('озвучка: Gemini TTS')
    except Exception as e:
        log(f'Gemini TTS недоступен ({str(e)[:150]}), озвучка edge-tts')
        parts, total, voice_src = (_voice_edge(lines, work), None, None)
        total = parts[-1]['start'] + parts[-1]['len'] + GAP
    if total > config.ORIGINAL_REEL_TARGET_SEC[1] + 15:
        raise RuntimeError(f'озвучка слишком длинная: {total:.0f} с')
    seg_files, events = ([], [])
    beats = [None] + sc['beats'] + [None]
    for i, p in enumerate(parts):
        dur = p['len'] + GAP
        seg = work / f'seg{i}.mp4'
        use_clip = clips and (i % 2 == 0 or not stills)
        if use_clip:
            c = clips[i % len(clips)]
            off = c['used'] if c['used'] + dur <= c['info']['duration'] else 0.0
            c['used'] = off + dur
            vf = ff.frame_filter(c['info']['w'], c['info']['h'], '0:v', 'v')
            ff.ffmpeg(['-ss', f'{off:.2f}', '-t', f'{dur:.3f}', '-i', c['path'], '-filter_complex', vf, '-map', '[v]', '-an', *ff.X264, seg])
            events.append({'start': p['start'], 'end': p['start'] + dur, 'style': 'Credit', 'text': f"видео: {c['channel']}"[:60]})
        else:
            still = work / f'still{i}.jpg'
            if stills:
                images.vertical_still(stills[i % len(stills)], still)
            else:
                images.blank_still(still)
            frames = max(1, int(dur * ff.FPS))
            zoom = f"zoompan=z='min(zoom+0.0007,1.10)':x='iw/2-(iw/zoom/2)':y='ih/2-(ih/zoom/2)':d={frames}:s=1080x1920:fps={ff.FPS}"
            ff.ffmpeg(['-i', still, '-filter_complex', f'[0:v]{zoom},setsar=1[v]', '-map', '[v]', '-frames:v', str(frames), *ff.X264, seg])
        seg_files.append(seg)
        beat = beats[i] if i < len(beats) else None
        if beat and str(beat.get('on_screen', '')).strip():
            events.append({'start': p['start'] + 0.1, 'end': p['start'] + min(dur, 2.2), 'style': 'Hook', 'tags': '{\\fad(120,200)}', 'text': str(beat['on_screen']).strip()[:32]})
    for p in parts:
        words = p['words']
        if not words:
            chunks = ff.wrap_chunks(p['text'], 18)
            span = p['len'] / max(1, len(chunks))
            for k, c in enumerate(chunks):
                events.append({'start': p['start'] + k * span, 'end': p['start'] + (k + 1) * span, 'style': 'Sub', 'text': c.replace('\n', ' ')})
            continue
        group = []
        for k, w in enumerate(words):
            group.append(w)
            text = ' '.join((x['text'] for x in group))
            if len(group) == 3 or len(text) > 16 or k == len(words) - 1:
                end = words[k + 1]['start'] if k + 1 < len(words) else p['len']
                events.append({'start': p['start'] + group[0]['start'], 'end': p['start'] + end, 'style': 'Sub', 'text': text})
                group = []
    lst = work / 'segs.txt'
    lst.write_text(''.join((f"file '{s.as_posix()}'\n" for s in seg_files)), 'utf-8')
    silent = work / 'video.mp4'
    ff.ffmpeg(['-f', 'concat', '-safe', '0', '-i', lst, '-c', 'copy', silent])
    voice = work / 'voice.wav'
    loud = 'loudnorm=I=-14:TP=-1.5:LRA=11'
    if voice_src:
        ff.ffmpeg(['-i', voice_src, '-filter_complex', f'[0:a]aresample=48000,{loud}[a]', '-map', '[a]', '-ac', '2', voice])
    else:
        args, chains = ([], [])
        for k, p in enumerate(parts):
            args += ['-i', p['file']]
            ms = int(p['start'] * 1000)
            chains.append(f'[{k}:a]aresample=48000,adelay={ms}|{ms}[p{k}]')
        mix = ''.join((f'[p{k}]' for k in range(len(parts))))
        ff.ffmpeg([*args, '-filter_complex', ';'.join(chains) + f';{mix}amix=inputs={len(parts)}:normalize=0:duration=longest,{loud}[a]', '-map', '[a]', '-ac', '2', voice])
    ass = work / 'subs.ass'
    ass.write_text(ff.ass_doc(events), 'utf-8')
    out = work / 'reel.mp4'
    ff.ffmpeg(['-i', silent, '-i', voice, '-filter_complex', f'[0:v]{ff.subtitles_filter(ass)}[v]', '-map', '[v]', '-map', '1:a', '-t', f'{total:.2f}', *ff.X264, *ff.AAC, '-movflags', '+faststart', '-map_metadata', '-1', out], timeout=1200)
    caption, _ = antislop.polish(llm, str(sc.get('caption', '')), 'caption', facts, (150, 600), gate=config.SLOP_GATE)
    tags = [t.strip('# ').lower() for t in sc.get('hashtags', []) if str(t).strip('# ')][:5]
    credit_names = sorted({c['channel'] for c in clips})
    return {'media': [out], 'format': 'reel', 'caption': caption, 'hashtags': tags, 'credit': 'Кадры: ' + ', '.join(credit_names) if credit_names else '', 'topic_key': story.get('topic_key', '')[:60], 'meta': {'original': True, 'duration': round(total, 1), 'lines': lines}}
