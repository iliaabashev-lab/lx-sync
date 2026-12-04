import asyncio
from pathlib import Path
from . import config

async def _synth(text, out, voice, rate):
    import edge_tts
    try:
        comm = edge_tts.Communicate(text, voice, rate=rate, boundary='WordBoundary')
    except TypeError:
        comm = edge_tts.Communicate(text, voice, rate=rate)
    words = []
    with open(out, 'wb') as f:
        async for chunk in comm.stream():
            if chunk['type'] == 'audio':
                f.write(chunk['data'])
            elif chunk['type'] == 'WordBoundary':
                start = chunk['offset'] / 10000000.0
                words.append({'start': start, 'end': start + chunk['duration'] / 10000000.0, 'text': chunk['text']})
    return words
GEMINI = 'https://generativelanguage.googleapis.com/v1beta'
_tts_model = None

def _gemini_tts_model(key: str) -> str:
    global _tts_model
    if _tts_model:
        return _tts_model
    import os
    import re
    import requests
    if os.getenv('GEMINI_TTS_MODEL'):
        _tts_model = os.getenv('GEMINI_TTS_MODEL')
        return _tts_model
    r = requests.get(f'{GEMINI}/models', params={'pageSize': 1000}, headers={'x-goog-api-key': key}, timeout=30)
    names = [m['name'].split('/')[-1] for m in r.json().get('models', [])] if r.status_code == 200 else []
    cands = [n for n in names if 'tts' in n and 'flash' in n]
    if not cands:
        raise RuntimeError('в аккаунте Gemini нет модели озвучки')

    def ver(n):
        m = re.search('gemini-(\\d+(?:\\.\\d+)?)', n)
        return float(m.group(1)) if m else 0
    _tts_model = max(cands, key=ver)
    return _tts_model

def gemini_synth(key: str, text: str, out: Path, voice: str=None, style: str=None) -> Path:
    import base64
    import os
    import re
    import time
    import wave
    import requests
    model = _gemini_tts_model(key)
    body = {'contents': [{'parts': [{'text': (style or 'Прочитай по-русски как ведущий техноблога о роботах: живо, уверенно, в хорошем темпе, без пафоса и без длинных пауз между фразами.') + ' Названия моделей произноси по-английски.\n\n' + text}]}], 'generationConfig': {'responseModalities': ['AUDIO'], 'speechConfig': {'voiceConfig': {'prebuiltVoiceConfig': {'voiceName': voice or (os.getenv('GEMINI_TTS_VOICE') or 'Charon')}}}}}
    for attempt in range(3):
        r = requests.post(f'{GEMINI}/models/{model}:generateContent', json=body, headers={'x-goog-api-key': key}, timeout=180)
        if r.status_code == 200:
            part = r.json()['candidates'][0]['content']['parts'][0]['inlineData']
            pcm = base64.b64decode(part['data'])
            m = re.search('rate=(\\d+)', part.get('mimeType', ''))
            with wave.open(str(out), 'wb') as w:
                w.setnchannels(1)
                w.setsampwidth(2)
                w.setframerate(int(m.group(1)) if m else 24000)
                w.writeframes(pcm)
            return out
        if r.status_code in (429, 500, 503) and attempt < 2:
            time.sleep(25 * (attempt + 1))
            continue
        raise RuntimeError(f'Gemini TTS {r.status_code}: {r.text[:200]}')
    raise RuntimeError('Gemini TTS не ответил')

def synth(text: str, out: Path, voice=None, rate=None, retries=2) -> list:
    import os
    last = None
    for v in dict.fromkeys([voice or config.TTS_VOICE, 'ru-RU-SvetlanaNeural']):
        for _ in range(retries):
            try:
                words = asyncio.run(_synth(text, str(out), v, rate or config.TTS_RATE))
                if Path(out).exists() and Path(out).stat().st_size > 1000:
                    return words
                last = RuntimeError('edge-tts вернул пустой звук')
            except Exception as e:
                last = e
    key = os.getenv('GEMINI_API_KEY')
    if key:
        try:
            gemini_synth(key, text, Path(out))
            return []
        except Exception as e:
            last = e
    raise RuntimeError(f'озвучка не удалась ({text[:60]!r}): {last}')
