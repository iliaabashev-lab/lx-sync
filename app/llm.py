import base64
import json
import os
import re
import time
from pathlib import Path
import requests
from . import config
from .util import log
GEMINI = 'https://generativelanguage.googleapis.com/v1beta'
GROQ = 'https://api.groq.com/openai/v1'

class LLMError(RuntimeError):
    pass

def parse_json(text: str):
    t = text.strip()
    t = re.sub('^```(?:json)?\\s*|\\s*```$', '', t)
    try:
        return json.loads(t)
    except json.JSONDecodeError:
        start = min([i for i in (t.find('{'), t.find('[')) if i >= 0], default=-1)
        end = max(t.rfind('}'), t.rfind(']'))
        if start >= 0 and end > start:
            return json.loads(t[start:end + 1])
        raise

def _pick_flash(names):
    best, best_key = (None, None)
    for n in names:
        m = re.fullmatch('gemini-(\\d+(?:\\.\\d+)?)-flash(-[a-z0-9-]+)?', n)
        if not m:
            continue
        suffix = m.group(2) or ''
        if re.search('lite|tts|image|live|audio|embed|thinking', suffix):
            continue
        key = (float(m.group(1)), 0 if 'preview' in suffix or 'exp' in suffix else 1, -len(suffix))
        if best_key is None or key > best_key:
            best, best_key = (n, key)
    return best

class LLM:

    def __init__(self):
        self.gkey = os.getenv('GEMINI_API_KEY')
        self.groq_key = os.getenv('GROQ_API_KEY')
        if not self.gkey and (not self.groq_key):
            raise LLMError('не задан секрет GEMINI_API_KEY')
        self._gmodel = None
        self._groq_model = None
        self._last_call = 0.0
        self.gemini_day_exhausted = False
        self.calls = 0
        self._thinking_ok = True
        self.thinking = 'low'

    def gemini_model(self) -> str:
        if self._gmodel:
            return self._gmodel
        r = requests.get(f'{GEMINI}/models', params={'pageSize': 1000}, headers={'x-goog-api-key': self.gkey}, timeout=30)
        if r.status_code != 200:
            raise LLMError(f'Gemini список моделей: {r.status_code} {r.text[:200]}')
        names = [m['name'].split('/')[-1] for m in r.json().get('models', []) if 'generateContent' in m.get('supportedGenerationMethods', [])]
        if config.GEMINI_MODEL in names:
            self._gmodel = config.GEMINI_MODEL
            log(f'Gemini: модель {self._gmodel}')
        else:
            self._gmodel = _pick_flash(names)
            if not self._gmodel:
                raise LLMError('в аккаунте Gemini нет ни одной flash-модели')
            log(f'Gemini: {config.GEMINI_MODEL} недоступна, беру {self._gmodel}')
        return self._gmodel

    def _gemini(self, parts, system=None, json_mode=True, temperature=0.8, deep=False):
        model = self.gemini_model()
        body = {'contents': [{'role': 'user', 'parts': parts}], 'generationConfig': {'temperature': temperature}}
        if system:
            body['systemInstruction'] = {'parts': [{'text': system}]}
        if json_mode:
            body['generationConfig']['responseMimeType'] = 'application/json'
        if self._thinking_ok and re.match('gemini-[3-9]', model):
            body['generationConfig']['thinkingConfig'] = {'thinkingLevel': 'high' if deep else self.thinking}
        for attempt in range(4):
            wait = config.GEMINI_MIN_INTERVAL_S - (time.time() - self._last_call)
            if wait > 0:
                time.sleep(wait)
            self._last_call = time.time()
            try:
                r = requests.post(f'{GEMINI}/models/{model}:generateContent', json=body, headers={'x-goog-api-key': self.gkey}, timeout=300)
            except (requests.Timeout, requests.ConnectionError) as e:
                log(f'Gemini {model}: нет ответа ({type(e).__name__}), повтор {attempt + 1}')
                time.sleep(10 * (attempt + 1))
                continue
            self.calls += 1
            if r.status_code == 400 and 'thinking' in r.text.lower() and ('thinkingConfig' in body['generationConfig']):
                self._thinking_ok = False
                del body['generationConfig']['thinkingConfig']
                continue
            if r.status_code == 200:
                data = r.json()
                cand = (data.get('candidates') or [{}])[0]
                text = ''.join((p.get('text', '') for p in cand.get('content', {}).get('parts', []) if not p.get('thought')))
                if not text.strip():
                    raise LLMError(f"Gemini пустой ответ ({cand.get('finishReason')})")
                return text
            if r.status_code == 429:
                if 'PerDay' in r.text or 'per day' in r.text.lower():
                    self.gemini_day_exhausted = True
                    raise LLMError('Gemini: дневной лимит исчерпан')
                log(f'Gemini {model}: 429, жду')
                m = re.search('"retryDelay":\\s*"(\\d+)', r.text)
                time.sleep(min(int(m.group(1)) + 1 if m else 20 * (attempt + 1), 65))
                continue
            if r.status_code in (500, 502, 503, 504):
                log(f'Gemini {model}: {r.status_code}, повтор {attempt + 1}')
                time.sleep(8 * (attempt + 1))
                continue
            raise LLMError(f'Gemini {r.status_code}: {r.text[:300]}')
        raise LLMError('Gemini не ответил после повторов')

    def groq_model(self) -> str:
        if self._groq_model:
            return self._groq_model
        r = requests.get(f'{GROQ}/models', headers={'Authorization': f'Bearer {self.groq_key}'}, timeout=30)
        have = {m['id'] for m in r.json().get('data', [])} if r.status_code == 200 else set()
        self._groq_model = next((m for m in config.GROQ_TEXT_MODELS if m in have), config.GROQ_TEXT_MODELS[-1])
        return self._groq_model

    def _groq(self, system, user, json_mode=True, temperature=0.8):
        body = {'model': self.groq_model(), 'temperature': temperature, 'messages': ([{'role': 'system', 'content': system}] if system else []) + [{'role': 'user', 'content': user}]}
        if json_mode:
            body['response_format'] = {'type': 'json_object'}
        for attempt in range(3):
            r = requests.post(f'{GROQ}/chat/completions', json=body, headers={'Authorization': f'Bearer {self.groq_key}'}, timeout=120)
            self.calls += 1
            if r.status_code == 200:
                return r.json()['choices'][0]['message']['content']
            if r.status_code == 429:
                time.sleep(float(r.headers.get('retry-after', 20)))
                continue
            raise LLMError(f'Groq {r.status_code}: {r.text[:300]}')
        raise LLMError('Groq: лимит запросов')

    def chat(self, system: str, user: str, json_mode=True, temperature=0.8, deep=False):
        errors = []
        if self.gkey and (not self.gemini_day_exhausted):
            try:
                text = self._gemini([{'text': user}], system, json_mode, temperature, deep)
                return parse_json(text) if json_mode else text.strip()
            except (LLMError, json.JSONDecodeError, requests.RequestException) as e:
                errors.append(f'Gemini: {e}')
        if self.groq_key:
            try:
                text = self._groq(system, user, json_mode, temperature)
                return parse_json(text) if json_mode else text.strip()
            except (LLMError, json.JSONDecodeError, requests.RequestException) as e:
                errors.append(f'Groq: {e}')
        raise LLMError('; '.join(errors) or 'нет доступного провайдера')

    def transcribe(self, audio: Path) -> dict:
        errors = []
        try:
            from . import stt
            return stt.transcribe(audio)
        except Exception as e:
            errors.append(f'Whisper: {e}')
            log(f'Whisper не сработал, беру API: {e}')
        if self.groq_key:
            try:
                with open(audio, 'rb') as f:
                    r = requests.post(f'{GROQ}/audio/transcriptions', headers={'Authorization': f'Bearer {self.groq_key}'}, files={'file': (audio.name, f, 'audio/mpeg')}, data={'model': config.GROQ_STT_MODEL, 'response_format': 'verbose_json', 'timestamp_granularities[]': 'segment'}, timeout=180)
                if r.status_code == 200:
                    d = r.json()
                    segs = [{'start': float(s['start']), 'end': float(s['end']), 'text': s['text'].strip(), 'no_speech': float(s.get('no_speech_prob', 0))} for s in d.get('segments', [])]
                    return {'language': d.get('language', ''), 'segments': segs}
                errors.append(f'Groq STT {r.status_code}: {r.text[:200]}')
            except requests.RequestException as e:
                errors.append(f'Groq STT: {e}')
        if self.gkey:
            prompt = 'Распознай речь в аудио. Верни JSON {"language": код языка ISO-639-1 или "none", "segments": [{"start": сек, "end": сек, "text": фраза на языке оригинала}]}. Музыку, шум моторов и звуки механизмов не записывай. Если речи нет, segments пустой.'
            b64 = base64.b64encode(audio.read_bytes()).decode()
            text = self._gemini([{'inline_data': {'mime_type': 'audio/mp3', 'data': b64}}, {'text': prompt}], json_mode=True, temperature=0.1)
            d = parse_json(text)
            segs = [{'start': float(s['start']), 'end': float(s['end']), 'text': str(s['text']).strip(), 'no_speech': 0.0} for s in d.get('segments', []) if str(s.get('text', '')).strip()]
            return {'language': d.get('language', ''), 'segments': segs}
        raise LLMError('; '.join(errors) or 'нет провайдера распознавания речи')
