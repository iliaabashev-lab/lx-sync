import re
from pathlib import Path
from PIL import Image, ImageDraw, ImageFilter, ImageFont, ImageOps
from .ff import ACCENT, BG, INK, MUTED, font
CW, CH = (1080, 1350)
PAD = 84

def load_photo(path) -> Image.Image | None:
    try:
        im = Image.open(path)
        im = ImageOps.exif_transpose(im).convert('RGB')
        return im if min(im.size) >= 400 else None
    except Exception:
        return None

def cover_crop(im: Image.Image, w: int, h: int) -> Image.Image:
    return ImageOps.fit(im, (w, h), Image.LANCZOS, centering=(0.5, 0.42))

def _f(kind, size):
    return ImageFont.truetype(str(font(kind)), size)

def wrap(draw, text, fnt, width) -> list:
    text = re.sub('(?<![\\w-])([А-Яа-яЁёA-Za-z]{1,2}) ', lambda m: m.group(1) + '\xa0', ' '.join(text.split()))
    lines, cur = ([], '')
    for word in text.split(' '):
        trial = f'{cur} {word}'.strip()
        if cur and draw.textlength(trial, font=fnt) > width:
            lines.append(cur)
            cur = word
        else:
            cur = trial
    if cur:
        lines.append(cur)
    return lines

def fit_text(draw, text, kind, width, max_lines, start, minimum):
    size = start
    while size >= minimum:
        fnt = _f(kind, size)
        lines = wrap(draw, text, fnt, width)
        if len(lines) <= max_lines:
            return (fnt, lines)
        size -= 4
    fnt = _f(kind, minimum)
    return (fnt, wrap(draw, text, fnt, width)[:max_lines])

def _gradient(w, h, start_frac, alpha_max=235):
    g = Image.new('L', (1, h), 0)
    y0 = int(h * start_frac)
    for y in range(h):
        t = 0 if y < y0 else (y - y0) / max(1, h - y0)
        g.putpixel((0, y), int(alpha_max * min(1.0, t * 1.25)))
    return g.resize((w, h))

def _hairline(draw, y, x0=PAD, x1=CW - PAD):
    draw.line([(x0, y), (x1, y)], fill=(*INK, 26), width=1)

def cover_slide(photo, title, kicker, credit, counter, out: Path):
    canvas = Image.new('RGB', (CW, CH), BG)
    if photo is not None:
        canvas.paste(cover_crop(photo, CW, CH))
        shade = Image.new('RGB', (CW, CH), BG)
        canvas = Image.composite(shade, canvas, _gradient(CW, CH, 0.3))
    else:
        d0 = ImageDraw.Draw(canvas, 'RGBA')
        for x in range(0, CW, 90):
            d0.line([(x, 0), (x, CH)], fill=(*INK, 18))
        for y in range(0, CH, 90):
            d0.line([(0, y), (CW, y)], fill=(*INK, 18))
    d = ImageDraw.Draw(canvas, 'RGBA')
    fnt, lines = fit_text(d, title.upper(), 'display', CW - 2 * PAD, 4, 104, 64)
    lh = int(fnt.size * 0.98)
    y = CH - PAD - 70 - lh * len(lines)
    kf = _f('mono', 30)
    d.rectangle([PAD, y - 74, PAD + d.textlength(kicker.upper(), font=kf) + 28, y - 26], fill=ACCENT)
    d.text((PAD + 14, y - 70), kicker.upper(), font=kf, fill=BG)
    for ln in lines:
        d.text((PAD, y), ln, font=fnt, fill=INK)
        y += lh
    _hairline(d, CH - PAD - 40)
    small = _f('mono', 26)
    d.text((PAD, CH - PAD - 24), credit, font=small, fill=MUTED)
    if counter:
        d.text((CW - PAD - d.textlength(counter, font=small), CH - PAD - 24), counter, font=small, fill=MUTED)
    canvas.save(out, 'JPEG', quality=92, optimize=True)

def detail_crop(photo, w, h, zoom=1.6, cx=0.62, cy=0.55):
    W, H = photo.size
    cw, ch = (W / zoom, H / zoom)
    left = min(max(0, W * cx - cw / 2), W - cw)
    top = min(max(0, H * cy - ch / 2), H - ch)
    return cover_crop(photo.crop((int(left), int(top), int(left + cw), int(top + ch))), w, h)

def fact_slide(photo, title, text, figure, counter, credit, out: Path, detail=False):
    canvas = Image.new('RGB', (CW, CH), BG)
    d = ImageDraw.Draw(canvas, 'RGBA')
    tf, tl = fit_text(d, title.upper(), 'display', CW - 2 * PAD, 2, 64, 44)
    bf = _f('regular', 44)
    body = wrap(d, text, bf, CW - 2 * PAD)[:5]
    ff_ = fl = None
    if figure:
        ff_, fl = fit_text(d, figure.upper(), 'display', CW - 2 * PAD, 1, 150, 80)
    block = (int(ff_.size * 1.08) if fl else 0) + int(tf.size * 1.0) * len(tl) + 26 + int(bf.size * 1.45) * len(body)
    bottom_limit = CH - PAD - 70
    if photo is not None:
        top_h = max(420, bottom_limit - block - 70)
        img = detail_crop(photo, CW, top_h) if detail else cover_crop(photo, CW, top_h)
        canvas.paste(img, (0, 0))
        canvas.paste(Image.new('RGB', (CW, 6), ACCENT), (0, top_h))
        y = top_h + 56
    else:
        for x in range(0, CW, 90):
            d.line([(x, 0), (x, CH)], fill=(*INK, 14))
        y = max(PAD + 40, (bottom_limit - block) // 2)
    if fl:
        d.text((PAD, y), fl[0], font=ff_, fill=ACCENT)
        y += int(ff_.size * 1.08)
    for ln in tl:
        d.text((PAD, y), ln, font=tf, fill=INK)
        y += int(tf.size * 1.0)
    y += 26
    for ln in body:
        d.text((PAD, y), ln, font=bf, fill=INK)
        y += int(bf.size * 1.45)
    _hairline(d, CH - PAD - 40)
    small = _f('mono', 26)
    d.text((PAD, CH - PAD - 24), credit, font=small, fill=MUTED)
    d.text((CW - PAD - d.textlength(counter, font=small), CH - PAD - 24), counter, font=small, fill=MUTED)
    canvas.save(out, 'JPEG', quality=92, optimize=True)

def vertical_still(photo, out: Path, w=1188, h=2112):
    bg = cover_crop(photo, w, h).filter(ImageFilter.GaussianBlur(40))
    bg = Image.blend(bg, Image.new('RGB', (w, h), BG), 0.35)
    fg = photo.copy()
    fg.thumbnail((w, int(h * 0.62)), Image.LANCZOS)
    if fg.width < w:
        fg = fg.resize((w, int(fg.height * w / fg.width)), Image.LANCZOS)
    bg.paste(fg, (0, (h - fg.height) // 2))
    bg.save(out, 'JPEG', quality=92)

def blank_still(out: Path, w=1188, h=2112):
    im = Image.new('RGB', (w, h), BG)
    d = ImageDraw.Draw(im, 'RGBA')
    for x in range(0, w, 99):
        d.line([(x, 0), (x, h)], fill=(*INK, 16))
    im.save(out, 'JPEG', quality=90)
