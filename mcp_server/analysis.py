"""Measurement tools: Lab statistics, clipping, scopes, banding, gap to the references."""
from __future__ import annotations

import math

import numpy as np
from PIL import Image, ImageCms, ImageDraw, ImageOps

_SRGB = ImageCms.createProfile("sRGB")
_LAB = ImageCms.createProfile("LAB")
_TO_LAB = ImageCms.buildTransformFromOpenProfiles(_SRGB, _LAB, "RGB", "LAB")
_FROM_LAB = ImageCms.buildTransformFromOpenProfiles(_LAB, _SRGB, "LAB", "RGB")
HUES = ["red", "orange", "yellow", "green", "cyan", "blue", "violet", "magenta"]


def lab(img: Image.Image) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
    arr = np.asarray(ImageCms.applyTransform(img.convert("RGB"), _TO_LAB))
    L = arr[..., 0].astype(np.float32) * 100 / 255
    a = arr[..., 1].view(np.int8).astype(np.float32)
    b = arr[..., 2].view(np.int8).astype(np.float32)
    return L, a, b


def image_stats(img: Image.Image) -> dict:
    """Objective measurements used to compare an image with the references."""
    img = ImageOps.exif_transpose(img).convert("RGB")
    img.thumbnail((512, 512))
    L, a, b = lab(img)
    C = np.hypot(a, b)
    H = (np.degrees(np.arctan2(b, a)) + 360) % 360

    def zone(mask):
        if mask.sum() < 10:
            return None
        return {"a": round(float(a[mask].mean()), 2), "b": round(float(b[mask].mean()), 2),
                "chroma": round(float(C[mask].mean()), 2)}

    p = np.percentile(L, [1, 5, 25, 50, 75, 95, 99])
    colored = C > 8
    hue_hist = {}
    if colored.sum() > 0:
        bins = ((H[colored] + 22.5) // 45).astype(int) % 8
        counts = np.bincount(bins, minlength=8) / colored.sum()
        hue_hist = {HUES[i]: round(float(c), 3) for i, c in enumerate(counts) if c > 0.02}
    return {
        "luminance_percentiles(1,5,25,50,75,95,99)": [round(float(x), 1) for x in p],
        "mean_luminance": round(float(L.mean()), 1),
        "contrast_std_L": round(float(L.std()), 1),
        "deepest_black(L 0.5%)": round(float(np.percentile(L, 0.5)), 1),
        "highest_white(L 99.5%)": round(float(np.percentile(L, 99.5)), 1),
        "mean_chroma": round(float(C.mean()), 2),
        "shadow_cast(L<30)": zone(L < 30),
        "midtone_cast(30-70)": zone((L >= 30) & (L <= 70)),
        "highlight_cast(L>70)": zone(L > 70),
        "hue_distribution": hue_hist,
        "by_band(top/middle/bottom)": [
            {"L": round(float(L[r].mean()), 1), "a": round(float(a[r].mean()), 2), "b": round(float(b[r].mean()), 2),
             "chroma": round(float(C[r].mean()), 2)}
            for r in (slice(0, L.shape[0] // 3), slice(L.shape[0] // 3, 2 * L.shape[0] // 3), slice(2 * L.shape[0] // 3, None))],
        "_how_to_read": "a>0 = magenta/red, a<0 = green ; b>0 = yellow/warm, b<0 = blue/cool",
    }


# ---------------------------------------------------------------------------
# Clipping
# ---------------------------------------------------------------------------

def clipping(img: Image.Image) -> tuple[Image.Image, dict]:
    rgb = np.asarray(img.convert("RGB"), dtype=np.int16)
    mx, mn = rgb.max(2), rgb.min(2)
    white = mn >= 250                       # pure digital white (no texture)
    chan = (mx >= 254) & ~white             # one clipped channel: shifting hue / saturated flat area
    black = mx <= 4                         # crushed black
    L, _, _ = lab(img)
    # "dead areas": flat white/black patches larger than a few pixels (more telling than a percentage)
    over = rgb.astype(np.float32) * 0.45
    over[white] = [255, 40, 40]
    over[chan] = [255, 220, 0]
    over[black] = [40, 110, 255]
    stats = {
        "pure_whites_%": round(float(white.mean() * 100), 2),
        "clipped_channel_%": round(float(chan.mean() * 100), 2),
        "crushed_blacks_%": round(float(black.mean() * 100), 2),
        "L_99.9": round(float(np.percentile(L, 99.9)), 1),
        "L_0.1": round(float(np.percentile(L, 0.1)), 1),
        "legend": "red = pure white without texture, yellow = one clipped channel (shifting colour), blue = crushed black",
    }
    msgs = []
    if stats["pure_whites_%"] > 0.3:
        msgs.append("pure digital whites: on a film print, highlights keep some texture")
    if stats["clipped_channel_%"] > 1.0:
        msgs.append("clipped channels: saturated colours or coloured highlights turn into flat patches")
    if stats["crushed_blacks_%"] > 1.5:
        msgs.append("large crushed blacks: check that this is intended (dense documentary look) and not a defect")
    stats["alerts"] = msgs
    return Image.fromarray(over.clip(0, 255).astype(np.uint8)), stats


# ---------------------------------------------------------------------------
# Banding (posterized gradients)
# ---------------------------------------------------------------------------

def lab_float(img: Image.Image) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
    """8-bit sRGB -> floating-point Lab (D65): needed to measure steps of one or two code values."""
    c = np.asarray(img.convert("RGB"), np.float32) / 255.0
    c = np.where(c <= 0.04045, c / 12.92, ((c + 0.055) / 1.055) ** 2.4)
    X = (c @ np.array([0.4124, 0.3576, 0.1805], np.float32)) / 0.95047
    Y = c @ np.array([0.2126, 0.7152, 0.0722], np.float32)
    Z = (c @ np.array([0.0193, 0.1192, 0.9505], np.float32)) / 1.08883
    f = lambda t: np.where(t > 0.008856, np.cbrt(t), 7.787 * t + 16 / 116)
    fx, fy, fz = f(X), f(Y), f(Z)
    return 116 * fy - 16, 500 * (fx - fy), 200 * (fy - fz)


def _gauss(x: np.ndarray, s: float) -> np.ndarray:
    import cv2
    return cv2.GaussianBlur(x, (0, 0), s)


def banding(img: Image.Image, block: int = 64) -> tuple[Image.Image, dict]:
    """Find coherent steps in smooth areas (skies, walls, gradients).

    Principle: remove the grain (medium blur) and the slope (heavy blur). In a smooth area, the
    residual of real posterization stays constant along iso-luminance lines (strong correlation
    at a distance), whereas grain does not."""
    L, a, b = lab_float(img)
    H, W = L.shape
    zones = []
    heat = np.zeros((H // block, W // block), np.float32)
    # hard edges (an object against the sky...) are excluded: they are not posterization steps
    Lm = _gauss(L, 1.0)
    ey, ex = np.gradient(Lm)
    edge = np.hypot(ex, ey)
    for chan_name, X in (("luminance", L), ("colour", b * 0.6 + a * 0.4)):
        med, heavy = _gauss(X, 1.6), _gauss(X, 7.0)
        res = med - heavy
        gy, gx = np.gradient(heavy)
        my, mx = np.gradient(med)
        for by in range(H // block):
            for bx in range(W // block):
                sl = (slice(by * block, (by + 1) * block), slice(bx * block, (bx + 1) * block))
                r, h = res[sl], heavy[sl]
                span = float(h.max() - h.min())
                tex = float(np.abs(X[sl] - med[sl]).mean())
                if span < 0.3 or span > 12 or r.std() > 1.2 or tex > 2.5 or edge[sl].max() > 1.5:
                    continue  # flat, too contrasty, textured or crossed by an edge: not a smooth gradient
                ux, uy = float(gx[sl].mean()), float(gy[sl].mean())
                n = math.hypot(ux, uy)
                if n < 1e-4:
                    continue
                # shift along the iso-line (perpendicular to the gradient)
                dx, dy = int(round(-uy / n * 8)), int(round(ux / n * 8))
                r2 = np.roll(np.roll(res, dy, 0), dx, 1)[sl]
                if r.std() < 1e-3 or r2.std() < 1e-3:
                    continue
                corr = float(np.corrcoef(r.ravel(), r2.ravel())[0, 1])
                amp = float(np.percentile(r, 99.5) - np.percentile(r, 0.5)) / 0.6  # ≈ step height
                # a step concentrates the slope on a few pixels; a gradient or soft texture spreads it
                d = np.abs(mx[sl] * ux / n + my[sl] * uy / n)
                spik = float(np.percentile(d, 99) / (d.mean() + 1e-6))
                score = max(corr, 0) * amp
                if corr > 0.5 and amp > (0.8 if chan_name == "luminance" else 1.5) and spik > 4.0:
                    heat[by, bx] = max(heat[by, bx], score)
                    zones.append({"x": round((bx + 0.5) * block / W, 3), "y": round((by + 0.5) * block / H, 3),
                                  "channel": chan_name, "score": round(score, 2)})
    zones.sort(key=lambda z: -z["score"])
    base = np.asarray(img.convert("RGB"), np.float32) * 0.55
    if heat.max() > 0:
        import cv2
        hm = cv2.resize(heat / max(heat.max(), 0.6), (W, H), interpolation=cv2.INTER_NEAREST)[..., None]
        base = base * (1 - 0.6 * hm) + np.array([255, 0, 200]) * 0.6 * hm
    total = len(heat.nonzero()[0]) / max(heat.size, 1)
    worst = zones[0]["score"] if zones else 0.0
    verdict = ("clean" if not zones else "slight (watch it in print)" if worst < 1.6 and total < 0.03
               else "visible: soften the push on these areas, add dither and/or grain")
    return Image.fromarray(base.clip(0, 255).astype(np.uint8)), {
        "banding": verdict, "share_of_smooth_areas_affected_%": round(total * 100, 1),
        "worst_areas(x,y 0..1 of the rendered image)": zones[:6],
        "legend": "magenta = detected posterization steps; check them with inspect_detail at zoom 2"}


# ---------------------------------------------------------------------------
# Scopes: histogram, waveform, vectorscope
# ---------------------------------------------------------------------------

def font(size: int = 13):
    from PIL import ImageFont
    for f in ("/System/Library/Fonts/Supplemental/Arial.ttf", "/System/Library/Fonts/Helvetica.ttc",
              "/Library/Fonts/Arial.ttf", "/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf"):
        try:
            return ImageFont.truetype(f, size)
        except OSError:
            continue
    return ImageFont.load_default()


def _panel(w: int, h: int, title: str) -> tuple[Image.Image, ImageDraw.ImageDraw]:
    im = Image.new("RGB", (w, h), (18, 18, 18))
    d = ImageDraw.Draw(im)
    d.text((6, 3), title, fill=(200, 200, 200), font=font(12))
    return im, d


def histogram_panel(img: Image.Image, w: int = 300, h: int = 200) -> Image.Image:
    rgb = np.asarray(img.convert("RGB"))
    im, d = _panel(w, h, "RGB histogram")
    top, bot = 20, h - 6
    hs = [np.bincount(rgb[..., c].ravel(), minlength=256).astype(np.float32) for c in range(3)]
    m = max(float(np.percentile(np.concatenate(hs), 99.5)), 1.0)
    acc = np.zeros((h, w, 3), np.float32)
    for c, hist in enumerate(hs):
        for x in range(w):
            v = hist[int(x * 256 / w)] / m
            y0 = int(bot - min(v, 1) * (bot - top))
            acc[y0:bot, x, c] += 200
    base = np.asarray(im, np.float32)
    im = Image.fromarray(np.clip(base + acc, 0, 255).astype(np.uint8))
    return im


def waveform_panel(img: Image.Image, w: int = 300, h: int = 200) -> Image.Image:
    L, _, _ = lab(img)
    im, d = _panel(w, h, "waveform (L per column)")
    top, bot = 20, h - 6
    cols = np.clip((np.arange(L.shape[1]) * w / L.shape[1]).astype(int), 0, w - 1)
    rows = np.clip((bot - L / 100 * (bot - top)).astype(int), top, bot - 1)
    acc = np.zeros((h, w), np.float32)
    np.add.at(acc, (rows.ravel(), np.broadcast_to(cols, L.shape).ravel()), 1)
    acc = np.log1p(acc) / max(np.log1p(acc).max(), 1e-6)
    base = np.asarray(im, np.float32)
    base[..., 0] += acc * 150
    base[..., 1] += acc * 235
    base[..., 2] += acc * 160
    out = Image.fromarray(base.clip(0, 255).astype(np.uint8))
    d = ImageDraw.Draw(out)
    for v in (0, 50, 100):
        y = int(bot - v / 100 * (bot - top))
        d.line([(0, y), (w, y)], fill=(70, 70, 70))
    return out


def vectorscope_panel(img: Image.Image, s: int = 200, rng: float = 70.0) -> Image.Image:
    """Lab a/b plane: the angle is the hue, the distance to the centre the saturation."""
    small = img.convert("RGB").copy()
    small.thumbnail((500, 500))
    _, a, b = lab(small)
    im, d = _panel(s, s + 20, "a/b vectorscope")
    c0 = s // 2
    x = np.clip((c0 + a / rng * c0).astype(int), 0, s - 1)
    y = np.clip((c0 - b / rng * c0).astype(int), 0, s - 1)
    acc = np.zeros((s, s), np.float32)
    np.add.at(acc, (y.ravel(), x.ravel()), 1)
    acc = np.log1p(acc) / max(np.log1p(acc).max(), 1e-6)
    # each cell is drawn with its own hue at L 65
    gy, gx = np.mgrid[0:s, 0:s]
    grid = np.stack([np.full((s, s), 65 * 255 / 100), (gx - c0) / c0 * rng, (c0 - gy) / c0 * rng], -1)
    labimg = np.zeros((s, s, 3), np.uint8)
    labimg[..., 0] = grid[..., 0].astype(np.uint8)
    labimg[..., 1] = np.clip(grid[..., 1], -127, 127).astype(np.int8).view(np.uint8)
    labimg[..., 2] = np.clip(grid[..., 2], -127, 127).astype(np.int8).view(np.uint8)
    col = np.asarray(ImageCms.applyTransform(Image.fromarray(labimg, "LAB"), _FROM_LAB), np.float32)
    scope = 18 + col * np.clip(acc * 1.6, 0, 1)[..., None]
    scope_im = Image.fromarray(scope.clip(0, 255).astype(np.uint8))
    dd = ImageDraw.Draw(scope_im)
    for r in (20, 40, 60):
        rr = r / rng * c0
        dd.ellipse([c0 - rr, c0 - rr, c0 + rr, c0 + rr], outline=(60, 60, 60))
    for ang, name in ((40, "R"), (90, "Y"), (160, "G"), (230, "C"), (290, "B"), (340, "M")):
        t = math.radians(ang)
        dd.text((c0 + math.cos(t) * c0 * 0.88 - 3, c0 - math.sin(t) * c0 * 0.88 - 5), name, fill=(150, 150, 150), font=font(11))
    t = math.radians(55)  # skin-tone line
    dd.line([(c0, c0), (c0 + math.cos(t) * c0, c0 - math.sin(t) * c0)], fill=(110, 90, 70))
    im.paste(scope_im, (0, 20))
    return im


def scopes_row(img: Image.Image, label: str) -> Image.Image:
    thumb = img.convert("RGB").copy()
    thumb.thumbnail((300, 220))
    parts = [thumb, histogram_panel(img, 300, 220), waveform_panel(img, 300, 220), vectorscope_panel(img, 200)]
    W = sum(p.width for p in parts) + 10 * (len(parts) + 1)
    H = max(p.height for p in parts) + 30
    row = Image.new("RGB", (W, H), (30, 30, 30))
    d = ImageDraw.Draw(row)
    d.text((10, 5), label[:90], fill=(235, 235, 235), font=font(14))
    x = 10
    for p in parts:
        row.paste(p, (x, 24))
        x += p.width + 10
    return row


# ---------------------------------------------------------------------------
# Gap to the references, in words
# ---------------------------------------------------------------------------

def _temp_word(a: float, b: float) -> str:
    if math.hypot(a, b) < 2:
        return "neutral"
    h = (math.degrees(math.atan2(b, a)) + 360) % 360
    for lim, w in ((25, "magenta-red"), (70, "warm orange"), (110, "warm yellow"), (170, "green"),
                   (215, "cyan / teal"), (285, "cool blue"), (330, "violet"), (361, "magenta")):
        if h < lim:
            return w
    return "neutral"


def reference_gap(img: Image.Image, refs: list[tuple[str, Image.Image]]) -> dict:
    """Compare an edit with a few references and describe the gaps in words (a guardrail, not a target)."""
    s = image_stats(img)
    rs = [image_stats(r) for _, r in refs]

    def med(f):
        vals = [f(x) for x in rs if f(x) is not None]
        return float(np.median(vals)) if vals else None

    def zab(st, key):
        z = st[key]
        return (z["a"], z["b"], z["chroma"]) if z else None

    out, table = [], {}

    def cmp(name, f, tol, more, less):
        v, r = f(s), med(f)
        if v is None or r is None:
            return
        table[name] = {"edit": round(v, 1), "references": round(r, 1)}
        if v - r > tol:
            out.append(f"{more} ({v:.1f} vs {r:.1f})")
        elif r - v > tol:
            out.append(f"{less} ({v:.1f} vs {r:.1f})")

    cmp("black L0.5", lambda x: x["deepest_black(L 0.5%)"], 3, "blacks more lifted / matte than the references",
        "blacks denser than the references")
    cmp("white L99.5", lambda x: x["highest_white(L 99.5%)"], 3, "highlights higher than the references",
        "highlights more restrained than the references")
    cmp("median L", lambda x: x["luminance_percentiles(1,5,25,50,75,95,99)"][3], 6, "brighter image",
        "darker image")
    cmp("contrast", lambda x: x["contrast_std_L"], 3, "more contrasty", "less contrasty")
    cmp("chroma", lambda x: x["mean_chroma"], 3, "more saturated", "less saturated")
    for key, name in (("shadow_cast(L<30)", "shadows"), ("midtone_cast(30-70)", "midtones"),
                      ("highlight_cast(L>70)", "highlights")):
        v = zab(s, key)
        rv = [zab(x, key) for x in rs if zab(x, key)]
        if not v or not rv:
            continue
        ra, rb = float(np.median([q[0] for q in rv])), float(np.median([q[1] for q in rv]))
        table[name] = {"edit": f"{_temp_word(v[0], v[1])} (a {v[0]:.1f}, b {v[1]:.1f})",
                       "references": f"{_temp_word(ra, rb)} (a {ra:.1f}, b {rb:.1f})"}
        if math.hypot(v[0] - ra, v[1] - rb) > 5:
            out.append(f"{name}: {_temp_word(v[0], v[1])} here, {_temp_word(ra, rb)} in the references")
    sep = lambda x: (x["highlight_cast(L>70)"] or {"b": 0})["b"] - (x["shadow_cast(L<30)"] or {"b": 0})["b"]
    cmp("warm/cool split (highlight b - shadow b)", sep, 5,
        "stronger warm (highlights) / cool (shadows) split", "weaker warm/cool split")
    top = lambda st: sorted(st["hue_distribution"].items(), key=lambda kv: -kv[1])[:2]
    table["dominant hues"] = {"edit": top(s), "references": [top(x) for x in rs]}
    return {"gaps": out or ["no marked gap on the global measurements"], "measurements": table,
            "reminder": "a guardrail, not a target: a gap may be intended by the direction of THIS photo"}
