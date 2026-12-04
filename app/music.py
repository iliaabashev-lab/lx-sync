import asyncio
import os
import wave
from pathlib import Path
from .util import log
MODEL = 'models/lyria-realtime-exp'
RATE, CH = (48000, 2)

async def _gen(key: str, prompt: str, bpm: int, seconds: float, out: Path) -> Path:
    from google import genai
    from google.genai import types
    client = genai.Client(api_key=key, http_options={'api_version': 'v1alpha'})
    need = int(seconds * RATE) * CH * 2
    pcm = bytearray()
    async with client.aio.live.music.connect(model=MODEL) as s:
        await s.set_weighted_prompts(prompts=[types.WeightedPrompt(text=prompt, weight=1.0)])
        await s.set_music_generation_config(config=types.LiveMusicGenerationConfig(bpm=bpm, temperature=1.0))
        await s.play()
        async for msg in s.receive():
            if msg.filtered_prompt:
                raise RuntimeError(f'запрос музыки отклонён: {msg.filtered_prompt}')
            sc = msg.server_content
            for chunk in sc.audio_chunks if sc and sc.audio_chunks else []:
                pcm += chunk.data
            if len(pcm) >= need:
                break
    if len(pcm) < RATE * CH * 2 * 5:
        raise RuntimeError('Lyria вернула меньше 5 секунд')
    with wave.open(str(out), 'wb') as w:
        w.setnchannels(CH)
        w.setsampwidth(2)
        w.setframerate(RATE)
        w.writeframes(bytes(pcm[:need]))
    return out

def make(prompt: str, bpm, seconds: float, out: Path):
    key = os.getenv('GEMINI_API_KEY')
    if not key:
        return None
    prompt = (prompt or 'light modern electronic, curious mood').strip()[:200] + ', instrumental, no vocals'
    try:
        bpm = min(160, max(60, int(bpm or 100)))
    except (TypeError, ValueError):
        bpm = 100
    try:
        res = asyncio.run(asyncio.wait_for(_gen(key, prompt, bpm, seconds + 1, Path(out)), timeout=seconds * 3 + 90))
        log(f'музыка: {prompt}, {bpm} bpm')
        return res
    except Exception as e:
        log(f'музыка не получилась, ролик без неё: {str(e)[:200]}')
        return None
