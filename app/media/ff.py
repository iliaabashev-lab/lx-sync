import json
import os
from pathlib import Path
from ..util import ROOT, download, log, run
FF = os.getenv('FFMPEG', 'ffmpeg')
FP = os.getenv('FFPROBE', 'ffprobe')
W, H, FPS = (1080, 1920, 30)
X264 = ['-c:v', 'libx264', '-preset', 'fast', '-crf', '19', '-maxrate', '14M', '-bufsize', '28M', '-profile:v', 'high', '-pix_fmt', 'yuv420p', '-r', str(FPS)]
AAC = ['-c:a', 'aac', '-b:a', '160k', '-ar', '48000']
FONT_DIR = Path(os.getenv('FONT_DIR', ROOT / 'assets' / 'fonts'))
FONTS = {'display': ('RussoOne-Regular.ttf', 'ofl/russoone/RussoOne-Regular.ttf', 'Russo One'), 'bold': ('PT_Sans-Web-Bold.ttf', 'ofl/ptsans/PT_Sans-Web-Bold.ttf', 'PT Sans'), 'regular': ('PT_Sans-Web-Regular.ttf', 'ofl/ptsans/PT_Sans-Web-Regular.ttf', 'PT Sans'), 'mono': ('PTM55FT.ttf', 'ofl/ptmono/PTM55FT.ttf', 'PT Mono')}
BG = (15, 18, 23)
INK = (236, 239, 243)
MUTED = (154, 163, 174)
ACCENT = (255, 106, 43)

def font(kind: str) -> Path:
    fname, path, _ = FONTS[kind]
    p = FONT_DIR / fname
    if not p.exists():
        FONT_DIR.mkdir(parents=True, exist_ok=True)
        download(f'https://github.com/google/fonts/raw/main/{path}', p, max_mb=5)
    return p

def ensure_fonts():
    for k in FONTS:
        font(k)

def probe(path) -> dict:
    out = json.loads(run([FP, '-v', 'error', '-print_format', 'json', '-show_streams', '-show_format', path]))
    v = next((s for s in out['streams'] if s['codec_type'] == 'video'), None)
    a = next((s for s in out['streams'] if s['codec_type'] == 'audio'), None)
    dur = float(out['format'].get('duration') or (v or {}).get('duration') or 0)
    w, h = (int(v['width']), int(v['height'])) if v else (0, 0)
    rot = 0
    for sd in (v or {}).get('side_data_list', []):
        rot = abs(int(sd.get('rotation', 0)))
    if rot in (90, 270):
        w, h = (h, w)
    return {'w': w, 'h': h, 'duration': dur, 'audio': a is not None}

def frame_filter(src_w, src_h, inp='0:v', out='v', fill=None) -> str:
    if fill or (fill is None and src_w and src_h and (src_w / src_h <= 0.7)):
        return f'[{inp}]scale={W}:{H}:force_original_aspect_ratio=increase:flags=lanczos,crop={W}:{H},setsar=1,fps={FPS}[{out}]'
    return f'[{inp}]split[a_{out}][b_{out}];[a_{out}]scale=270:480:force_original_aspect_ratio=increase,crop=270:480,boxblur=12:2,scale={W}:{H},eq=brightness=-0.10:saturation=0.8[bg_{out}];[b_{out}]scale=1180:-2:flags=lanczos,crop={W}:ih,unsharp=5:5:0.4[fg_{out}];[bg_{out}][fg_{out}]overlay=(W-w)/2:(H-h)/2,setsar=1,fps={FPS}[{out}]'

def ass_color(rgb, alpha=0) -> str:
    r, g, b = rgb
    return f'&H{alpha:02X}{b:02X}{g:02X}{r:02X}'

def ass_time(t: float) -> str:
    t = max(0.0, t)
    h, rem = divmod(t, 3600)
    m, s = divmod(rem, 60)
    return f'{int(h)}:{int(m):02d}:{s:05.2f}'

def ass_escape(text: str) -> str:
    return text.replace('\\', '/').replace('{', '(').replace('}', ')').replace('\n', '\\N')

def ass_doc(events: list) -> str:
    ink, bg, acc = (ass_color(INK), ass_color(BG), ass_color(ACCENT))
    disp, bold, reg = (FONTS['display'][2], FONTS['bold'][2], FONTS['regular'][2])
    styles = [f'Style: Sub,{bold},66,{ink},{ink},{bg},{ass_color(BG, 96)},1,0,0,0,100,100,0,0,1,5,0,2,90,90,560,1', f'Style: Hook,{disp},76,{ass_color(BG)},{ink},{acc},{acc},0,0,0,0,100,100,-1,0,3,18,0,8,80,80,330,1', f'Style: Big,{disp},92,{ink},{ink},{bg},{bg},0,0,0,0,100,100,-2,0,1,6,0,5,80,80,0,1', f'Style: Credit,{reg},30,{ass_color(INK, 80)},{ink},{ass_color(BG, 128)},{bg},0,0,0,0,100,100,0,0,1,2,0,7,64,64,250,1']
    head = '[Script Info]\nScriptType: v4.00+\nPlayResX: 1080\nPlayResY: 1920\nWrapStyle: 0\nScaledBorderAndShadow: yes\n\n[V4+ Styles]\nFormat: Name, Fontname, Fontsize, PrimaryColour, SecondaryColour, OutlineColour, BackColour, Bold, Italic, Underline, StrikeOut, ScaleX, ScaleY, Spacing, Angle, BorderStyle, Outline, Shadow, Alignment, MarginL, MarginR, MarginV, Encoding\n' + '\n'.join(styles) + '\n\n[Events]\nFormat: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text\n'
    lines = [f"Dialogue: {e.get('layer', 0)},{ass_time(e['start'])},{ass_time(e['end'])},{e['style']},,0,0,0,,{e.get('tags', '')}{ass_escape(e['text'])}" for e in events if e['end'] > e['start']]
    return head + '\n'.join(lines) + '\n'

def wrap_chunks(text: str, max_chars: int=44) -> list:
    words, chunks, cur = (text.split(), [], '')
    for w in words:
        if cur and len(cur) + 1 + len(w) > max_chars:
            chunks.append(cur)
            cur = w
        else:
            cur = f'{cur} {w}'.strip()
    if cur:
        chunks.append(cur)
    out = []
    for c in chunks:
        if len(c) > 24:
            ws, best = (c.split(), None)
            for i in range(1, len(ws)):
                a, b = (' '.join(ws[:i]), ' '.join(ws[i:]))
                cost = abs(len(a) - len(b))
                if best is None or cost < best[0]:
                    best = (cost, f'{a}\n{b}')
            c = best[1] if best else c
        out.append(c)
    return out

def subtitles_filter(ass_path: Path) -> str:
    p = str(ass_path).replace('\\', '/').replace(':', '\\:')
    d = str(FONT_DIR).replace('\\', '/').replace(':', '\\:')
    return f"ass='{p}':fontsdir='{d}'"

def audio_duration(path) -> float:
    return probe(path)['duration']

def ffmpeg(args, timeout=900):
    log('ffmpeg', ' '.join((str(a) for a in args[:6])), '…')
    return run([FF, '-hide_banner', '-loglevel', 'error', '-y', *args], timeout=timeout)
