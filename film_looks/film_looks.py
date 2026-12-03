#!/usr/bin/env python3
"""Apply a fixed look (film emulation) to photos, in batch.

Examples:
  python3 film_looks/film_looks.py                          # every HEIC in inbox/, slide look
  python3 film_looks/film_looks.py --look slide inbox/IMG_4339.HEIC
  python3 film_looks/film_looks.py --look all --sheet       # the three looks + comparison sheet
  python3 film_looks/film_looks.py --lut                    # write the .cube LUTs (colour part only)

Outputs: film_looks/output/<look>/<photo>.jpg (4x6, sRGB). Nothing else is touched.
"""
import argparse
import io
import sys
import zlib
from pathlib import Path

import cv2
import numpy as np
from PIL import Image, ImageCms, ImageDraw, ImageOps
from scipy.interpolate import PchipInterpolator
import pillow_heif

from looks import LOOKS

pillow_heif.register_heif_opener()

HERE = Path(__file__).resolve().parent
PROJECT = HERE.parent
OUTPUT = HERE / "output"

P3_TO_SRGB = np.array([[1.2249, -0.2247, 0.0],
                       [-0.0420, 1.0419, 0.0],
                       [-0.0197, -0.0786, 1.0979]], dtype=np.float32)
SRGB_ICC = ImageCms.ImageCmsProfile(ImageCms.createProfile("sRGB")).tobytes()


# --- colour spaces -----------------------------------------------------------------

def to_linear(v):
    return np.where(v <= 0.04045, v / 12.92, ((v + 0.055) / 1.055) ** 2.4).astype(np.float32)


def to_srgb(x):
    x = np.maximum(x, 0)
    return np.where(x <= 0.0031308, 12.92 * x, 1.055 * x ** (1 / 2.4) - 0.055).astype(np.float32)


M1 = np.array([[0.4122214708, 0.5363325363, 0.0514459929],
               [0.2119034982, 0.6806995451, 0.1073969566],
               [0.0883024619, 0.2817188376, 0.6299787005]], dtype=np.float32)
M2 = np.array([[0.2104542553, 0.7936177850, -0.0040720468],
               [1.9779984951, -2.4285922050, 0.4505937099],
               [0.0259040371, 0.7827717662, -0.8086757660]], dtype=np.float32)


def to_oklab(lin):
    return np.cbrt(lin @ M1.T) @ M2.T


def from_oklab(lab):
    return (lab @ np.linalg.inv(M2).T) ** 3 @ np.linalg.inv(M1).T


def luminance(lin):
    return lin @ np.array([0.2126, 0.7152, 0.0722], dtype=np.float32)


# --- steps -------------------------------------------------------------------------

def load(path):
    im = Image.open(path)
    icc = im.info.get("icc_profile")
    im = ImageOps.exif_transpose(im).convert("RGB")
    lin = to_linear(np.asarray(im, dtype=np.float32) / 255.0)
    if icc and "P3" in ImageCms.getProfileDescription(ImageCms.ImageCmsProfile(io.BytesIO(icc))):
        lin = lin @ P3_TO_SRGB.T
    return lin


def crop_4x6(img):
    h, w = img.shape[:2]
    if w >= h:
        cw, ch = min(w, round(h * 1.5)), min(h, round(w / 1.5))
    else:
        cw, ch = min(w, round(h / 1.5)), min(h, round(w * 1.5))
    y, x = (h - ch) // 2, (w - cw) // 2
    return img[y:y + ch, x:x + cw]


def soften(lin, look, scale):
    """Optical softness plus a little less local contrast (phones add too much)."""
    s = look["softness"] * scale
    if s > 0:
        lin = cv2.GaussianBlur(lin, (0, 0), s)
    k = look["anti_clarity"]
    if k > 0:
        lum = np.log2(luminance(lin) + 1e-4)
        local = cv2.GaussianBlur(lum, (0, 0), 40 * scale)
        lin = lin * (2 ** (k * (local - lum)))[..., None]
    return lin


def expose(lin, look):
    """Gentle automatic normalization (half-way, ±0.4 EV), then the look's exposure."""
    small = cv2.resize(luminance(lin), None, fx=0.1, fy=0.1, interpolation=cv2.INTER_AREA)
    mean = np.exp(np.mean(np.log(small + 1e-4)))
    auto = np.clip(0.5 * np.log2(0.14 / mean), -0.4, 0.4)
    h, w = lin.shape[:2]
    yy, xx = np.mgrid[-1:1:h * 1j, -1:1:w * 1j].astype(np.float32)
    vignette = -look["vignette"] * np.clip((xx ** 2 + yy ** 2) / 2, 0, 1) ** 1.5
    return lin * (2 ** (auto + look["exposure"] + vignette))[..., None], auto


def halation(lin, look, scale):
    a = look["halation"]
    if a <= 0:
        return lin
    threshold = look.get("halation_threshold", 0.8)
    bright = np.clip((lin.max(axis=2) - threshold) / 0.4, 0, 1) ** 2
    halo = cv2.GaussianBlur(bright, (0, 0), look.get("halation_radius", 14) * scale)
    return lin + a * halo[..., None] * np.array([1.0, 0.32, 0.10], dtype=np.float32)


def diffusion(lin, look, scale):
    """Light spreading around bright areas (Pro-Mist-like filter, vintage optics)."""
    d = look.get("diffusion", 0)
    if d <= 0:
        return lin
    glow = cv2.GaussianBlur(np.maximum(lin - 0.35, 0), (0, 0), 30 * scale)
    return lin * (1 - 0.5 * d) + d * (0.5 * cv2.GaussianBlur(lin, (0, 0), 6 * scale) + glow)


def curve(look):
    xs, ys = zip(*look["curve"])
    return PchipInterpolator(xs, ys)


def print_color(lin, look):
    """Per-channel print curve (with its drift), then hue work in Oklab."""
    base = curve(look)
    v = np.clip(to_srgb(lin), 0, 1.3)
    out = np.empty_like(v)
    for i, c in enumerate("rgb"):
        y = base(v[..., i]).astype(np.float32)
        blacks, whites = look["drift"][c]
        out[..., i] = y + blacks * (1 - y) ** 2 + whites * y ** 2
    lab = to_oklab(to_linear(np.clip(out, 0, 1)))
    L, a, b = lab[..., 0], lab[..., 1], lab[..., 2]
    C = np.hypot(a, b)
    h = np.degrees(np.arctan2(b, a))
    sat = np.full_like(C, look["saturation"])
    dh = np.zeros_like(C)
    dL = np.zeros_like(C)
    for centre, width, s, shift, l in look["hues"]:
        d = (h - centre + 180) % 360 - 180
        weight = np.exp(-0.5 * (d / width) ** 2) * np.clip(C / 0.04, 0, 1)
        sat += weight * (s - 1)
        dh += weight * shift
        dL += weight * l
    C = C * sat
    cmax = look["chroma_max"]
    C = cmax * np.tanh(C / cmax)
    h = np.radians(h + dh)
    # subtractive density: like film dyes, a saturated colour gets darker
    L = L + dL - look.get("density", 0) * C
    # highlights lose their colour as they roll off towards white
    C = C * (1 - look.get("highlight_desat", 0) * np.clip((L - 0.78) / 0.22, 0, 1) ** 2)
    t_shadows, t_highlights = look["toning"]["shadows"], look["toning"]["highlights"]
    w_s = np.clip(1 - L / 0.55, 0, 1) ** 2
    w_h = np.clip((L - 0.55) / 0.45, 0, 1) ** 2
    a = C * np.cos(h) + t_shadows[0] * w_s + t_highlights[0] * w_h
    b = C * np.sin(h) + t_shadows[1] * w_s + t_highlights[1] * w_h
    lin = from_oklab(np.stack([L, a, b], axis=-1))
    return np.clip(to_srgb(np.clip(lin, 0, 1)), 0, 1)


def print_bw(lin, look):
    mono = np.clip(lin @ np.array(look["black_and_white"], dtype=np.float32), 0, None)
    y = curve(look)(np.clip(to_srgb(mono), 0, 1.3)).astype(np.float32)
    paper = np.array(look["paper"], dtype=np.float32)
    return np.clip(y[..., None] + paper * (y ** 2)[..., None], 0, 1)


def grain(v, look, scale, seed):
    """Film grain: stronger in the midtones, slightly clumped, a little coloured."""
    rng = np.random.default_rng(seed)
    h, w = v.shape[:2]
    amp = look["grain"] * (0.35 + 2.6 * v.mean(axis=2) * (1 - v.mean(axis=2)))
    size = look.get("grain_size", 1.0)

    def noise(n):
        b = rng.standard_normal((h, w, n), dtype=np.float32)
        b = cv2.GaussianBlur(b, (0, 0), 0.65 * scale * size)
        if b.ndim == 2:
            b = b[..., None]
        if size > 1:  # larger grain clumps, as on a fast emulsion
            coarse = cv2.GaussianBlur(rng.standard_normal((h, w, n), dtype=np.float32), (0, 0), 1.8 * scale * size)
            b = b / b.std() + 0.6 * (coarse if coarse.ndim == 3 else coarse[..., None]) / coarse.std()
        return b / b.std()
    g = noise(1)
    if look["grain_color"] > 0:
        g = g + look["grain_color"] * noise(3)
    return np.clip(v + amp[..., None] * g, 0, 1)


def develop(path, look_name):
    look = LOOKS[look_name]
    lin = crop_4x6(load(path))
    scale = lin.shape[1] / 3024 if lin.shape[1] < lin.shape[0] else lin.shape[0] / 3024
    lin = soften(lin, look, scale)
    lin, auto = expose(lin, look)
    lin = halation(lin, look, scale)
    lin = diffusion(lin, look, scale)
    v = print_bw(lin, look) if "black_and_white" in look else print_color(lin, look)
    v = grain(v, look, scale, seed=zlib.crc32(Path(path).stem.encode()))
    return (v * 255 + 0.5).astype(np.uint8), auto


def write_lut(look_name, size=33):
    """The colour and tone part of the look as a 3D LUT (sRGB in and out), without the spatial
    steps (softness, grain, halation) or the exposure normalization."""
    look = LOOKS[look_name]
    g = np.linspace(0, 1, size, dtype=np.float32)
    b, gg, r = np.meshgrid(g, g, g, indexing="ij")
    lin = to_linear(np.stack([r, gg, b], axis=-1).reshape(-1, 1, 3)) * 2 ** look["exposure"]
    v = print_bw(lin, look) if "black_and_white" in look else print_color(lin, look)
    path = HERE / "luts" / f"{look_name}.cube"
    path.parent.mkdir(exist_ok=True)
    with open(path, "w") as f:
        f.write(f'TITLE "{look_name}"\nLUT_3D_SIZE {size}\n')
        for px in v.reshape(-1, 3):
            f.write(f"{px[0]:.6f} {px[1]:.6f} {px[2]:.6f}\n")
    return path


def contact_sheet(rows, columns, out, size=520):
    """rows: list of lists of (title, PIL image)."""
    W, H = size * columns, (size + 22) * len(rows)
    sh = Image.new("RGB", (W, H), (24, 24, 24))
    d = ImageDraw.Draw(sh)
    for i, row in enumerate(rows):
        for j, (title, im) in enumerate(row):
            im = im.copy()
            im.thumbnail((size - 8, size - 8))
            x, y = j * size + (size - im.width) // 2, i * (size + 22)
            sh.paste(im, (x, y + (size - im.height) // 2))
            d.text((j * size + 6, y + size + 4), title, fill=(220, 220, 220))
    sh.save(out, quality=90)


def main():
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("photos", nargs="*", help="default: inbox/*.HEIC")
    p.add_argument("--look", default="slide", help=f"{', '.join(LOOKS)} or all")
    p.add_argument("--sheet", action="store_true", help="contact sheet original / looks")
    p.add_argument("--lut", action="store_true", help="write the .cube LUTs and stop")
    args = p.parse_args()

    names = list(LOOKS) if args.look == "all" else args.look.split(",")
    if args.lut:
        for n in names:
            print(write_lut(n))
        return
    photos = [Path(x) for x in args.photos] or sorted((PROJECT / "inbox").glob("*.HEIC"))
    rows = []
    for path in photos:
        row = [("original", ImageOps.exif_transpose(Image.open(path)).convert("RGB"))]
        for n in names:
            px, auto = develop(path, n)
            folder = OUTPUT / n
            folder.mkdir(parents=True, exist_ok=True)
            im = Image.fromarray(px)
            im.save(folder / f"{path.stem}.jpg", quality=95, subsampling=0, icc_profile=SRGB_ICC, dpi=(300, 300))
            row.append((f"{path.stem} · {n} (auto {auto:+.2f} EV)", im))
            print(f"{path.name} -> {n}/{path.stem}.jpg  (auto exposure {auto:+.2f} EV)", flush=True)
        rows.append(row)
    if args.sheet:
        out = OUTPUT / "sheet.jpg"
        contact_sheet(rows, 1 + len(names), out)
        print(out)


if __name__ == "__main__":
    sys.exit(main())
