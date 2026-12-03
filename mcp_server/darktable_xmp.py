"""Generate darktable (5.6) XMP sidecars from human-readable settings.

Principle: ask darktable-cli for the default history of a photo (scene-referred pipeline:
exposure + sigmoid + color calibration), then modify or add modules by encoding their binary
parameters ourselves. The structures below mirror src/iop/*.c in darktable 5.6.1.
"""
from __future__ import annotations

import hashlib
import html
import os
import re
import struct
import subprocess
import tempfile
import threading
from pathlib import Path

import masks

DARKTABLE_CLI = os.environ.get("DARKTABLE_CLI", "/Applications/darktable.app/Contents/MacOS/darktable-cli")
ROOT = Path(__file__).resolve().parent.parent
CACHE = ROOT / ".cache"
CONFIGDIR = CACHE / "dtconf"
LUT_DIR = ROOT / "luts"  # .cube / .png (Hald) files for the lut3d module

# "normal, 100 %" blendop without a forced colour space (the module picks its own)
DEFAULT_BLENDOP = "gz11eJxjYIAACQYYOOHEgAZY0QWAgBGLGANDgz0Ej1Q+dcF/IADRAGpyHQU="
BLENDOP_VERSION = 14

RAW_EXT = {".arw", ".cr2", ".cr3", ".nef", ".raf", ".rw2", ".dng", ".orf", ".pef", ".srw", ".3fr", ".iiq", ".nrw"}
IMG_EXT = {".jpg", ".jpeg", ".png", ".tif", ".tiff", ".webp", ".heic", ".avif"}
ALL_EXT = RAW_EXT | IMG_EXT

_cli_lock = threading.Lock()

# ---------------------------------------------------------------------------
# Parameter structures: (name, struct format, default)
# ---------------------------------------------------------------------------
F, I = "f", "i"

MODULES: dict[str, dict] = {
    "exposure": {"version": 7, "fields": [
        ("mode", I, 0), ("black", F, 0.0), ("exposure", F, 0.7),
        ("deflicker_percentile", F, 50.0), ("deflicker_target_level", F, -4.0),
        ("compensate_exposure_bias", I, 1), ("compensate_hilite_pres", I, 1)]},
    "sigmoid": {"version": 3, "fields": [
        ("middle_grey_contrast", F, 1.5), ("contrast_skewness", F, 0.0),
        ("display_white_target", F, 100.0), ("display_black_target", F, 0.0152),
        ("color_processing", I, 0), ("hue_preservation", F, 100.0),
        ("red_inset", F, 0.0), ("red_rotation", F, 0.0),
        ("green_inset", F, 0.0), ("green_rotation", F, 0.0),
        ("blue_inset", F, 0.0), ("blue_rotation", F, 0.0),
        ("purity", F, 0.0), ("base_primaries", I, 0)]},
    "temperature": {"version": 4, "fields": [
        ("red", F, 1.0), ("green", F, 1.0), ("blue", F, 1.0), ("various", F, 0.0), ("preset", I, 0)]},
    "colorbalancergb": {"version": 5, "fields": [
        ("shadows_Y", F, 0.0), ("shadows_C", F, 0.0), ("shadows_H", F, 0.0),
        ("midtones_Y", F, 0.0), ("midtones_C", F, 0.0), ("midtones_H", F, 0.0),
        ("highlights_Y", F, 0.0), ("highlights_C", F, 0.0), ("highlights_H", F, 0.0),
        ("global_Y", F, 0.0), ("global_C", F, 0.0), ("global_H", F, 0.0),
        ("shadows_weight", F, 1.0), ("white_fulcrum", F, 0.0), ("highlights_weight", F, 1.0),
        ("chroma_shadows", F, 0.0), ("chroma_highlights", F, 0.0),
        ("chroma_global", F, 0.0), ("chroma_midtones", F, 0.0),
        ("saturation_global", F, 0.0), ("saturation_highlights", F, 0.0),
        ("saturation_midtones", F, 0.0), ("saturation_shadows", F, 0.0),
        ("hue_angle", F, 0.0),
        ("brilliance_global", F, 0.0), ("brilliance_highlights", F, 0.0),
        ("brilliance_midtones", F, 0.0), ("brilliance_shadows", F, 0.0),
        ("mask_grey_fulcrum", F, 0.1845),
        ("vibrance", F, 0.0), ("grey_fulcrum", F, 0.1845), ("contrast", F, 0.0),
        ("saturation_formula", I, 1)]},
    "colorequal": {"version": 4, "fields": [
        ("threshold", F, 0.1), ("smoothing_hue", F, 1.0), ("contrast", F, 0.0),
        ("white_level", F, 1.0), ("chroma_size", F, 1.5), ("param_size", F, 1.0),
        ("use_filter", I, 1)]
        + [(f"sat_{h}", F, 1.0) for h in ("red", "orange", "yellow", "green", "cyan", "blue", "lavender", "magenta")]
        + [(f"hue_{h}", F, 0.0) for h in ("red", "orange", "yellow", "green", "cyan", "blue", "lavender", "magenta")]
        + [(f"bright_{h}", F, 1.0) for h in ("red", "orange", "yellow", "green", "cyan", "blue", "lavender", "magenta")]
        + [("hue_shift", F, 0.0)]},
    "bilat": {"version": 3, "fields": [  # "local contrast"
        ("mode", I, 1), ("sigma_r", F, 0.5), ("sigma_s", F, 0.5), ("detail", F, 0.25), ("midtone", F, 0.5)]},
    "shadhi": {"version": 5, "fields": [  # "shadows and highlights"
        ("order", I, 0), ("radius", F, 100.0), ("shadows", F, 50.0), ("whitepoint", F, 0.0),
        ("highlights", F, -50.0), ("reserved2", F, 0.0), ("compress", F, 50.0),
        ("shadows_ccorrect", F, 100.0), ("highlights_ccorrect", F, 50.0),
        ("flags", I, 127), ("low_approximation", F, 0.000001), ("shadhi_algo", I, 1)]},
    "vignette": {"version": 4, "fields": [
        ("scale", F, 80.0), ("falloff_scale", F, 50.0), ("brightness", F, -0.5), ("saturation", F, -0.5),
        ("center_x", F, 0.0), ("center_y", F, 0.0), ("autoratio", I, 0), ("whratio", F, 1.0),
        ("shape", F, 1.0), ("dithering", I, 0), ("unbound", I, 1)]},
    "grain": {"version": 2, "fields": [
        ("channel", I, 2), ("scale", F, 1600.0 / 213.2), ("strength", F, 25.0), ("midtones_bias", F, 100.0)]},
    "crop": {"version": 3, "fields": [
        ("cx", F, 0.0), ("cy", F, 0.0), ("cw", F, 1.0), ("ch", F, 1.0), ("ratio_n", I, -1), ("ratio_d", I, -1)]},
    "hazeremoval": {"version": 3, "fields": [  # strength < 0 ADDS haze (film / mist look)
        ("strength", F, 0.2), ("distance", F, 0.2), ("compatibility_mode", I, 0), ("adaptive", I, 1)]},
    "soften": {"version": 1, "fields": [  # Orton-style glow / diffusion
        ("size", F, 50.0), ("saturation", F, 100.0), ("brightness", F, 0.33), ("amount", F, 50.0)]},
    "bloom": {"version": 1, "fields": [  # halo around highlights
        ("size", F, 20.0), ("threshold", F, 90.0), ("strength", F, 25.0)]},
    "graduatednd": {"version": 1, "fields": [  # graduated filter (ND / colour)
        ("density", F, 1.0), ("hardness", F, 0.0), ("rotation", F, 0.0), ("offset", F, 50.0),
        ("hue", F, 0.0), ("saturation", F, 0.0)]},
    "velvia": {"version": 2, "fields": [("strength", F, 25.0), ("bias", F, 1.0)]},
    "ashift": {"version": 5, "fields": [  # "rotate and perspective"
        ("rotation", F, 0.0), ("lensshift_v", F, 0.0), ("lensshift_h", F, 0.0), ("shear", F, 0.0),
        ("f_length", F, 28.0), ("crop_factor", F, 1.0), ("orthocorr", F, 100.0), ("aspect", F, 1.0),
        ("mode", I, 0), ("cropmode", I, 0), ("cl", F, 0.0), ("cr", F, 1.0), ("ct", F, 0.0), ("cb", F, 1.0)]
        + [(f"_line{i}", F, 0.0) for i in range(200)] + [("_lines_count", I, 0)]
        + [(f"_quad{i}", F, 0.0) for i in range(8)]},
    "flip": {"version": 2, "fields": [("orientation", I, 0)]},
    # rgbcurve: special encoding, see pack_rgbcurve()
    "rgbcurve": {"version": 1, "fields": []},
    # color calibration: white balance by chromatic adaptation + channel mixer
    "channelmixerrgb": {"version": 3, "fields":
        [(f"{row}{k}", F, 1.0 if (row, k) in (("red", 0), ("green", 1), ("blue", 2)) else 0.0)
         for row in ("red", "green", "blue", "saturation", "lightness", "grey") for k in range(4)]
        + [(n, I, 0) for n in ("normalize_R", "normalize_G", "normalize_B", "normalize_sat",
                               "normalize_light", "normalize_grey")]
        + [("illuminant", I, 0), ("illum_fluo", I, 2), ("illum_led", I, 4), ("adaptation", I, 1),
           ("x", F, 0.3457), ("y", F, 0.3585), ("temperature", F, 5003.0), ("gamut", F, 1.0),
           ("clip", I, 1), ("version", I, 2)]},
    "dither": {"version": 2, "fields": [
        ("dither_type", I, 5), ("palette", I, 0), ("radius", F, 0.0),
        ("range0", F, 0.0), ("range1", F, 0.0), ("range2", F, 1.0), ("range3", F, 1.0), ("damping", F, -200.0)]},
    "diffuse": {"version": 2, "fields": [
        ("iterations", I, 1), ("sharpness", F, 0.0), ("radius", I, 8), ("regularization", F, 0.0),
        ("variance_threshold", F, 0.0), ("anisotropy_first", F, 0.0), ("anisotropy_second", F, 0.0),
        ("anisotropy_third", F, 0.0), ("anisotropy_fourth", F, 0.0), ("threshold", F, 0.0),
        ("first", F, 0.0), ("second", F, 0.0), ("third", F, 0.0), ("fourth", F, 0.0), ("radius_center", I, 0)]},
    "nlmeans": {"version": 2, "fields": [  # "astrophoto denoise": non-local means denoising, works on HEIC/JPEG
        ("radius", F, 2.0), ("strength", F, 50.0), ("luma", F, 0.5), ("chroma", F, 1.0)]},
    # colorzones and lut3d: special encoding, see pack_colorzones() / pack_lut3d()
    "colorzones": {"version": 5, "fields": []},
    "lut3d": {"version": 3, "fields": []},
}

# Presets of the diffuse module (darktable 5.6.1, src/iop/diffuse.c)
DIFFUSE_PRESETS = {
    "lens deblur | soft": dict(iterations=8, radius=8, first=-0.25, second=0.125, third=-0.5, fourth=0.25, anisotropy_first=1, anisotropy_third=1, regularization=3, variance_threshold=1),
    "lens deblur | medium": dict(iterations=16, radius=10, first=-0.25, second=0.125, third=-0.5, fourth=0.25, anisotropy_first=1, anisotropy_third=1, regularization=3, variance_threshold=1),
    "dehaze | default": dict(iterations=10, radius=512, first=-0.2, second=0.1, third=-0.2, fourth=0.1, anisotropy_first=2, anisotropy_third=2, regularization=2.5, variance_threshold=0.25),
    "denoise | fine": dict(iterations=32, radius_center=2, radius=1, first=0.06, third=0.06, anisotropy_first=2, anisotropy_third=2, regularization=4, variance_threshold=-0.25),
    "denoise | medium": dict(iterations=32, radius_center=4, radius=3, first=0.05, third=0.05, anisotropy_first=2, anisotropy_third=2, regularization=4, variance_threshold=-0.25),
    "denoise | coarse": dict(iterations=32, radius_center=8, radius=6, first=0.04, third=0.04, anisotropy_first=2, anisotropy_third=2, regularization=4, variance_threshold=-0.25),
    "surface blur": dict(iterations=2, radius=32, first=1, second=1, third=1, fourth=1, anisotropy_first=4, anisotropy_second=4, anisotropy_third=4, anisotropy_fourth=4, regularization=4),
    "bloom": dict(iterations=1, radius=32, first=0.5, second=0.5, third=0.5, fourth=0.5),
    "watercolor": dict(iterations=4, radius=64, third=0.5, fourth=0.5, anisotropy_third=4, anisotropy_fourth=4, regularization=2),
    "local contrast | fine": dict(iterations=5, radius=170, first=-0.15, second=0.05, third=0.05, fourth=-0.15, anisotropy_first=10, anisotropy_fourth=10, regularization=2),
    "local contrast | normal": dict(iterations=10, radius_center=512, radius=384, first=-0.5, fourth=-0.5, anisotropy_first=-2.5, anisotropy_fourth=-2.5, regularization=1, variance_threshold=1),
    "sharpness | normal": dict(iterations=3, radius=3, first=0.0065, second=-0.25, third=-0.25, fourth=-0.2774, anisotropy_first=1, anisotropy_second=1, anisotropy_third=1, anisotropy_fourth=1, regularization=2.94),
    "inpaint highlights": dict(iterations=32, radius=4, fourth=0.5, anisotropy_fourth=2, threshold=1.41),
}

# Modules enabled by default on RAW files only: added on the fly otherwise
_NONRAW_DEFAULTS = {
    "exposure": {"exposure": 0.0, "black": 0.0, "compensate_exposure_bias": 0},
    "sigmoid": {},
    "temperature": {"red": 1.0, "green": 1.0, "blue": 1.0, "various": 0.0, "preset": 3},
}


def pack_rgbcurve(v: dict) -> str:
    """v = {"rgb": [[x,y],...], "r": [...], "g": [...], "b": [...], "preserve_colors": 1,
    "compensate_middle_grey": 1}. x=0.5 ≈ middle grey when compensate_middle_grey=1."""
    allowed = {"rgb", "r", "g", "b", "preserve_colors", "compensate_middle_grey", "curve_type"}
    unknown = set(v) - allowed
    if unknown:
        raise ValueError(f"unknown parameters for rgbcurve: {sorted(unknown)}. Valid: {sorted(allowed)}")
    ident = [[0.0, 0.0], [1.0, 1.0]]
    per_channel = any(k in v for k in ("r", "g", "b"))
    base = v.get("rgb", ident)
    curves = [v.get(c, base) for c in ("r", "g", "b")] if per_channel else [base, ident, ident]
    floats, nums = [], []
    for c in curves:
        c = sorted(([float(x), float(y)] for x, y in c), key=lambda n: n[0])
        if not 2 <= len(c) <= 20:
            raise ValueError("a curve must have between 2 and 20 points")
        nums.append(len(c))
        for i in range(20):
            floats += c[i] if i < len(c) else [0.0, 0.0]
    ctype = int(v.get("curve_type", 2))  # 2 = monotone Hermite (no overshoot)
    return struct.pack("<120f 3i 3i 3i", *floats, *nums, ctype, ctype, ctype,
                       1 if per_channel else 0, int(v.get("compensate_middle_grey", 1)),
                       0 if per_channel else int(v.get("preserve_colors", 1))).hex()

def _xy_from_cct(T: float) -> tuple[float, float]:
    """CIE 1931 black-body chromaticity (Kim et al. approximation), 1667-25000 K."""
    T = min(max(T, 1667.0), 25000.0)
    if T <= 4000:
        x = -0.2661239e9 / T**3 - 0.2343589e6 / T**2 + 0.8776956e3 / T + 0.179910
    else:
        x = -3.0258469e9 / T**3 + 2.1070379e6 / T**2 + 0.2226347e3 / T + 0.240390
    if T <= 2222:
        y = -1.1063814 * x**3 - 1.34811020 * x**2 + 2.18555832 * x - 0.20219683
    elif T <= 4000:
        y = -0.9549476 * x**3 - 1.37418593 * x**2 + 2.09137015 * x - 0.16748867
    else:
        y = 3.0817580 * x**3 - 5.87338670 * x**2 + 3.75112997 * x - 0.37001483
    return x, y


CC_KEYS = {"temperature", "tint", "red", "green", "blue", "saturation", "lightness", "grey", "gamut", "normalize"}


def pack_channelmixerrgb(v: dict, base: dict | None = None) -> str:
    """Readable color calibration interface -> darktable structure."""
    unknown = set(v) - CC_KEYS
    if unknown:
        raise ValueError(f"unknown parameters for color_calibration: {sorted(unknown)}. Valid: {sorted(CC_KEYS)}")
    vals = dict(base or defaults("channelmixerrgb"))
    if "temperature" in v or "tint" in v:
        # checked on renders (HEIC): illuminant > 5000 K = warmer image, < 5000 K = cooler;
        # raising the illuminant's y = more magenta image
        T = float(v.get("temperature", 5000.0))
        x, y = _xy_from_cct(T)
        x0, y0 = _xy_from_cct(5000.0)
        vals.update(illuminant=7, adaptation=1, x=x - x0 + 0.3457, y=y - y0 + 0.3585 + 0.02 * float(v.get("tint", 0.0)))
    else:
        vals.update(illuminant=0, adaptation=4)  # neutral: no adaptation, plain mixer
    for row in ("red", "green", "blue", "saturation", "lightness", "grey"):
        if row in v:
            r = [float(c) for c in v[row]]
            if len(r) != 3:
                raise ValueError(f"color_calibration.{row} = [R, G, B]")
            for k in range(3):
                vals[f"{row}{k}"] = r[k]
    if "gamut" in v:
        vals["gamut"] = float(v["gamut"])
    if v.get("normalize"):
        for n in ("normalize_R", "normalize_G", "normalize_B", "normalize_grey"):
            vals[n] = 1
    if "grey" in v:
        vals["normalize_grey"] = 1
    return pack("channelmixerrgb", vals)


CZ_KEYS = {"select_by", "lightness", "saturation", "hue", "mode", "strength"}
_CZ_SCALE = {"hue": 360.0, "h": 360.0, "lightness": 100.0, "l": 100.0, "chroma": 128.0 * 2 ** 0.5, "c": 128.0 * 2 ** 0.5}
_CZ_CHANNEL = {"lightness": 0, "l": 0, "chroma": 1, "c": 1, "hue": 2, "h": 2}


def pack_colorzones(v: dict) -> str:
    """color_zones: lightness / saturation / hue curves driven by a selection (h, L or C)."""
    unknown = set(v) - CZ_KEYS
    if unknown:
        raise ValueError(f"unknown parameters for color_zones: {sorted(unknown)}. Valid: {sorted(CZ_KEYS)}")
    sel = str(v.get("select_by", "hue")).lower()
    if sel not in _CZ_CHANNEL:
        raise ValueError("color_zones.select_by = hue | lightness | chroma")
    xs = _CZ_SCALE[sel]
    curves = []
    # darktable order: 0 = L (EV), 1 = C (factor), 2 = h (shift)
    for key, conv in (("lightness", lambda e: 0.5 + float(e) / 4.0),
                      ("saturation", lambda f: float(f) / 2.0),
                      ("hue", lambda d: 0.5 + float(d) / 360.0)):
        pts = v.get(key)
        if not pts:
            pts_n = [[0.0, 0.5], [1.0, 0.5]] if sel not in ("hue", "h") else [[0.25, 0.5], [0.75, 0.5]]
        else:
            pts_n = sorted(([min(max(float(x) / xs, 0.0), 1.0), min(max(conv(y), 0.0), 1.0)] for x, y in pts),
                           key=lambda n: n[0])
            if len(pts_n) < 2:
                raise ValueError(f"color_zones.{key}: at least 2 points")
        if len(pts_n) > 20:
            raise ValueError("color_zones: at most 20 points per curve")
        curves.append(pts_n)
    floats, nums = [], []
    for c in curves:
        nums.append(len(c))
        for i in range(20):
            floats += c[i] if i < len(c) else [0.0, 0.0]
    mode = 1 if str(v.get("mode", "smooth")).lower() == "strong" else 0
    return struct.pack("<i120f3i3ifii", _CZ_CHANNEL[sel], *floats, *nums, 1, 1, 1,
                       float(v.get("strength", 0.0)), mode, 1).hex()


LUT_KEYS = {"file", "colorspace", "interpolation"}
_LUT_CS = {"srgb": 0, "adobergb": 1, "rec709": 2, "linear_rec709": 3, "linear_rec2020": 4, "linear_prophoto": 5}


def pack_lut3d(v: dict) -> str:
    unknown = set(v) - LUT_KEYS
    if unknown:
        raise ValueError(f"unknown parameters for lut3d: {sorted(unknown)}. Valid: {sorted(LUT_KEYS)}")
    name = str(v.get("file", ""))
    if not name or not (LUT_DIR / name).is_file():
        available = sorted(p.name for p in LUT_DIR.glob("*") if p.suffix.lower() in (".cube", ".3dl", ".png")) if LUT_DIR.exists() else []
        raise ValueError(f"lut3d: file not found in luts/: {name!r}. Available: {available}")
    cs = _LUT_CS.get(str(v.get("colorspace", "srgb")).lower().replace(" ", "_"))
    if cs is None:
        raise ValueError(f"lut3d.colorspace ∈ {sorted(_LUT_CS)}")
    interp = {"tetrahedral": 0, "trilinear": 1, "pyramid": 2}[str(v.get("interpolation", "tetrahedral"))]
    fp = name.encode()[:511].ljust(512, b"\0")
    return (fp + struct.pack("<3i", cs, interp, 0) + b"\0" * (2048 * 6) + b"\0" * 128).hex()


def expand_halation(v: dict) -> list[dict]:
    """Film halation: highlights bleed red-orange into neighbouring areas.
    Done with a bloom blended on the red channel only (plus a little green for orange)."""
    allowed = {"strength", "size", "threshold", "warmth", "mask"}
    unknown = set(v) - allowed
    if unknown:
        raise ValueError(f"unknown parameters for halation: {sorted(unknown)}. Valid: {sorted(allowed)}")
    base = {"size": float(v.get("size", 30.0)), "threshold": float(v.get("threshold", 85.0)),
            "strength": float(v.get("strength", 40.0))}
    out = [dict(base, blend={"mode": "rgb_red", "opacity": 100.0})]
    warmth = float(v.get("warmth", 0.35))  # 0 = pure red, 1 = orange
    if warmth > 0:
        out.append(dict(base, blend={"mode": "rgb_green", "opacity": min(max(warmth, 0.0), 1.0) * 60.0}))
    if v.get("mask"):
        for o in out:
            o["mask"] = v["mask"]
    return out


# Readable aliases -> darktable module name
ALIASES = {
    "local_contrast": "bilat",
    "shadows_highlights": "shadhi",
    "color_balance": "colorbalancergb",
    "color_equalizer": "colorequal",
    "filmic": "sigmoid",
    "tone_mapper": "sigmoid",
    "tone_curve": "rgbcurve",
    "curve": "rgbcurve",
    "haze": "hazeremoval",
    "glow": "soften",
    "orton": "soften",
    "graduated_filter": "graduatednd",
    "gradient_filter": "graduatednd",
    "color_calibration": "channelmixerrgb",
    "channel_mixer": "channelmixerrgb",
    "denoise": "nlmeans",
    "color_zones": "colorzones",
    "lut": "lut3d",
}
SPECIAL_PACK = {"rgbcurve": pack_rgbcurve, "channelmixerrgb": pack_channelmixerrgb,
                "colorzones": pack_colorzones, "lut3d": pack_lut3d}


def _fmt(mod: str) -> str:
    return "<" + "".join(f[1] for f in MODULES[mod]["fields"])


def unpack(mod: str, hexstr: str) -> dict:
    vals = struct.unpack(_fmt(mod), bytes.fromhex(hexstr))
    return {f[0]: v for f, v in zip(MODULES[mod]["fields"], vals)}


def pack(mod: str, values: dict) -> str:
    fields = MODULES[mod]["fields"]
    unknown = set(values) - {f[0] for f in fields}
    if unknown:
        raise ValueError(f"unknown parameters for {mod}: {sorted(unknown)}. "
                         f"Valid: {[f[0] for f in fields]}")
    out = []
    for name, t, default in fields:
        v = values.get(name, default)
        out.append(int(round(v)) if t == I else float(v))
    return struct.pack(_fmt(mod), *out).hex()


def defaults(mod: str) -> dict:
    return {f[0]: f[2] for f in MODULES[mod]["fields"]}


# ---------------------------------------------------------------------------
# darktable-cli
# ---------------------------------------------------------------------------

def run_cli(src: Path, out: Path, xmp: Path | None = None, size: int | None = None,
            quality: int = 92, embed_history: bool = False, hq: bool = True) -> None:
    CONFIGDIR.mkdir(parents=True, exist_ok=True)
    cmd = [DARKTABLE_CLI, str(src)]
    if xmp:
        cmd.append(str(xmp))
    cmd.append(str(out))
    if size:
        cmd += ["--width", str(size), "--height", str(size)]
    cmd += ["--hq", "true" if hq else "false", "--apply-custom-presets", "false",
            "--core", "--configdir", str(CONFIGDIR), "--library", ":memory:",
            "--conf", f"plugins/imageio/format/jpeg/quality={quality}",
            "--conf", f"plugins/lighttable/export/metadata_flags={'21' if embed_history else '1'}",
            "--conf", "write_sidecar_files=never",
            "--conf", f"plugins/darkroom/lut3d/def_path={LUT_DIR}"]
    with _cli_lock:
        r = subprocess.run(cmd, capture_output=True, text=True, timeout=600)
    if not out.exists():
        raise RuntimeError(f"darktable-cli failed ({r.returncode}):\n{r.stdout[-1500:]}\n{r.stderr[-1500:]}")


def default_history_xmp(src: Path) -> str:
    """Default history darktable applies to this photo (cached)."""
    st = src.stat()
    key = hashlib.sha1(f"{src.resolve()}|{st.st_size}|{st.st_mtime}".encode()).hexdigest()[:16]
    cached = CACHE / "templates" / f"{key}.xmp"
    if cached.exists():
        return cached.read_text()
    cached.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory() as td:
        # isolated link: darktable-cli must not pick up the edited <photo>.xmp next to the original
        link = Path(td) / src.name
        link.symlink_to(src.resolve())
        out = Path(td) / "t.jpg"
        run_cli(link, out, size=64, embed_history=True, hq=False)
        data = out.read_bytes()
    i, j = data.find(b"<x:xmpmeta"), data.find(b"</x:xmpmeta>")
    if i < 0:
        raise RuntimeError("could not extract the default history")
    xmp = data[i:j + 12].decode()
    cached.write_text(xmp)
    return xmp


_LI = re.compile(r"<rdf:li darktable:num=.*?/>", re.S)
_ATTR = re.compile(r'darktable:(\w+)="(.*?)"', re.S)


def parse_history(xmp: str) -> tuple[list[dict], dict]:
    hist = re.search(r"<darktable:history>(.*?)</darktable:history>", xmp, re.S)
    entries = [dict(_ATTR.findall(li)) for li in _LI.findall(hist.group(1))] if hist else []
    desc = re.search(r"<rdf:Description (.*?)>", xmp, re.S).group(1)
    header = dict(_ATTR.findall(desc))
    return entries, header


# ---------------------------------------------------------------------------
# Building the final XMP
# ---------------------------------------------------------------------------

SINGLE = {"white_balance", "geometry"}


def normalize_edits(edits: dict) -> dict:
    """-> {module: None | [instance, ...]}; white_balance / geometry stay dicts."""
    out: dict = {}
    edits = dict(edits or {})
    if edits.get("halation"):
        h = edits.pop("halation")
        extra = [i for hv in (h if isinstance(h, list) else [h]) for i in expand_halation(hv)]
        cur = edits.get("bloom")
        edits["bloom"] = (cur if isinstance(cur, list) else [cur] if cur else []) + extra
    else:
        edits.pop("halation", None)
    for k, v in edits.items():
        mod = ALIASES.get(k, k)
        if mod not in MODULES and mod not in SINGLE:
            raise ValueError(f"unknown module: {k}. Modules: {sorted(set(MODULES) | set(ALIASES) | SINGLE)}")
        if v is None or v is False:
            out[mod] = None  # disable
        elif mod in SINGLE:
            out[mod] = dict(v)
        elif isinstance(v, list):
            out[mod] = [dict(i) for i in v]
        else:
            out[mod] = [dict(v)]
    return out


def _new_entry(mod: str, params: str, name: str = "") -> dict:
    return {"operation": mod, "enabled": "1", "modversion": str(MODULES[mod]["version"]),
            "params": params, "multi_name": name, "multi_name_hand_edited": "1" if name else "0",
            "multi_priority": "0", "blendop_version": str(BLENDOP_VERSION), "blendop_params": DEFAULT_BLENDOP}


# ---------------------------------------------------------------------------
# Geometry: rotation, perspective, crop forced to 3:2 (4x6 print)
# ---------------------------------------------------------------------------
GEOMETRY_KEYS = {"rotate", "quarter_turns", "keystone_v", "keystone_h", "format",
                 "center_x", "center_y", "size"}


def geometry_to_ashift(geom: dict) -> dict | None:
    unknown = set(geom) - GEOMETRY_KEYS
    if unknown:
        raise ValueError(f"unknown geometry parameters: {sorted(unknown)}. Valid: {sorted(GEOMETRY_KEYS)}")
    rot = float(geom.get("rotate", 0.0)) - 90.0 * (int(geom.get("quarter_turns", 0)) % 4)
    if rot < -180:
        rot += 360
    kv, kh = float(geom.get("keystone_v", 0.0)), float(geom.get("keystone_h", 0.0))
    if abs(rot) < 1e-3 and abs(kv) < 1e-4 and abs(kh) < 1e-4:
        return None
    return {"rotation": rot, "lensshift_v": kv, "lensshift_h": kh}


def valid_mask(src: Path, ashift: dict | None):
    """Image area actually covered by pixels (False = empty corners after rotation)."""
    import json as _json
    import numpy as np
    from PIL import Image as _Image, ImageDraw as _Draw
    st = src.stat()
    key = hashlib.sha1(f"{src.resolve()}|{st.st_size}|{st.st_mtime}|{_json.dumps(ashift, sort_keys=True)}".encode()).hexdigest()[:16]
    png = CACHE / "masks" / f"{key}.png"
    if not png.exists():
        png.parent.mkdir(parents=True, exist_ok=True)
        edits = {"exposure": {"exposure": 14.0, "black": 0.0}}
        if ashift:
            edits["ashift"] = ashift
        with tempfile.TemporaryDirectory() as td:
            xmp, out = Path(td) / "m.xmp", Path(td) / "m.jpg"
            xmp.write_text(build_xmp(src, edits, frame=False))
            run_cli(src, out, xmp=xmp, size=600, hq=False)
            im = _Image.open(out).convert("L").point(lambda v: 255 if v > 60 else 0)
        # empty areas touch the borders: flood-fill from the borders (inner blacks stay valid)
        w, h = im.size
        for x, y in [(x, 0) for x in range(0, w, 4)] + [(x, h - 1) for x in range(0, w, 4)] + \
                    [(0, y) for y in range(0, h, 4)] + [(w - 1, y) for y in range(0, h, 4)]:
            if im.getpixel((x, y)) == 0:
                _Draw.floodfill(im, (x, y), 128)
        im.point(lambda v: 0 if v == 128 else 255).save(png)
    return np.asarray(_Image.open(png)) > 0


def compute_frame(src: Path, ashift: dict | None, geom: dict) -> dict:
    """Largest 3:2 (or 2:3) frame without empty corners, closest to the requested centre, scaled by `size`."""
    import numpy as np
    valid = valid_mask(src, ashift)
    H, W = valid.shape
    fmt = str(geom.get("format", "auto")).lower()
    if fmt in ("portrait", "vertical", "10x15"):
        r = 2 / 3
    elif fmt in ("landscape", "horizontal", "15x10"):
        r = 3 / 2
    else:
        ys, xs = np.nonzero(valid)
        r = 3 / 2 if (xs.max() - xs.min()) >= (ys.max() - ys.min()) else 2 / 3
    bad = np.pad((~valid).astype(np.int32).cumsum(0).cumsum(1), ((1, 0), (1, 0)))

    def positions(rw: int):
        rh = int(round(rw / r))
        if rw < 2 or rh < 2 or rw > W or rh > H:
            return None, rh
        s = bad[rh:, rw:] - bad[:-rh, rw:] - bad[rh:, :-rw] + bad[:-rh, :-rw]
        ok = np.argwhere(s == 0)
        return (ok if len(ok) else None), rh

    lo, hi = 2, W
    while lo < hi:  # largest admissible width
        mid = (lo + hi + 1) // 2
        if positions(mid)[0] is not None:
            lo = mid
        else:
            hi = mid - 1
    size = min(max(float(geom.get("size", 1.0)), 0.2), 1.0)
    rw = max(2, int(lo * size))
    ok, rh = positions(rw)
    cx, cy = float(geom.get("center_x", 0.5)) * W, float(geom.get("center_y", 0.5)) * H
    d = (ok[:, 1] + rw / 2 - cx) ** 2 + (ok[:, 0] + rh / 2 - cy) ** 2
    y0, x0 = ok[int(np.argmin(d))]
    # one-pixel margin so an empty fringe is never caught
    return {"cx": (x0 + 1) / W, "cy": (y0 + 1) / H, "cw": (x0 + rw - 1) / W, "ch": (y0 + rh - 1) / H,
            "ratio_n": 2, "ratio_d": 3}


def probe_orientation(src: Path) -> "masks.Orientation":
    """Detect once per photo how darktable orients the drawn-mask space."""
    import json as _json
    import numpy as np
    from PIL import Image as _Image
    st = src.stat()
    key = hashlib.sha1(f"{src.resolve()}|{st.st_size}|{st.st_mtime}".encode()).hexdigest()[:16]
    cache = CACHE / "orient" / f"{key}.json"
    if cache.exists():
        return masks.Orientation(**_json.loads(cache.read_text()))
    cache.parent.mkdir(parents=True, exist_ok=True)
    probe = {"exposure": [{}, {"exposure": 4.0, "mask": {"shapes": [
        {"type": "ellipse", "center": [0.2, 0.3], "radius": [0.06, 0.06], "border": 0.0}]}}]}
    with tempfile.TemporaryDirectory() as td:
        t = Path(td)
        (t / "a.xmp").write_text(build_xmp(src, {}, frame=False))
        (t / "b.xmp").write_text(build_xmp(src, probe, frame=False, orient=masks.Orientation()))
        run_cli(src, t / "a.jpg", xmp=t / "a.xmp", size=300, hq=True)
        run_cli(src, t / "b.jpg", xmp=t / "b.xmp", size=300, hq=True)
        a = np.asarray(_Image.open(t / "a.jpg").convert("L"), dtype=np.float32)
        b = np.asarray(_Image.open(t / "b.jpg").convert("L"), dtype=np.float32)
    d = np.clip(b - a, 0, None)
    ys, xs = np.nonzero(d > d.max() * 0.5)
    u, v = xs.mean() / a.shape[1], ys.mean() / a.shape[0]
    best = min(((sw, fx, fy) for sw in (False, True) for fx in (False, True) for fy in (False, True)),
               key=lambda c: sum((p - q) ** 2 for p, q in zip(masks.Orientation(*c).to_view(0.2, 0.3), (u, v))))
    conf = {"swap": best[0], "fx": best[1], "fy": best[2], "aspect": a.shape[1] / a.shape[0]}
    cache.write_text(_json.dumps(conf))
    return masks.Orientation(**conf)


def automask_file(src: Path) -> Path:
    return src.with_name(src.name + ".masks.json")


def resolve_auto_shapes(src: Path, shapes: list[dict]) -> list[dict]:
    """Replace {"type": "auto", "name": ...} with the polygon group saved by auto_mask."""
    import json as _json
    out = []
    store = None
    for s in shapes:
        if s.get("type") != "auto":
            out.append(s)
            continue
        if store is None:
            f = automask_file(src)
            store = _json.loads(f.read_text()) if f.exists() else {}
        name = s.get("name")
        if name not in store:
            raise ValueError(f"auto mask {name!r} not found for {src.name}: create it with auto_mask "
                             f"(existing: {sorted(store)})")
        polys = store[name]["polygons"]
        sub = [{"type": "path", "points": pl["points"], "border": s.get("border", store[name].get("border", 0.004)),
                "mode": "difference" if pl.get("hole") else "union"} for pl in polys]
        # holes must come after the outer contours
        sub.sort(key=lambda q: q["mode"] == "difference")
        g = {"type": "group", "name": f"auto {name}", "shapes": sub}
        for k in ("mode", "invert", "opacity"):
            if k in s:
                g[k] = s[k]
        out.append(g)
    return out


def build_xmp(src: Path, edits: dict, frame: bool = True, orient=None) -> str:
    edits = normalize_edits(edits)
    geom = edits.pop("geometry", None) or {}
    wb = edits.pop("white_balance", None)
    legacy_crop = edits.pop("crop", None) if frame else None
    if legacy_crop and "center_x" not in geom:  # legacy settings: keep the centring intent
        c = legacy_crop[0]
        geom = dict(geom, center_x=(c.get("cx", 0) + c.get("cw", 1)) / 2,
                    center_y=(c.get("cy", 0) + c.get("ch", 1)) / 2)
    ash = geometry_to_ashift(geom)
    if ash:
        edits["ashift"] = [ash]
    if frame:
        edits["crop"] = [compute_frame(src, ash, geom)]
    entries, header = parse_history(default_history_xmp(src))
    by_op = {e["operation"]: e for e in entries}
    forms: list[dict] = []
    next_group = [1000]

    if orient is None and any(i and (i.get("mask") or {}).get("shapes")
                              for insts in edits.values() if insts for i in insts):
        orient = probe_orientation(src)

    def ensure(mod: str) -> dict:
        """History entry of the module; created if darktable does not enable it by default (JPEG/HEIC)."""
        if mod not in by_op:
            e = _new_entry(mod, pack(mod, defaults(mod) | _NONRAW_DEFAULTS.get(mod, {})))
            entries.append(e)
            by_op[mod] = e
        return by_op[mod]

    def apply_blend(e: dict, mask: dict | None, blend: dict | None):
        gid = 0
        if mask and mask.get("shapes"):
            next_group[0] += 100
            gid, fs = masks.shape_forms(resolve_auto_shapes(src, mask["shapes"]), orient, next_group[0],
                                        str(mask.get("shapes_combine", "union")).lower())
            forms.extend(fs)
        bp = masks.blend_params(mask, blend, gid)
        if bp:
            e["blendop_params"] = bp

    if wb:
        e = ensure("temperature")
        vals = unpack("temperature", e["params"])
        warmth = float(wb.get("warmth", 0.0))   # -1 (cool) .. +1 (warm)
        tint = float(wb.get("tint", 0.0))       # -1 (green) .. +1 (magenta)
        k = 2 ** (warmth * 0.5)
        vals["red"] *= k
        vals["blue"] /= k
        vals["green"] *= 2 ** (-tint * 0.25)
        vals["preset"] = 3  # "user modified"
        e["params"] = pack("temperature", vals)

    for mod, insts in edits.items():
        if insts is None:
            if mod in by_op:
                by_op[mod]["enabled"] = "0"
            continue
        prio = 1 if mod in by_op else 0
        for i, inst in enumerate(insts):
            inst = dict(inst)
            mask, blend = inst.pop("mask", None), inst.pop("blend", None)
            if i == 0 and mod in ("exposure", "sigmoid"):
                e = ensure(mod)
                e["params"] = pack(mod, unpack(mod, e["params"]) | inst)
            else:
                base = defaults(mod) | (_NONRAW_DEFAULTS.get(mod, {}) if mod == "exposure" else {})
                if mod == "diffuse" and "preset" in inst:
                    pname = inst.pop("preset")
                    if pname not in DIFFUSE_PRESETS:
                        raise ValueError(f"unknown diffuse.preset. Valid: {sorted(DIFFUSE_PRESETS)}")
                    base = base | DIFFUSE_PRESETS[pname]
                if mod == "dither":
                    meth = inst.pop("method", "auto")
                    base = base | {"dither_type": {"auto": 5, "random": 0}[meth]}
                params = SPECIAL_PACK[mod](inst) if mod in SPECIAL_PACK else pack(mod, base | inst)
                e = _new_entry(mod, params, "edit" if prio == 0 else f"edit {prio + 1}")
                e["multi_priority"] = str(prio)
                prio += 1
                entries.append(e)
            apply_blend(e, mask, blend)

    lis = []
    for n, e in enumerate(entries):
        attrs = {"num": str(n), "operation": e["operation"], "enabled": e.get("enabled", "1"),
                 "modversion": e["modversion"], "params": e["params"],
                 "multi_name": e.get("multi_name", ""), "multi_name_hand_edited": e.get("multi_name_hand_edited", "0"),
                 "multi_priority": e.get("multi_priority", "0"),
                 "blendop_version": e.get("blendop_version", str(BLENDOP_VERSION)),
                 "blendop_params": e.get("blendop_params", DEFAULT_BLENDOP)}
        lis.append("     <rdf:li " + " ".join(f'darktable:{k}="{html.escape(v, quote=True)}"' for k, v in attrs.items()) + "/>")

    mlis = []
    # When reading, darktable inserts its default modules at the top of the history and shifts the
    # numbering without shifting masks_history: the mask state is duplicated over the range of
    # possible offsets, and darktable keeps the one of the real last entry.
    for n in (range(len(entries) - 1, len(entries) + 40) if forms else ()):
        for f in forms:
            attrs = {"mask_num": str(n), "mask_id": str(f["id"]), "mask_type": str(f["type"]),
                     "mask_name": f["name"], "mask_version": str(masks.MASKS_VERSION), "mask_points": f["points"],
                     "mask_nb": str(f["nb"]), "mask_src": struct.pack("<2f", 0.0, 0.0).hex()}
            mlis.append("     <rdf:li " + " ".join(f'darktable:{k}="{html.escape(v, quote=True)}"' for k, v in attrs.items()) + "/>")
    masks_xml = ("    <rdf:Seq>\n" + "\n".join(mlis) + "\n    </rdf:Seq>") if mlis else "    <rdf:Seq/>"

    return f"""<?xml version="1.0" encoding="UTF-8"?>
<x:xmpmeta xmlns:x="adobe:ns:meta/" x:xmptk="XMP Core 4.4.0-Exiv2">
 <rdf:RDF xmlns:rdf="http://www.w3.org/1999/02/22-rdf-syntax-ns#">
  <rdf:Description rdf:about=""
    xmlns:xmp="http://ns.adobe.com/xap/1.0/"
    xmlns:darktable="http://darktable.sf.net/"
   xmp:Rating="1"
   darktable:xmp_version="{header.get('xmp_version', '5')}"
   darktable:raw_params="0"
   darktable:auto_presets_applied="1"
   darktable:history_end="{len(entries)}"
   darktable:iop_order_version="{header.get('iop_order_version', '4')}">
   <darktable:masks_history>
{masks_xml}
   </darktable:masks_history>
   <darktable:history>
    <rdf:Seq>
{chr(10).join(lis)}
    </rdf:Seq>
   </darktable:history>
  </rdf:Description>
 </rdf:RDF>
</x:xmpmeta>
"""
