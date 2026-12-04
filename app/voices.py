import os
import subprocess
import time
from pathlib import Path
import requests
from .ghqueue import GitHub
from .tts import STYLE, gemini_synth
from .util import log
TEXT = 'Актриса в костюме захвата движения управляет сразу шестью человекоподобными роботами. Каждый робот повторяет её движения с задержкой меньше десятой доли секунды.'
STYLE = 'Прочитай ровно и спокойно, как диктор новостей: без эмоций, без пафоса, в среднем темпе.'
VOICES = ['Charon', 'Orus', 'Iapetus', 'Algenib', 'Schedar']

def main():
    key, tok, chat = (os.environ['GEMINI_API_KEY'], os.environ['TG_BOT_TOKEN'], os.environ['TG_CHAT_ID'])
    out = Path(os.getenv('RUNNER_TEMP', '.'))
    gh = GitHub(os.getenv('GITHUB_REPOSITORY'), os.getenv('GITHUB_TOKEN'))
    rel = gh.queue_release('v0')
    for i, v in enumerate(VOICES):
        if i:
            time.sleep(20)
        wav, mp3 = (out / f'{v}.wav', out / f'Google_{v}.mp3')
        try:
            gemini_synth(key, TEXT, wav, voice=v, style=STYLE)
            subprocess.run(['ffmpeg', '-y', '-i', str(wav), '-b:a', '128k', str(mp3)], check=True, capture_output=True)
            with open(mp3, 'rb') as f:
                r = requests.post(f'https://api.telegram.org/bot{tok}/sendAudio', timeout=120, data={'chat_id': chat, 'caption': f'Google: голос {v}, ровный диктор'}, files={'audio': (mp3.name, f, 'audio/mpeg')})
            log(f'образец {v}: telegram {r.status_code}')
            gh.upload_asset(rel, mp3, f'voice_{v}.mp3')
            log(f'образец {v}: в релизе v0')
        except Exception as e:
            log(f'образец {v}: {e}')
if __name__ == '__main__':
    main()
