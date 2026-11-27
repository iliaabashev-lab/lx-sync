import os
_model = None

def _get():
    global _model
    if _model is None:
        from faster_whisper import WhisperModel
        _model = WhisperModel(os.getenv('WHISPER_MODEL', 'large-v3-turbo'), device='cpu', compute_type='int8', cpu_threads=os.cpu_count() or 2, download_root=os.getenv('WHISPER_DIR'))
    return _model

def _pcm(audio):
    import subprocess
    import numpy as np
    ff = os.getenv('FFMPEG', 'ffmpeg')
    raw = subprocess.run([ff, '-nostdin', '-v', 'error', '-i', str(audio), '-f', 'f32le', '-ac', '1', '-ar', '16000', '-'], capture_output=True, check=True).stdout
    return np.frombuffer(raw, dtype=np.float32).copy()

def transcribe(audio, words: bool=False, language: str=None) -> dict:
    segments, info = _get().transcribe(_pcm(audio), beam_size=5, vad_filter=True, word_timestamps=words, condition_on_previous_text=False, language=language)
    segs, wlist = ([], [])
    for s in segments:
        segs.append({'start': float(s.start), 'end': float(s.end), 'text': s.text.strip(), 'no_speech': float(s.no_speech_prob)})
        if words and s.words:
            wlist += [{'start': float(w.start), 'end': float(w.end), 'text': w.word.strip()} for w in s.words]
    return {'language': info.language, 'segments': segs, 'words': wlist}
