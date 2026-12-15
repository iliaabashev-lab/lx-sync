import re
from pathlib import Path
from .. import antislop, config, music, prompts, tts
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
REAL_CHECK = 'Проверь подлинность ролика для блога о реальной робототехнике. Ниже три кадра из ролика.\nКанал: {channel}\nЗаголовок: {title}\n\nОтветь, настоящая ли это съёмка того робота, о котором заявлено. Признаки подделки: человек в костюме робота,\nсгенерированное ИИ видео (плывущие детали, руки, текст), CGI или анимация, игрушка, монтаж чужих кадров.\nОтдельно: если в ролике знаменитый робот (Tesla Optimus, Figure, Atlas, Unitree H2 и подобные) в случайной\nобстановке (гараж, мастерская, улица, магазин), а канал не официальный канал компании и не известное издание,\nсчитай ролик подделкой, пока кадры явно не доказывают обратное.\nТема блога: человекоподобные роботы, роботы-курьеры и робособаки. Если главный объект в кадре другой\n(мотоцикл, машина, дрон, манипулятор, человек), ответь real=false с причиной «не по теме».\n{mode}\n\nЕщё найди вшитый в картинку текст субтитров или подписей (не логотип канала в углу): на каком участке высоты\nкадра он стоит хотя бы на одном кадре. subs = [верх, низ] в долях высоты кадра (0 = верхний край, 1 = нижний),\nплотно по границам букв, без запаса; null, если такого текста нет.\n\nИ подбери фоновую инструментальную музыку под настроение ролика: music = короткое описание на английском\n(жанр, 2–3 инструмента, настроение: драйвовое для трюков, боёв и скорости, спокойное для научных и тонких работ),\nbpm = темп 60–150.\n\nОтвет JSON: {{"real": true или false, "confidence": число 0..1, "reason": "одна фраза", "subs": [0.78, 0.92] или null,\n"music": "upbeat synthwave, punchy drums, bright arps", "bpm": 118}}'
FUN_MODE = 'Это развлекательный ролик: настоящие роботы, снятые камерой, в забавной ситуации (танец, бокс, мокап, люди рядом с роботами) — real=true. real=false для мультфильмов, 3D-анимации и игрушечных персонажей, для ИИ-видео и для ролика не по теме.'

class Fake(RuntimeError):
    pass
CLEAN_CHECK = 'Это 8 кадров готового ролика для русского Instagram.\nНаши надписи: русские субтитры белыми заглавными буквами с тёмной обводкой (в них бывают латинские названия),\nник @pro_robotoff сверху, мелкая серая подпись «видео: {channel}» слева, крупный заголовок на русском\nв первые секунды (любого цвета, на плашке или без). Русский текст вообще весь наш.\nНайди любой другой текст, наложенный поверх видео: иностранные субтитры; их куски или отдельные буквы,\nвыглядывающие из-под наших слов, слева, справа, сверху или снизу от них; вторую строку чужих субтитров\nдругого цвета; чужие ники @...; водяные знаки; подписи вроде «имя//TikTok». Текст, физически напечатанный\nна роботах и предметах в сцене (логотип на корпусе, вывеска), не считается.\nОтвет JSON: {{"foreign": true или false, "frames": [номера кадров с 1], "what": "что именно видно"}}'

def audio_bursts(path: Path) -> list:
    import subprocess
    import numpy as np
    raw = subprocess.run([ff.FF, '-v', 'error', '-i', str(path), '-ac', '1', '-ar', '48000', '-f', 's16le', '-'], capture_output=True, timeout=300).stdout
    x = np.frombuffer(raw, dtype=np.int16).astype(np.float32) / 32768
    k = len(x) // 480
    d = 20 * np.log10(np.sqrt((x[:k * 480].reshape(k, 480) ** 2).mean(1)) + 1e-09)
    return [round(i / 100, 2) for i in range(1, k - 6) if d[i] - d[i - 1] > 15 and d[i] > -20 and any((d[j - 1] - d[j] > 12 for j in range(i + 1, i + 6)))]

def verify_clean(llm, out: Path, dur: float, channel: str, work: Path, times: list=()):
    import base64
    parts = []
    times = sorted(times)
    pick = [times[int(i * len(times) / 6)] for i in range(min(6, len(times)))]
    pick += [dur * (0.06 + 0.88 * k / 7) for k in range(8 - len(pick))]
    for k, t in enumerate(sorted(pick)):
        f = work / f'clean{k}.jpg'
        ff.ffmpeg(['-ss', f'{min(t, dur - 0.1):.2f}', '-i', out, '-frames:v', '1', '-vf', 'scale=720:-2', '-q:v', '3', f])
        parts.append({'inline_data': {'mime_type': 'image/jpeg', 'data': base64.b64encode(f.read_bytes()).decode()}})
    parts.append({'text': CLEAN_CHECK.format(channel=channel)})
    try:
        from ..llm import parse_json
        res = parse_json(llm._gemini(parts, json_mode=True, temperature=0.1))
        if isinstance(res, list):
            res = (res or [{}])[0]
    except Exception as e:
        log(f'проверка чужих надписей не прошла: {str(e)[:120]}')
        return
    log(f'чужие надписи в готовом ролике: {res}')
    if res.get('foreign'):
        raise Fake(f"в готовом ролике видны чужие надписи: {str(res.get('what', ''))[:160]}")

def verify_real(llm, video: dict, src: Path, dur: float, work: Path):
    robot_rule = ' Обязательно: на кадрах хорошо виден настоящий робот (гуманоид, робот-собака или робот-курьер). Если робота на кадрах нет (только руки, люди, графики, датчики, перчатки) — real=false.'
    import base64
    parts = []
    for k, t in enumerate((0.2, 0.5, 0.8)):
        f = work / f'check{k}.jpg'
        ff.ffmpeg(['-ss', f'{dur * t:.2f}', '-i', src, '-frames:v', '1', '-vf', 'scale=512:-2', '-q:v', '4', f])
        parts.append({'inline_data': {'mime_type': 'image/jpeg', 'data': base64.b64encode(f.read_bytes()).decode()}})
    mode = FUN_MODE if video.get('kind') == 'fun' else ''
    parts.append({'text': REAL_CHECK.format(channel=video.get('channel', ''), title=video.get('title', ''), mode=mode) + robot_rule})
    try:
        from ..llm import parse_json
        res = parse_json(llm._gemini(parts, json_mode=True, temperature=0.1))
    except Exception as e:
        raise Fake(f'проверка подлинности не прошла: {e}')
    log(f'подлинность: {res}')
    if isinstance(res, list):
        res = (res or [{}])[0]
    why = str(res.get('reason', '')).lower()
    if not res.get('real') and 'робот' in why and ('нет' in why or 'отсутств' in why):
        raise Fake(f"в кадре нет робота: {res.get('reason', '')}")
    if video.get('owner_pick') or video.get('official'):
        return res
    if not res.get('real') or float(res.get('confidence', 0)) < 0.6:
        raise Fake(f"похоже на подделку: {res.get('reason', '')}")
    return res
HANDLE = '@pro_robotoff'

def handle_event(wm, info, dur, vert) -> dict:
    if wm:
        cy, hgt, cx, wid = wm
        if vert:
            k = max(ff.W / info['w'], ff.H / info['h'])
            y = cy * info['h'] * k - (info['h'] * k - ff.H) / 2
            x = cx * info['w'] * k - (info['w'] * k - ff.W) / 2
            need, fs = (wid * info['w'] * k + 24, hgt * info['h'] * k * 1.55)
        else:
            fh = 1180 * info['h'] / info['w']
            y, x = ((ff.H - fh) / 2 + cy * fh, (ff.W - 1180) / 2 + cx * 1180)
            need, fs = (wid * 1180 + 24, hgt * fh * 1.55)
        fs = int(min(90, max(34, fs * 1.1)))
        bord = max(6, fs // 6)
        need += 40
        try:
            from PIL import ImageFont
            ours = ImageFont.truetype(str(ff.font('bold')), fs).getlength(HANDLE)
        except Exception:
            ours = len(HANDLE) * 0.6 * fs
        sx = min(240, max(100, int(100 * need / max(1.0, ours + 2 * bord)) + 1))
        half = ours * sx / 200 + bord
        x = min(ff.W - 20 - half, max(20 + half, x))
        log(f'ник чужого канала сверху закрыт нашим: y={int(y)}, кегль {fs}')
        tags = f'{{\\an5\\pos({int(x)},{int(y)})\\fs{fs}\\fscx{sx}\\bord{bord}\\blur2\\q2}}'
    else:
        tags = '{\\an8\\pos(540,150)\\fs52\\bord6\\blur2\\q2}'
    return {'start': 0, 'end': dur, 'style': 'Sub', 'text': HANDLE, 'tags': tags}
OCR_PROMPT = 'На картинках пронумерованные полоски из кадров одного ролика про роботов: на каждой строка\nвшитых субтитров (номер слева). Прочитай текст каждой полоски и переведи на русский в контексте всего ролика.\nНаш перевод ляжет поверх их строки и должен закрыть её целиком, поэтому по числу букв он близок к оригиналу\n(от 85 % до 110 % его длины): короче нельзя, края их строки выглянут. Разговорный, без пояснений.\nПустая полоска или не текст → "". Строка только из названия компании, модели, логотипа или ника → "" (её не трогаем).\nОтвет JSON: {"items": [{"i": номер, "text": "оригинал", "ru": "перевод"}]}'

def read_captions(llm, work: Path, track: list, hh: float, fps: int=8) -> list:
    import base64
    import numpy as np
    from PIL import Image, ImageDraw
    frames = sorted((work / 'track').glob('t*.png'))
    segs, prev = ([], None)
    for i, (f, (t, c)) in enumerate(zip(frames, track)):
        if c is None:
            prev = None
            continue
        a = np.asarray(Image.open(f), dtype=np.int16)
        h = a.shape[0]
        y0, y1 = (max(0, int((c - hh) * h)), min(h, int((c + hh) * h) + 1))
        band = a[y0:y1]
        mask = np.abs(band[:, 2:] - band[:, :-2]) > 40
        sig = mask[:, :mask.shape[1] // 4 * 4].reshape(mask.shape[0], -1, 4).any(axis=2)
        new = prev is None or abs(c - prev[0]) > 0.02 or sig.shape != prev[1].shape
        if not new:
            inter, union = ((sig & prev[1]).sum(), (sig | prev[1]).sum())
            new = union > 0 and inter / union < 0.45
        cols = np.nonzero(mask.sum(axis=0) >= 2)[0]
        full = 0.0
        if len(cols):
            W, gap = (mask.shape[1], max(4, int(0.08 * mask.shape[1])))
            c0 = int(cols[np.argmin(np.abs(cols - W / 2))])
            l = r = c0
            for x in cols[cols > c0]:
                if x - r > gap:
                    break
                r = x
            for x in cols[cols < c0][::-1]:
                if l - x > gap:
                    break
                l = x
            full = min(1.0, (r - l + 6) / W)
        if new:
            segs.append({'start': i / fps, 'end': (i + 1) / fps, 'frame': f, 'rows': (y0, y1), 'full_w': full})
        else:
            segs[-1].update(end=(i + 1) / fps, frame=f, rows=(y0, y1), full_w=max(segs[-1]['full_w'], full))
        prev = (c, sig)
    segs = [s for s in segs if s['end'] - s['start'] >= 0.2]
    if not segs or len(segs) > 240:
        log(f'подписи без речи: кусков {len(segs)}, читать не берусь')
        return []
    parts = []
    for k in range(0, len(segs), 16):
        strips = []
        for j, s in enumerate(segs[k:k + 16], start=k):
            im = Image.open(s['frame']).convert('L').crop((0, s['rows'][0], 540, s['rows'][1]))
            canvas = Image.new('L', (600, im.height + 8), 255)
            canvas.paste(im, (60, 4))
            ImageDraw.Draw(canvas).text((4, canvas.height // 2 - 6), str(j), fill=0)
            strips.append(canvas)
        sheet = Image.new('L', (600, sum((x.height for x in strips))), 255)
        y = 0
        for x in strips:
            sheet.paste(x, (0, y))
            y += x.height
        f = work / f'ocr{k}.png'
        sheet.save(f)
        parts.append({'inline_data': {'mime_type': 'image/png', 'data': base64.b64encode(f.read_bytes()).decode()}})
    parts.append({'text': OCR_PROMPT})
    try:
        from ..llm import parse_json
        res = parse_json(llm._gemini(parts, json_mode=True, temperature=0.2))
        if isinstance(res, list):
            res = {'items': res}
        ru = {int(x['i']): str(x.get('ru', '')).strip() for x in res.get('items', []) if 'i' in x and str(x.get('ru', '')).strip().lower() != str(x.get('text', '')).strip().lower()}
    except Exception as e:
        log(f'чтение их подписей не удалось: {str(e)[:120]}')
        return []
    out, lead, last_end = ([], None, -1.0)
    for j, s in enumerate(segs):
        text = ru.get(j, '')
        if s['start'] - last_end >= 0.3:
            lead = None
        last_end = s['end']
        if not text:
            lead = s['start'] if lead is None else lead
            continue
        if lead is not None and (not (out and out[-1]['text'] == text)):
            s = {**s, 'start': lead}
        lead = None
        if out and out[-1]['text'] == text and (s['start'] - out[-1]['end'] < 0.3):
            out[-1]['end'] = s['end']
            out[-1]['full_w'] = max(out[-1]['full_w'], s['full_w'])
        else:
            out.append({'start': s['start'], 'end': s['end'], 'style': 'Sub', 'text': text, 'full_w': s['full_w']})
    for k, e in enumerate(out):
        e['start'] = max(out[k - 1]['end'] if k else 0.0, e['start'] - 0.8)
    log(f'их подписи без речи прочитаны: кусков {len(segs)}, наших фраз {len(out)}: ' + ' | '.join((e['text'] for e in out[:8])))
    return out

def lufs_gain(path, target: float, dur: float=None) -> str:
    import subprocess
    args = [ff.FF, '-hide_banner', '-nostats', '-i', str(path)] + (['-t', f'{dur:.2f}'] if dur else []) + ['-vn', '-af', 'ebur128', '-f', 'null', '-']
    try:
        err = subprocess.run(args, capture_output=True, text=True, timeout=300).stderr
        cur = float(re.findall('I:\\s+(-?[\\d.]+) LUFS', err)[-1])
    except Exception as e:
        log(f'замер громкости не удался: {str(e)[:100]}')
        return 'volume=0dB'
    return 'volume=0dB' if cur < -70 else f'volume={max(-30.0, min(15.0, target - cur)):.1f}dB'

def keep_rows(subs) -> tuple:
    try:
        top, bottom = sorted((min(1.0, max(0.0, float(x))) for x in subs[:2]))
    except (TypeError, ValueError, IndexError):
        return (0.0, 1.0)
    top, bottom = (max(0.0, top - 0.03), min(1.0, bottom + 0.03))
    if bottom - top < 0.02:
        return (0.0, 1.0)
    if top >= 1 - bottom and top >= 0.75:
        return (0.0, top)
    if 1 - bottom > top and 1 - bottom >= 0.75:
        return (bottom, 1.0)
    raise Fake('вшитые субтитры посередине кадра: убрать их без порчи картинки нельзя')

def measure_caption(src, dur, band, work: Path) -> list:
    try:
        import numpy as np
        from PIL import Image
        top, bottom = sorted((min(1.0, max(0.0, float(x))) for x in band[:2]))
        ff.ffmpeg(['-i', src, '-t', f'{dur:.2f}', '-vf', f'fps={20 / dur:.4f},scale=540:-2,format=gray', str(work / 'cap%02d.png')])
        frames = sorted(work.glob('cap*.png'))
        acc = None
        for f in frames:
            a = np.asarray(Image.open(f), dtype=np.int16)
            d = max(2, a.shape[1] // 180)
            br, dk = (a > 200, a < 80)
            edge = br[:, d:-d] & (dk[:, :-2 * d] | dk[:, 2 * d:])
            row = edge.sum(axis=1).astype(float)
            acc = row if acc is None else acc + row
        h = len(acc)
        lo, hi = (max(0, int((top - 0.08) * h)), min(h, int((bottom + 0.08) * h)))
        zone = acc[lo:hi] / max(1, len(frames))
        if zone.max() < 4:
            return band
        peak = int(zone.argmax())
        med = float(np.median(zone))
        thr = med + (zone.max() - med) * 0.5
        a0 = peak
        while a0 > 0 and zone[a0 - 1] >= thr:
            a0 -= 1
        b0 = peak
        while b0 < len(zone) - 1 and zone[b0 + 1] >= thr:
            b0 += 1
        res = [max(0.0, (lo + a0) / h - 0.005), min(1.0, (lo + b0 + 1) / h + 0.005)]
        log(f'подписи исходника по пикселям: {res[0]:.3f}–{res[1]:.3f} (Gemini: {top:.2f}–{bottom:.2f})')
        return res
    except Exception as e:
        log(f'замер подписей не удался: {str(e)[:120]}')
        return band

def find_static(frames: list) -> list:
    import numpy as np
    from PIL import Image
    if len(frames) < 8:
        return []
    sm = sq = None
    for f in frames:
        a = np.asarray(Image.open(f), dtype=np.float32)
        sm = a.copy() if sm is None else sm + a
        sq = a * a if sq is None else sq + a * a
    n = len(frames)
    M = sm / n
    S = np.sqrt(np.maximum(0.0, sq / n - M * M))
    W, d = (M.shape[1], max(2, M.shape[1] // 180))
    grad = np.maximum(np.abs(M[:, d:-d] - M[:, :-2 * d]), np.abs(M[:, d:-d] - M[:, 2 * d:]))
    F = (S[:, d:-d] < 14) & (M[:, d:-d] > 170) & (grad > 35)
    h = F.shape[0]
    rows = np.nonzero(F.sum(axis=1) >= 3)[0]
    if not len(rows):
        return []
    groups, start = ([], rows[0])
    for a, b in zip(rows, rows[1:]):
        if b - a > max(2, int(0.015 * h)):
            groups.append((start, a))
            start = b
    groups.append((start, rows[-1]))
    out = []
    for y0, y1 in groups:
        hh = (y1 - y0 + 1) / h
        on = np.nonzero(F[y0:y1 + 1].any(axis=0))[0]
        if not 0.006 <= hh <= 0.2 or len(on) < 4:
            continue
        letters = 1 + int(np.sum(np.diff(on) > 1))
        span = (on.max() - on.min() + 1) / W
        if letters < 5 or not 0.05 <= span <= 0.95:
            continue
        out.append(((y0 + y1 + 1) / 2 / h, hh, (on.min() + on.max() + 1 + 2 * d) / 2 / W, span + 0.015))
    return out

def pick_watermark(static: list):
    for b in static:
        if 0.02 <= b[0] <= 0.3 and b[1] <= 0.05 and (0.15 <= b[3] <= 0.6):
            return b
    return None

def trailing_black(work: Path, n: int, fps: int=8) -> float:
    import numpy as np
    from PIL import Image
    frames = sorted((work / 'track').glob('t*.png'))[:n]
    k = 0
    for f in reversed(frames):
        a = np.asarray(Image.open(f), dtype=np.uint8)
        if (a > 40).mean() > 0.06:
            break
        k += 1
    return k / fps

def caption_track(src, dur, work: Path, fps: int=8) -> tuple:
    import numpy as np
    from PIL import Image
    folder = work / 'track'
    folder.mkdir(exist_ok=True)
    ff.ffmpeg(['-i', src, '-t', f'{dur:.2f}', '-vf', f'fps={fps},scale=540:-2,format=gray', str(folder / 't%04d.png')])
    static = caption_track.static = find_static(sorted(folder.glob('t*.png')))
    caption_track.watermark = pick_watermark(static)
    raw, heights = ([], [])
    for i, f in enumerate(sorted(folder.glob('t*.png'))):
        a = np.asarray(Image.open(f), dtype=np.int16)
        h, d = (a.shape[0], max(2, a.shape[1] // 180))
        br, dk = (a > 200, a < 80)
        edge = br[:, d:-d] & (dk[:, :-2 * d] | dk[:, 2 * d:])
        prof = edge.sum(axis=1).astype(float)
        prof = np.convolve(prof, np.ones(3) / 3, mode='same')
        for b in static:
            prof[max(0, int((b[0] - b[1] / 2 - 0.01) * h)):int((b[0] + b[1] / 2 + 0.01) * h) + 1] = 0
        lo, hi = (int(0.08 * h), int(0.93 * h))
        z = prof[lo:hi]
        cands = []
        if z.max() >= 6:
            thr = max(6.0, float(z.max()) * 0.3)
            y = 0
            while y < len(z):
                if z[y] < thr:
                    y += 1
                    continue
                y1 = y
                while y1 + 1 < len(z) and z[y1 + 1] >= thr * 0.6:
                    y1 += 1
                run = (y1 - y + 1) / h
                if 0.012 <= run <= 0.08:
                    wid = _word_width(edge[lo + y:lo + y1 + 1], d)
                    cands.append((float(z[y:y1 + 1].sum()), (2 * lo + y + y1 + 1) / 2 / h, run, wid))
                y = y1 + 1
        raw.append(((i + 0.5) / fps, cands))
    allc = [x[1] for _, cs in raw for x in cs]
    frames = list(raw)

    def freq(c):
        return sum((1 for _, cs in frames if any((abs(x[1] - c) <= 0.015 for x in cs)))) / max(1, len(frames))
    fcache, widths = ({}, {})
    for i, (t, cs) in enumerate(raw):
        best = None
        for sc, c, run, wid in cs:
            key = round(c, 3)
            fcache.setdefault(key, freq(c))
            if fcache[key] < 0.04:
                continue
            w = fcache[key] * sc ** 0.5
            if not best or w > best[0]:
                best = (w, c, run, wid)
        raw[i] = (t, best[1] if best else None)
        if best:
            heights.append(best[2])
            widths[round(t, 3)] = best[3]
    log(f'кандидатов высоты подписей: {len(allc)}')
    track = []
    for i, (t, c) in enumerate(raw):
        near = [x[1] for x in raw[max(0, i - 1):i + 2] if x[1] is not None]
        track.append((t, float(np.median(near)) if c is not None and len(near) >= 2 else c))
    stable, cur = ([], None)
    for i, (t, c) in enumerate(track):
        if c is not None and (cur is None or abs(c - cur) > 0.025):
            ahead = [x[1] for x in track[i + 1:i + 3] if x[1] is not None]
            if cur is None or (len(ahead) == 2 and all((abs(x - c) <= 0.025 for x in ahead))):
                cur = c
        stable.append((t, cur if c is not None else None))
    track = stable
    found = sum((1 for _, c in track if c is not None))
    log(f'подписи исходника найдены на {found} из {len(track)} кадров, высота букв {(np.median(heights) if heights else 0):.3f}')
    caption_track.widths = widths
    return (track, float(np.median(heights)) if len(heights) >= 3 else None)

def _word_width(rows, d) -> float:
    import numpy as np
    act = rows.any(axis=0)
    W = len(act)
    xs = np.nonzero(act)[0]
    if not len(xs):
        return 0.0
    gap = max(3, int(0.035 * W))
    c = int(xs[np.argmin(np.abs(xs - W / 2))])
    if abs(c - W / 2) > 0.15 * W:
        return 0.0
    l = r = c
    while True:
        nl = xs[(xs < l) & (xs >= l - gap)]
        if not len(nl):
            break
        l = int(nl.min())
    while True:
        nr = xs[(xs > r) & (xs <= r + gap)]
        if not len(nr):
            break
        r = int(nr.max())
    return (r - l + 1 + 4 * d) / W

def split_by_track(events: list, track: list, tol: float=0.025) -> list:
    known = [(t, c) for t, c in track if c is not None]
    if not known:
        return []

    def pos_at(t):
        return min(known, key=lambda x: abs(x[0] - t))[1]
    step = track[1][0] - track[0][0] if len(track) > 1 else 0.125
    out = []
    for e in events:
        cur_s, cur_c = (e['start'], pos_at(e['start'] + 0.01))
        for t, _ in track:
            if not e['start'] < t < e['end']:
                continue
            c = pos_at(t)
            if abs(c - cur_c) > tol:
                cut = t - step / 2
                if cut > cur_s + 0.05:
                    out.append({**e, 'start': cur_s, 'end': cut, 'center': cur_c})
                    cur_s = cut
                cur_c = c
        out.append({**e, 'start': cur_s, 'end': e['end'], 'center': cur_c})
    widths = getattr(caption_track, 'widths', {})
    for e in out:
        ws = [w for t, w in widths.items() if e['start'] - 0.1 <= t <= e['end'] + 0.1]
        e['theirs_w'] = max(e.pop('full_w', 0.0), sorted(ws)[int(len(ws) * 0.9)] if ws else 0.0)
    return out

def cover_style(subs, w, h, vertical) -> tuple:
    top, bottom = sorted((min(1.0, max(0.0, float(x))) for x in subs[:2]))
    if vertical:
        k = max(ff.W / w, ff.H / h)
        off = (h * k - ff.H) / 2
        y, band = ((top + bottom) / 2 * h * k - off, (bottom - top) * h * k)
    else:
        fh = 1180 * h / w
        y, band = ((ff.H - fh) / 2 + (top + bottom) / 2 * fh, (bottom - top) * fh)
    return (int(y), int(min(120, max(44, band * 1.55))))

def build(llm, video: dict, work: Path, src: Path=None) -> dict:
    work.mkdir(parents=True, exist_ok=True)
    src = src or videos.download(video['url'], work)
    info = ff.probe(src)
    if info['duration'] < config.REEL_MIN_SEC:
        raise RuntimeError('ролик короче минимума')
    if min(info['w'], info['h']) < 1080:
        raise Fake(f"качество ниже 1080p ({info['w']}×{info['h']})")
    dur = min(info['duration'], config.REEL_MAX_SEC)
    check = verify_real(llm, video, src, dur, work)
    cover, rows, ocr_subs = (None, (0.0, 1.0), [])
    pre_track, pre_h = caption_track(src, dur, work)
    tail = trailing_black(work, len(pre_track))
    if tail >= 1.0 and dur - tail >= config.REEL_MIN_SEC:
        dur -= tail - 0.3
        pre_track = [(t, c) for t, c in pre_track if t < dur]
        log(f'чёрная заставка в конце срезана: {tail:.1f} с')
    wm, static = (caption_track.watermark, caption_track.static)
    for b in static:
        if b is wm:
            continue
        try:
            k0, k1 = keep_rows([b[0] - b[1] / 2, b[0] + b[1] / 2])
        except Fake:
            raise Fake(f'постоянная чужая надпись посередине кадра (y={b[0]:.2f}, высота {b[1]:.2f}): закрыть её нельзя')
        rows = (max(rows[0], k0), min(rows[1], k1))
    if rows[1] - rows[0] < 0.75:
        raise Fake('постоянные чужие надписи и сверху, и снизу: срез съест больше четверти кадра')
    log(f"постоянные чужие надписи: {len(static)}, ник канала {('есть' if wm else 'нет')}, оставлена полоса {rows[0]:.2f}–{rows[1]:.2f}")
    segs, lang = ([], '')
    if info['audio']:
        audio = work / 'speech.mp3'
        ff.ffmpeg(['-i', src, '-t', f'{dur:.2f}', '-vn', '-ac', '1', '-ar', '16000', '-b:a', '48k', audio])
        tr = llm.transcribe(audio)
        lang = (tr.get('language') or '').lower()
        segs = [s for s in tr['segments'] if s['text'] and s.get('no_speech', 0) < 0.6]
    words = sum((len(s['text'].split()) for s in segs))
    coverage = sum((min(s['end'], dur) - s['start'] for s in segs if s['start'] < dur)) / dur
    reliable = lang[:2] in ('en', 'zh', 'ja', 'ko', 'de', 'fr', 'es', 'it', 'pt', 'uk', 'pl', 'tr')
    speech = words >= 8 and coverage >= 0.2 and reliable
    log(f"речь: {speech} (язык {lang or '—'}, слов {words}, покрытие {coverage:.0%})")
    found = sum((1 for _, c in pre_track if c is not None)) / max(1, len(pre_track))
    band = check.get('subs')
    if not band and pre_h and (found >= 0.5):
        cs = sorted((c for _, c in pre_track if c is not None))
        band = [cs[len(cs) // 2] - pre_h / 2, cs[len(cs) // 2] + pre_h / 2]
    if band:
        mid = (float(band[0]) + float(band[1])) / 2
        if not rows[0] < mid < rows[1] or any((abs(mid - b[0]) <= b[1] / 2 + 0.02 for b in static)):
            band = None
    if band:
        if speech:
            cover = measure_caption(src, dur, band, work)
        else:
            try:
                k0, k1 = keep_rows(band)
                rows = (max(rows[0], k0), min(rows[1], k1))
                if rows[1] - rows[0] < 0.75:
                    raise Fake('чужие надписи и сверху, и снизу: срез съест больше четверти кадра')
            except Fake:
                cover = measure_caption(src, dur, band, work)
                ocr_subs = read_captions(llm, work, pre_track, pre_h or cover[1] - cover[0])
                if not ocr_subs:
                    raise Fake('вшитые подписи посередине кадра: прочитать их не удалось')
    vert = info['w'] / info['h'] <= 0.7
    vinfo = info
    if rows != (0.0, 1.0):
        span = rows[1] - rows[0]

        def rm(c):
            return (c - rows[0]) / span
        pre_track = [(t, rm(c) if c is not None and rows[0] < c < rows[1] else None) for t, c in pre_track]
        pre_h = pre_h / span if pre_h else pre_h
        cover = [rm(cover[0]), rm(cover[1])] if cover else None
        wm = (rm(wm[0]), wm[1] / span, wm[2], wm[3]) if wm else None
        vinfo = {**info, 'h': info['h'] * span}
    transcript = ' '.join((s['text'] for s in segs))[:1500] if segs else 'нет'
    pack = llm.chat(prompts.VOICE, prompts.REEL_PACKAGE.format(channel=video['channel'], title=video['title'], description=video['description'][:500], transcript=transcript, style=antislop.STYLE_RULES), temperature=0.8)
    facts = f"{video['channel']}\n{video['title']}\n{video['description']}\n{transcript}"
    caption, _ = antislop.polish(llm, str(pack.get('caption', '')), 'caption', facts, (150, 600), gate=config.SLOP_GATE)
    hook = _clean_hook(str(pack.get('hook', '')), 'Свежий тест робота')
    events = [{'start': 0, 'end': dur, 'style': 'Credit', 'text': f"видео: {video['channel']}"[:60]}, handle_event(wm, vinfo, dur, vert)]
    inputs = ['-i', src]
    voice_wav = None
    qa_times = []

    def place(subs):
        track, cap_h = (pre_track, pre_h)
        hh = cap_h or cover[1] - cover[0]
        pieces = split_by_track(subs, track) if cap_h else []
        if not pieces:
            pieces = [{**e, 'center': (cover[0] + cover[1]) / 2} for e in subs]
        scale_w = max(ff.W / vinfo['w'], ff.H / vinfo['h']) * vinfo['w'] if vert else 1180
        try:
            from PIL import ImageFont
            fpath = str(ff.font('bold'))
        except Exception:
            ImageFont, fpath = (None, None)
        for e in pieces:
            e['text'] = e['text'].upper()
            y, fs = cover_style([e['center'] - hh / 2, e['center'] + hh / 2], vinfo['w'], vinfo['h'], vert)
            k = min(fs, int(1000 / (0.66 * max(1, len(e['text'])))))
            bord = max(8, k // 6)
            need = e.pop('theirs_w', 0.0) * scale_w + 48
            try:
                ours = ImageFont.truetype(fpath, k).getlength(e['text']) + 2 * bord
            except Exception:
                ours = len(e['text']) * 0.62 * k + 2 * bord
            sx = min(250, max(100, int(100 * need / max(1.0, ours)) + 1))
            if sx * ours / 100 > 1060:
                sx = max(100, int(100 * 1060 / ours))
            e['tags'] = f'{{\\an5\\pos(540,{y})\\fs{k}\\fscx{sx}\\bord{bord}\\blur2\\q2}}'
            e.pop('center', None)
        log(f'вшитые подписи: наши идут за ними, кусков {len(pieces)}, высота букв {hh:.3f}')
        qa_times.extend(((e['start'] + e['end']) / 2 for e in pieces))
        return pieces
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
                fo = max(0.0, p['len'] - 0.06 - 0.03)
                chains.append(f"[{k}:a]atrim=start=0.06,asetpts=PTS-STARTPTS,aresample=48000,atempo={p['tempo']:.3f},afade=t=in:d=0.03,afade=t=out:st={fo:.3f}:d=0.03,adelay={ms}|{ms}[p{k}]")
            mix = ''.join((f'[p{k}]' for k in range(len(placed))))
            end = placed[-1]['start'] + placed[-1]['len'] + 0.8
            if end < dur:
                dur = max(float(config.REEL_MIN_SEC), end)
                events[0]['end'] = dur
            fc = ';'.join(chains) + f';{mix}amix=inputs={len(placed)}:normalize=0:duration=longest,apad=whole_dur={dur:.2f}[vo]'
            voice_wav = work / 'voice.wav'
            ff.ffmpeg([*args, '-filter_complex', fc, '-map', '[vo]', '-t', f'{dur:.2f}', '-ac', '2', voice_wav])
            try:
                said = ' '.join((s['text'] for s in llm.transcribe(voice_wav)['segments']))
                want = sum((len(p['text'].split()) for p in placed))
                log(f'озвучка: {len(said.split())} слов при {want} в переводе: {said[:300]}')
            except Exception as e:
                log(f'контроль озвучки не прошёл: {str(e)[:120]}')
            subs = []
            if cover:
                cy, fs = cover_style(cover, vinfo['w'], vinfo['h'], vert)
                cover_chars = max(6, int(1000 / (0.66 * fs)))
            for p in placed:
                chunks = ff.wrap_chunks(p['text'], cover_chars if cover else 44)
                total = sum((len(c) for c in chunks))
                t = p['start']
                for c in chunks:
                    span = p['len'] * len(c) / total
                    subs.append({'start': t, 'end': t + span, 'style': 'Sub', 'text': c})
                    t += span
            if cover and subs:
                subs[0]['start'] = 0
                for a, b in zip(subs, subs[1:]):
                    a['end'] = b['start']
                subs[-1]['end'] = dur
                subs = place(subs)
            elif cover:
                raise Fake('вшитые подписи посередине кадра, а речи для своих субтитров нет')
            events += subs
            inputs += ['-i', voice_wav]
    if cover and (not speech):
        if not ocr_subs:
            raise Fake('вшитые подписи посередине кадра, а речи для своих субтитров нет')
        for e in ocr_subs:
            e['end'] = min(e['end'], dur)
        events += place([e for e in ocr_subs if e['start'] < dur - 0.2])
    elif not speech:
        events.append({'start': 0.15, 'end': 3.6, 'style': 'Hook', 'tags': '{\\fad(180,260)}', 'text': hook})
    ass = work / 'subs.ass'
    ass.write_text(ff.ass_doc(events), 'utf-8')
    if rows != (0.0, 1.0):
        y0, ch = (int(info['h'] * rows[0]) // 2 * 2, int(info['h'] * (rows[1] - rows[0])) // 2 * 2)
        log(f'субтитры исходника срезаны: оставлена полоса {rows[0]:.2f}–{rows[1]:.2f} высоты')
        vf = f'[0:v]crop=iw:{ch}:0:{y0}[c0];' + ff.frame_filter(info['w'], ch, 'c0', 'fv', fill=info['w'] / info['h'] <= 0.7)
    else:
        vf = ff.frame_filter(info['w'], info['h'], '0:v', 'fv')
    vf += f';[fv]{ff.subtitles_filter(ass)}[v]'
    lim = 'alimiter=limit=0.9:level=false'
    tune = music.make(check.get('music'), check.get('bpm'), dur, work / 'music.wav') if speech or not info['audio'] else None
    mi = inputs.count('-i')
    if tune:
        inputs += ['-i', tune]
        fade = f'afade=t=in:d=1,afade=t=out:st={max(0.0, dur - 2):.2f}:d=2'
    if speech:
        vloud = lufs_gain(voice_wav, -14) + ',agate=threshold=0.02:ratio=20:attack=25:release=250:range=0.002'
        if not tune:
            vloud += ',' + lim
        af = f'[1:a]{vloud}[vo];[{mi}:a]{lufs_gain(tune, -29)},{fade}[mu];[vo][mu]amix=inputs=2:duration=first:normalize=0,alimiter=limit=0.95[a]' if tune else f'[1:a]{vloud}[a]'
    elif info['audio']:
        af = f'[0:a]aresample=48000,{lufs_gain(src, -16, dur)}[or];[{mi}:a]{lufs_gain(tune, -24)},{fade}[mu];[or][mu]amix=inputs=2:duration=first:normalize=0,alimiter=limit=0.95[a]' if tune else f'[0:a]aresample=48000,{lufs_gain(src, -14, dur)},{lim}[a]'
    elif tune:
        af = f'[{mi}:a]{lufs_gain(tune, -16)},{fade},{lim}[a]'
    else:
        inputs += ['-f', 'lavfi', '-i', 'anullsrc=r=48000:cl=stereo']
        af = '[1:a]anull[a]'
    assert af.endswith('[a]')
    af = af[:-3] + '[a0];[a0]adeclick=w=55:o=75[a]'
    out = work / 'reel.mp4'
    ff.ffmpeg([*inputs, '-filter_complex', f'{vf};{af}', '-map', '[v]', '-map', '[a]', '-t', f'{dur:.2f}', *ff.X264, *ff.AAC, '-movflags', '+faststart', '-map_metadata', '-1', out], timeout=1200)
    try:
        clicks = audio_bursts(out)
    except Exception as e:
        clicks = []
        log(f'проверка щелчков не удалась: {str(e)[:120]}')
    log(f'щелчки в звуке: {len(clicks)} {clicks[:10]}')
    if speech and clicks:
        raise Fake(f'в звуке щелчки на {clicks[:5]} с')
    verify_clean(llm, out, dur, video.get('channel', ''), work, qa_times)
    tags = [t.strip('# ').lower() for t in pack.get('hashtags', []) if str(t).strip('# ')][:5]
    return {'media': [out], 'format': 'reel', 'caption': caption, 'hashtags': tags, 'credit': f"Видео: {video['channel']} ({('YouTube' if video.get('platform', 'youtube') == 'youtube' else 'Reddit')})", 'topic_key': str(pack.get('topic_key') or video['key'])[:60], 'meta': {'speech': speech, 'lang': lang, 'hook': hook, 'duration': round(dur, 1)}}
