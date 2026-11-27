import re
from pathlib import Path
from .. import antislop, config, prompts, tts
from ..sources import videos
from ..util import log
from . import ff
CHARS_PER_SEC = 14.5
MAX_TEMPO = 1.3

def _merge_segments(segs, limit):
    out = []
    for s in segs:
        if s['start'] >= limit:
            break
        s = dict(s, end=min(s['end'], limit))
        if out and s['start'] - out[-1]['end'] < 0.25 and (s['end'] - out[-1]['start'] <= 7):
            out[-1]['end'] = s['end']
            out[-1]['text'] += ' ' + s['text']
        else:
            out.append(s)
    return out

def _clean_hook(hook: str, fallback: str) -> str:
    hook = re.sub('[!?.…«»\\"]+', '', hook or '').strip()
    words = hook.split()
    if not 2 <= len(words) <= 8 or antislop.scan(hook, 'caption').hard:
        hook = fallback
    return ' '.join(hook.split()[:8])

def build(llm, video: dict, work: Path, src: Path=None) -> dict:
    work.mkdir(parents=True, exist_ok=True)
    src = src or videos.download(video['url'], work)
    info = ff.probe(src)
    if info['duration'] < config.REEL_MIN_SEC:
        raise RuntimeError('ролик короче минимума')
    dur = min(info['duration'], config.REEL_MAX_SEC)
    segs, lang = ([], '')
    if info['audio']:
        audio = work / 'speech.mp3'
        ff.ffmpeg(['-i', src, '-t', f'{dur:.2f}', '-vn', '-ac', '1', '-ar', '16000', '-b:a', '48k', audio])
        tr = llm.transcribe(audio)
        lang = (tr.get('language') or '').lower()
        segs = [s for s in tr['segments'] if s['text'] and s.get('no_speech', 0) < 0.6]
    words = sum((len(s['text'].split()) for s in segs))
    coverage = sum((min(s['end'], dur) - s['start'] for s in segs if s['start'] < dur)) / dur
    speech = words >= 8 and coverage >= 0.2 and (not lang.startswith(('ru', 'russian')))
    log(f"речь: {speech} (язык {lang or '—'}, слов {words}, покрытие {coverage:.0%})")
    transcript = ' '.join((s['text'] for s in segs))[:1500] if segs else 'нет'
    pack = llm.chat(prompts.VOICE, prompts.REEL_PACKAGE.format(channel=video['channel'], title=video['title'], description=video['description'][:500], transcript=transcript, style=antislop.STYLE_RULES), temperature=0.8)
    facts = f"{video['channel']}\n{video['title']}\n{video['description']}\n{transcript}"
    caption, _ = antislop.polish(llm, str(pack.get('caption', '')), 'caption', facts, (150, 600), gate=config.SLOP_GATE)
    hook = _clean_hook(str(pack.get('hook', '')), 'Свежий тест робота')
    events = [{'start': 0, 'end': dur, 'style': 'Credit', 'text': f"видео: {video['channel']}"[:60]}]
    inputs = ['-i', src]
    voice_wav = None
    if speech:
        lines = _merge_segments(segs, dur)
        items = '\n'.join((f"{i}. [лимит {max(12, int((l['end'] - l['start']) * CHARS_PER_SEC))} знаков] {l['text']}" for i, l in enumerate(lines)))
        tr_ru = llm.chat(prompts.VOICE, prompts.TRANSLATE.format(items=items), temperature=0.4)
        ru = {int(x['i']): str(x.get('ru', '')).strip() for x in tr_ru.get('lines', []) if 'i' in x}
        placed, cursor = ([], 0.0)
        for i, l in enumerate(lines):
            text = ru.get(i, '')
            if not text:
                continue
            start = max(l['start'], cursor)
            if start >= dur - 0.5:
                break
            nxt = lines[i + 1]['start'] if i + 1 < len(lines) else dur
            mp3 = work / f'v{i}.mp3'
            try:
                tts.synth(text, mp3)
            except Exception as e:
                log(f'фраза без озвучки: {e}')
                continue
            d = ff.audio_duration(mp3)
            avail = max(0.6, nxt - start - 0.08)
            tempo = min(MAX_TEMPO, max(1.0, d / avail))
            real = d / tempo
            if start + real > dur:
                break
            placed.append({'file': mp3, 'start': start, 'tempo': tempo, 'len': real, 'text': text})
            cursor = start + real + 0.05
        if not placed:
            speech = False
        else:
            args, chains = ([], [])
            for k, p in enumerate(placed):
                args += ['-i', p['file']]
                ms = int(p['start'] * 1000)
                chains.append(f"[{k}:a]aresample=48000,atempo={p['tempo']:.3f},adelay={ms}|{ms}[p{k}]")
            mix = ''.join((f'[p{k}]' for k in range(len(placed))))
            fc = ';'.join(chains) + f';{mix}amix=inputs={len(placed)}:normalize=0:duration=longest,apad=whole_dur={dur:.2f}[vo]'
            voice_wav = work / 'voice.wav'
            ff.ffmpeg([*args, '-filter_complex', fc, '-map', '[vo]', '-t', f'{dur:.2f}', '-ac', '2', voice_wav])
            for p in placed:
                chunks = ff.wrap_chunks(p['text'])
                total = sum((len(c) for c in chunks))
                t = p['start']
                for c in chunks:
                    span = p['len'] * len(c) / total
                    events.append({'start': t, 'end': t + span, 'style': 'Sub', 'text': c})
                    t += span
            inputs += ['-i', voice_wav]
    if not speech:
        events.append({'start': 0.15, 'end': 3.6, 'style': 'Hook', 'tags': '{\\fad(180,260)}', 'text': hook})
    ass = work / 'subs.ass'
    ass.write_text(ff.ass_doc(events), 'utf-8')
    vf = ff.frame_filter(info['w'], info['h'], '0:v', 'fv') + f';[fv]{ff.subtitles_filter(ass)}[v]'
    loud = 'loudnorm=I=-14:TP=-1.5:LRA=11'
    if speech and info['audio']:
        af = f'[0:a]aresample=48000,volume=0.6[o];[1:a]asplit=2[s1][s2];[o][s1]sidechaincompress=threshold=0.012:ratio=16:attack=10:release=400[d];[d][s2]amix=inputs=2:duration=first:normalize=0,{loud}[a]'
    elif speech:
        af = f'[1:a]{loud}[a]'
    elif info['audio']:
        af = f'[0:a]aresample=48000,{loud}[a]'
    else:
        inputs += ['-f', 'lavfi', '-i', 'anullsrc=r=48000:cl=stereo']
        af = '[1:a]anull[a]'
    out = work / 'reel.mp4'
    ff.ffmpeg([*inputs, '-filter_complex', f'{vf};{af}', '-map', '[v]', '-map', '[a]', '-t', f'{dur:.2f}', *ff.X264, *ff.AAC, '-movflags', '+faststart', '-map_metadata', '-1', out], timeout=1200)
    tags = [t.strip('# ').lower() for t in pack.get('hashtags', []) if str(t).strip('# ')][:5]
    return {'media': [out], 'format': 'reel', 'caption': caption, 'hashtags': tags, 'credit': f"Видео: {video['channel']} ({('YouTube' if video['platform'] == 'youtube' else 'Reddit')})", 'topic_key': str(pack.get('topic_key') or video['key'])[:60], 'meta': {'speech': speech, 'lang': lang, 'hook': hook, 'duration': round(dur, 1)}}
