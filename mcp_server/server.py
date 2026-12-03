"""darktable-mcp MCP server: drives darktable's rendering engine.

The agent chooses settings; the server writes a darktable XMP sidecar next to the photo, renders a
preview with darktable-cli and returns it with measurements. Everything runs locally (darktable,
ONNX segmentation models): no external API is called, so any MCP client can drive it.
"""
from __future__ import annotations

import hashlib
import json
import math
import random
import sys
import time
from pathlib import Path

import numpy as np
from mcp.server.fastmcp import FastMCP, Image
from PIL import Image as PILImage, ImageDraw, ImageOps

sys.path.insert(0, str(Path(__file__).resolve().parent))
import analysis as an  # noqa: E402
import darktable_xmp as dt  # noqa: E402
import segment as sg  # noqa: E402
import workflow as wf  # noqa: E402

ROOT = dt.ROOT
STYLE_DIR = ROOT / "style"
REF_NOTES = STYLE_DIR / "references.json"
REFS = ROOT / "references"
PREVIEWS = dt.CACHE / "previews"
EXPORTS = ROOT / "exports"
INBOX = "inbox"

INSTRUCTIONS = """\
You are the art director and retoucher of a photo series. You develop photos with darktable through
this server, so that every photo ends up looking like it belongs with the reference photos in
references/. Only development settings are allowed: no generative edits, no adding or removing objects.

Read docs/WORKFLOW.md for the full method. In short:
1. Read style/STYLE_GUIDE.md and style/references.json, call reference_summary and view_references.
2. Sort inbox/ (duplicates, bursts, blurry shots go to inbox/_rejected/; never delete). For each kept
   photo choose a direction, 1-2 supporting references and describe the intended final image, then
   save the plan with plan_series. Present it to the user and wait for approval before launch_series.
3. For each photo: edit_photo in layers (geometry, global, then local with auto_mask), check with
   compare, scopes, quality_report and inspect_detail, then review_photo with verdict "continue".
   When the honest score reaches 8, a separate critic (with no knowledge of the edit) runs
   blind_test_sheet / blind_test_verdict. Only then can review_photo approve the photo.
4. Check series consistency with compare, then export_photos and report to the user.
Every edit_photo call replaces all settings: always send the complete set, with a note saying what
the version changes and why. Call edit_reference for the full list of modules and parameters.
"""

mcp = FastMCP("darktable-mcp", instructions=INSTRUCTIONS)
image_stats = an.image_stats


# ---------------------------------------------------------------------------
# Utilities
# ---------------------------------------------------------------------------

def _p(path: str) -> Path:
    p = Path(path).expanduser()
    if not p.is_absolute():
        p = ROOT / p
    if not p.exists():
        raise FileNotFoundError(p)
    return p


def _edits_file(photo: Path) -> Path:
    return photo.with_name(photo.name + ".edits.json")


def _xmp_file(photo: Path) -> Path:
    return photo.with_name(photo.name + ".xmp")  # name expected by darktable


def _rel(p: Path) -> str:
    return str(p.relative_to(ROOT)) if p.is_relative_to(ROOT) else str(p)


def _load_any(path: Path, size: int = 1024) -> PILImage.Image:
    """Open a JPEG/PNG directly, or render an ORIGINAL RAW/HEIC (unedited) through darktable."""
    if path.suffix.lower() in dt.RAW_EXT or path.suffix.lower() in {".heic", ".avif"}:
        out = PREVIEWS / f"{hashlib.sha1(str(path).encode()).hexdigest()[:12]}_orig_{size}.jpg"
        if not out.exists():
            out.parent.mkdir(parents=True, exist_ok=True)
            # explicit default XMP: otherwise darktable-cli would read the edited <photo>.xmp
            neutral = out.with_suffix(".xmp")
            neutral.write_text(dt.default_history_xmp(path))
            dt.run_cli(path, out, xmp=neutral, size=size, hq=False)
        return PILImage.open(out).convert("RGB")
    img = ImageOps.exif_transpose(PILImage.open(path)).convert("RGB")
    img.thumbnail((size, size))
    return img


def _to_mcp(img: PILImage.Image, quality: int = 85) -> Image:
    import io
    buf = io.BytesIO()
    img.convert("RGB").save(buf, "JPEG", quality=quality)
    return Image(data=buf.getvalue(), format="jpeg")


def _grid(images: list[tuple[str, PILImage.Image]], cell: int = 380, cols: int | None = None) -> PILImage.Image:
    n = len(images)
    cols = cols or min(n, 4 if n > 4 else n)
    rows = math.ceil(n / cols)
    label_h = 22
    sheet = PILImage.new("RGB", (cols * cell, rows * (cell + label_h)), (30, 30, 30))
    d = ImageDraw.Draw(sheet)
    for i, (label, im) in enumerate(images):
        im = im.copy()
        im.thumbnail((cell - 8, cell - 8))
        x, y = (i % cols) * cell, (i // cols) * (cell + label_h)
        sheet.paste(im, (x + (cell - im.width) // 2, y + label_h + (cell - im.height) // 2))
        d.text((x + 6, y + 4), label[:48], fill=(230, 230, 230), font=an.font(14))
    return sheet


def _render_to(photo: Path, edits: dict, size: int, hq: bool = True, tag: str = "") -> Path:
    """Render settings into a preview file (without touching the photo's .xmp).
    Always high quality: in fast mode, darktable-cli 5.6 interlaces drawn masks at some sizes
    (900, 1000, 1500-1700 px...), and the extra cost is negligible."""
    xmp = dt.build_xmp(photo, edits)
    h = hashlib.sha1((str(photo) + xmp + str(size) + str(hq)).encode()).hexdigest()[:12]
    out = PREVIEWS / f"{photo.stem}_{tag}{h}.jpg"
    out.parent.mkdir(parents=True, exist_ok=True)
    if not out.exists():
        tmp = out.with_suffix(".xmp")
        tmp.write_text(xmp)
        dt.run_cli(photo, out, xmp=tmp, size=size, hq=hq)
    return out


def _render(photo: Path, edits: dict, size: int) -> tuple[PILImage.Image, Path]:
    xmp = dt.build_xmp(photo, edits)  # validates the settings before writing anything
    _xmp_file(photo).write_text(xmp)
    _edits_file(photo).write_text(json.dumps(edits, indent=2, ensure_ascii=False))
    out = _render_to(photo, edits, size)
    return PILImage.open(out).convert("RGB"), out


def _current_edits(photo: Path) -> dict:
    f = _edits_file(photo)
    if not f.exists():
        raise ValueError(f"{photo.name} has not been edited yet")
    return json.loads(f.read_text())


def _current_hq(photo: Path) -> PILImage.Image:
    """2400 px high-quality render of the saved edit (framing included)."""
    xmp = _xmp_file(photo)
    if not xmp.exists():
        raise ValueError(f"{photo.name} has not been edited yet")
    out = PREVIEWS / f"detail_{photo.stem}_{hashlib.sha1(xmp.read_bytes()).hexdigest()[:12]}.jpg"
    if not out.exists():
        dt.run_cli(photo, out, xmp=xmp, size=2400, hq=True)
    return PILImage.open(out).convert("RGB")


def _resolve(spec: str, size: int = 1024) -> tuple[str, PILImage.Image, Path | None, int | None]:
    """'photo' (original), 'photo#current' (current version), 'photo#v3', or a JPEG / preview.
    -> (label, image, photo, version shown)"""
    base, _, frag = spec.partition("#")
    p = _p(base)
    if not frag:
        return p.name, _load_any(p, size), None, None
    frag = frag.lower()
    st = wf.load()
    e = st["photos"].get(wf.key(p), {})
    if frag in ("current", "edit"):
        v = e.get("version", 0)
        ap = e.get("preview")
        if ap and Path(ap).exists() and size <= 1024:
            return f"{p.name} v{v}", PILImage.open(ap).convert("RGB"), p, v
        out = _render_to(p, _current_edits(p), size)
        return f"{p.name} v{v}", PILImage.open(out).convert("RGB"), p, v
    if frag.startswith("v") and frag[1:].isdigit():
        v = int(frag[1:])
        rec = wf.version(p, v)
        ap = rec.get("preview")
        if ap and Path(ap).exists() and size <= 1024:
            return f"{p.name} v{v}", PILImage.open(ap).convert("RGB"), p, v
        out = _render_to(p, rec["edits"], size)
        return f"{p.name} v{v}", PILImage.open(out).convert("RGB"), p, v
    raise ValueError(f"unknown suffix #{frag}: use #current or #v<number>")


def _is_reference(p: Path) -> bool:
    return p.resolve().is_relative_to(REFS.resolve())


def _ref_notes() -> dict:
    return json.loads(REF_NOTES.read_text()) if REF_NOTES.exists() else {}


def _list(folder: Path) -> list[Path]:
    return sorted(p for p in folder.iterdir() if p.suffix.lower() in dt.ALL_EXT and not p.name.startswith("."))


def _plan_refs(photo: Path) -> list[Path]:
    e = wf.load()["photos"].get(wf.key(photo), {})
    out = []
    for r in e.get("references", []):
        q = REFS / Path(r).name
        if q.exists():
            out.append(q)
    return out


def _enforce_3_2(path: Path, quality: int) -> tuple[int, int]:
    """Trim the few rounding pixels to get an exact 3:2 ratio (4x6 print)."""
    im = PILImage.open(path)
    w, h = im.size
    long_, short = max(w, h), min(w, h)
    if long_ * 2 == short * 3:
        return w, h
    if long_ * 2 > short * 3:
        long_ = short * 3 // 2
    else:
        short = long_ * 2 // 3
        long_ = short * 3 // 2
    nw, nh = (long_, short) if w >= h else (short, long_)
    x0, y0 = (w - nw) // 2, (h - nh) // 2
    kw = {k: im.info[k] for k in ("icc_profile", "exif") if k in im.info}
    im.crop((x0, y0, x0 + nw, y0 + nh)).save(path, "JPEG", quality=quality, subsampling=0, dpi=(300, 300), **kw)
    return nw, nh


# ---------------------------------------------------------------------------
# Observe
# ---------------------------------------------------------------------------

@mcp.tool()
def list_photos(folder: str = INBOX) -> str:
    """List the photos of a folder, with their series status and version."""
    f = _p(folder)
    st = wf.load()
    rows = []
    for p in _list(f):
        e = st["photos"].get(wf.key(p), {})
        rows.append({"photo": _rel(p), "edited": _edits_file(p).exists(),
                     "status": e.get("status", "not in plan"), "version": e.get("version", 0)})
    return json.dumps({"folder": str(f), "count": len(rows), "photos": rows}, ensure_ascii=False, indent=1)


@mcp.tool()
def view_references(folder: str = "references", start: int = 0, count: int = 12) -> list:
    """Contact sheet of the reference photos, with their notes (style/references.json: direction, what
    matters in the image) and stats. Use start/count to page through more than 12 photos."""
    files = _list(_p(folder))[start:start + count]
    notes = _ref_notes()
    imgs, info = [], {}
    for p in files:
        im = _load_any(p, 800)
        n = notes.get(p.name, {})
        imgs.append((f"{p.name[:10]} {n.get('direction', '')}", im))
        info[p.name] = {"notes": n or None, "stats": image_stats(im)}
    return [_to_mcp(_grid(imgs)), json.dumps({"total": len(_list(_p(folder))), "references": info}, ensure_ascii=False)]


@mcp.tool()
def reference_summary(folder: str = "references") -> str:
    """Aggregated (median) statistics of all references, saved to style/reference_stats.json.
    These are landmarks of the style, not a target to hit photo by photo."""
    all_stats = [image_stats(_load_any(p, 800)) for p in _list(_p(folder))]
    if not all_stats:
        return "No reference found."

    def med(key, sub=None):
        vals = [s[key][sub] if sub else s[key] for s in all_stats if s[key] is not None and (not sub or s[key])]
        return round(float(np.median(vals)), 2) if vals else None

    pct = np.median([s["luminance_percentiles(1,5,25,50,75,95,99)"] for s in all_stats], axis=0)
    summary = {
        "reference_count": len(all_stats),
        "median_luminance_percentiles": [round(float(x), 1) for x in pct],
        "median_contrast": med("contrast_std_L"),
        "median_black": med("deepest_black(L 0.5%)"),
        "median_white": med("highest_white(L 99.5%)"),
        "median_chroma": med("mean_chroma"),
        "shadows_ab": [med("shadow_cast(L<30)", "a"), med("shadow_cast(L<30)", "b")],
        "midtones_ab": [med("midtone_cast(30-70)", "a"), med("midtone_cast(30-70)", "b")],
        "highlights_ab": [med("highlight_cast(L>70)", "a"), med("highlight_cast(L>70)", "b")],
        "_how_to_read": "a>0 magenta, a<0 green ; b>0 warm/yellow, b<0 cool/blue",
    }
    STYLE_DIR.mkdir(exist_ok=True)
    (STYLE_DIR / "reference_stats.json").write_text(json.dumps(summary, indent=2, ensure_ascii=False))
    return json.dumps(summary, indent=2, ensure_ascii=False)


@mcp.tool()
def view_photo(path: str, size: int = 1024) -> list:
    """Show a photo as is (RAW/HEIC rendered without edits, or JPEG) with stats.
    'photo#current' or 'photo#v3' show an edited version."""
    label, im, _, _ = _resolve(path, size)
    return [_to_mcp(im), json.dumps({"image": label, "stats": image_stats(im)}, ensure_ascii=False)]


@mcp.tool()
def compare(paths: list[str], size: int = 700) -> list:
    """Side-by-side sheet. Each entry: a photo (ORIGINAL), 'photo#current' (current version),
    'photo#v3' (a given version), a reference, or a .cache/previews/... preview.
    Comparing the current version with at least one reference counts as the "compare_ref" check."""
    imgs, photos_cur, has_ref = [], [], False
    for s in paths:
        label, im, photo, v = _resolve(s, max(size, 700))
        imgs.append((label, im))
        base = _p(s.partition("#")[0])
        if _is_reference(base):
            has_ref = True
        if photo is not None and v == wf.load()["photos"].get(wf.key(photo), {}).get("version"):
            photos_cur.append(photo)
        elif photo is None and ".cache/previews" in str(base):
            st = wf.load()
            for k, e in st["photos"].items():
                if e.get("preview") and Path(e["preview"]).resolve() == base.resolve():
                    photos_cur.append(ROOT / k)
    if has_ref:
        for ph in photos_cur:
            wf.mark(ph, "compare_ref")
    return [_to_mcp(_grid(imgs, cell=size, cols=min(len(imgs), 3)))]


@mcp.tool()
def sample_colors(path: str, points: list[list[float]], radius: float = 0.01) -> str:
    """Measure L (0-100), C (Lab chroma) and h (Lab hue, 0-360°) at [x, y] points (0..1) of the
    ORIGINAL photo (same coordinates as masks). Useful to tune a parametric mask or color_zones."""
    im = _load_any(_p(path), 800)
    L, a, b = an.lab(im)
    H, W = L.shape
    r = max(1, int(radius * max(W, H)))
    out = []
    for x, y in points:
        cx, cy = int(x * (W - 1)), int(y * (H - 1))
        sl = (slice(max(cy - r, 0), cy + r + 1), slice(max(cx - r, 0), cx + r + 1))
        la, aa, bb = float(L[sl].mean()), float(a[sl].mean()), float(b[sl].mean())
        out.append({"point": [x, y], "L": round(la, 1), "C": round(math.hypot(aa, bb), 1),
                    "h": round((math.degrees(math.atan2(bb, aa)) + 360) % 360, 0)})
    return json.dumps(out, ensure_ascii=False)


@mcp.tool()
def inspect_detail(path: str, center_x: float = 0.5, center_y: float = 0.5, zoom: float = 1.0) -> list:
    """High-quality zoom (banding, halos, grain, mask edges, skin, denoising). path = a photo (renders
    the current edit in high quality, framing included; counts as the "inspect" check), or a JPEG /
    preview. zoom 1 = 100 % pixels of a 2400 px render. The denoise module is only visible here."""
    base, _, frag = path.partition("#")
    p = _p(base)
    if p.suffix.lower() in dt.ALL_EXT and _xmp_file(p).exists() and p.suffix.lower() not in {".jpg", ".jpeg", ".png"} \
            and frag in ("", "current"):
        im = _current_hq(p)
        wf.mark(p, "inspect", {"area": [center_x, center_y]})
    else:
        im = _load_any(p, 2400)
    w, h = im.size
    cw, ch = int(700 / zoom), int(700 / zoom)
    x0 = int(min(max(center_x * w - cw / 2, 0), max(w - cw, 0)))
    y0 = int(min(max(center_y * h - ch / 2, 0), max(h - ch, 0)))
    crop = im.crop((x0, y0, x0 + cw, y0 + ch)).resize((700, 700), PILImage.NEAREST if zoom > 1 else PILImage.LANCZOS)
    return [_to_mcp(crop, 92)]


@mcp.tool()
def scopes(paths: list[str]) -> list:
    """RGB histogram, waveform (luminance per column) and vectorscope (a/b plane: angle = hue,
    distance = saturation, brown line = skin tones) of each image, stacked for comparison.
    Ideal: ['photo#current', 'references/xxx.jpg'] to see the warm/cool split and lead colours."""
    rows = []
    for s in paths[:5]:
        label, im, _, _ = _resolve(s, 1024)
        rows.append(an.scopes_row(im, label))
    W = max(r.width for r in rows)
    sheet = PILImage.new("RGB", (W, sum(r.height for r in rows)), (30, 30, 30))
    y = 0
    for r in rows:
        sheet.paste(r, (0, y))
        y += r.height
    return [_to_mcp(sheet, 88)]


@mcp.tool()
def clipping_map(path: str) -> list:
    """Clipping map of the current edit (or of a JPEG): red = pure white without texture,
    yellow = one clipped channel (shifting colour), blue = crushed black, with percentages."""
    p = _p(path.partition("#")[0])
    im = _current_hq(p) if _xmp_file(p).exists() and p.suffix.lower() not in {".jpg", ".jpeg", ".png"} else _load_any(p, 2400)
    over, st = an.clipping(im)
    over.thumbnail((1100, 1100))
    return [_to_mcp(over), json.dumps(st, ensure_ascii=False)]


@mcp.tool()
def detect_banding(path: str) -> list:
    """Look for posterization (steps) in the smooth gradients of the current edit, rendered in high
    quality. Returns a map (magenta = steps) and the worst areas, to check with inspect_detail."""
    p = _p(path.partition("#")[0])
    im = _current_hq(p) if _xmp_file(p).exists() and p.suffix.lower() not in {".jpg", ".jpeg", ".png"} else _load_any(p, 2400)
    over, st = an.banding(im)
    over.thumbnail((1100, 1100))
    return [_to_mcp(over), json.dumps(st, ensure_ascii=False)]


@mcp.tool()
def reference_gap(path: str, references: list[str] | None = None) -> str:
    """Gaps, in words, between an image ('photo#current' by default for an edited photo) and 1-3
    references (by default those of the series plan for this photo): blacks, whites, contrast,
    saturation, casts of shadows / midtones / highlights, warm/cool split. A guardrail, not a target."""
    spec = path if "#" in path or not _xmp_file(_p(path)).exists() else path + "#current"
    label, im, photo, _ = _resolve(spec, 1024)
    refs = [_p(r) for r in references] if references else (_plan_refs(photo) if photo else [])
    if not refs:
        refs = _list(REFS)
    gap = an.reference_gap(im, [(r.name, _load_any(r, 800)) for r in refs])
    gap["image"], gap["references"] = label, [r.name for r in refs]
    return json.dumps(gap, ensure_ascii=False, indent=1)


@mcp.tool()
def quality_report(path: str, references: list[str] | None = None) -> list:
    """Full quality check of the current version (counts as the "quality" check):
    clipping map + banding map (2400 px high-quality render) + gap to the plan's references."""
    p = _p(path.partition("#")[0])
    im = _current_hq(p)
    clip_img, clip = an.clipping(im)
    band_img, band = an.banding(im)
    refs = [_p(r) for r in references] if references else _plan_refs(p) or _list(REFS)
    small = im.copy()
    small.thumbnail((1024, 1024))
    gap = an.reference_gap(small, [(r.name, _load_any(r, 800)) for r in refs])
    wf.mark(p, "quality", {"banding": band["banding"], "pure_whites_%": clip["pure_whites_%"]})
    sheet = _grid([("clipping", clip_img), ("banding", band_img)], cell=620, cols=2)
    return [_to_mcp(sheet), json.dumps({"clipping": clip, "banding": band,
                                        "reference_gap": gap, "references": [r.name for r in refs]},
                                       ensure_ascii=False)]


# ---------------------------------------------------------------------------
# Edit
# ---------------------------------------------------------------------------

@mcp.tool()
def edit_photo(path: str, edits: dict, note: str, size: int = 1024) -> list:
    """Apply darktable settings to a photo and return the preview + stats. Creates a new version.

    The settings REPLACE the previous ones (send the full set on every iteration; use get_edits to
    start from the saved state). `note`: what this version changes and WHY (one art-direction
    sentence), logged in <photo>.log.md. Writes <photo>.xmp (opens in darktable) and
    <photo>.edits.json. The final frame is ALWAYS 3:2 (4x6 print): use "geometry". See edit_reference.
    """
    photo = _p(path)
    im, out = _render(photo, edits, size)
    v = wf.record_version(photo, edits, note, str(out))
    return [_to_mcp(im), json.dumps({"version": v, "preview": str(out), "compare_with": f"{_rel(photo)}#current",
                                     "stats": image_stats(im)}, ensure_ascii=False)]


@mcp.tool()
def get_edits(path: str) -> str:
    """Settings currently saved for a photo (current version)."""
    f = _edits_file(_p(path))
    return f.read_text() if f.exists() else "{}"


@mcp.tool()
def list_versions(path: str) -> str:
    """Version history of a photo: number, date, art-direction note. To go back: restore_version;
    to judge: compare_versions."""
    vs = wf.versions(_p(path))
    e = wf.load()["photos"].get(wf.key(_p(path)), {})
    scores = {r["version"]: r.get("score") for r in e.get("reviews", [])}
    return json.dumps([{"version": v["version"], "date": v["date"], "direction_note": v["note"],
                        "review_score": scores.get(v["version"])} for v in vs], ensure_ascii=False, indent=1)


@mcp.tool()
def restore_version(path: str, version: int, note: str = "") -> list:
    """Start again from an earlier version: its settings become a NEW current version."""
    photo = _p(path)
    rec = wf.version(photo, version)
    return edit_photo(path, rec["edits"], note or f"restored from v{version}")


@mcp.tool()
def compare_versions(path: str, versions: list[int] | None = None, references: list[str] | None = None,
                     size: int = 600) -> list:
    """A/B sheet: several versions of a photo (the last 3 by default) + 0-2 references.
    Used to judge the effect of the last change and avoid making things worse while fixing them."""
    photo = _p(path)
    allv = [v["version"] for v in wf.versions(photo)]
    if not allv:
        raise ValueError("no version yet")
    vs = versions or allv[-3:]
    specs = [f"{path}#v{v}" for v in vs] + list(references or [])
    return compare(specs, size)


@mcp.tool()
def preview_mask(path: str, mask: dict, size: int = 1024) -> list:
    """Visualize a mask BEFORE using it: the selected area shows in red on the original photo
    (without geometry), with the percentage of covered area. Rendered by darktable itself.
    Same format as the "mask" key of a module (parametric, shapes gradient/ellipse/path/brush/auto...)."""
    photo = _p(path)
    base = _load_any(photo, size).convert("RGB")
    probe = {"exposure": [{}, {"exposure": 3.0, "mask": mask}]}
    xmp = dt.build_xmp(photo, probe, frame=False)
    h = hashlib.sha1((str(photo) + xmp + str(size)).encode()).hexdigest()[:12]
    out = PREVIEWS / f"mask_{photo.stem}_{h}.jpg"
    out.parent.mkdir(parents=True, exist_ok=True)
    if not out.exists():
        tmp = out.with_suffix(".xmp")
        tmp.write_text(xmp)
        dt.run_cli(photo, out, xmp=tmp, size=size, hq=True)
    lit = PILImage.open(out).convert("RGB").resize(base.size)
    a = np.asarray(base, dtype=np.float32).mean(2)
    b = np.asarray(lit, dtype=np.float32).mean(2)
    m = np.clip((b - a) / np.maximum(255 - a, 1) * 1.15, 0, 1)  # 0..1 approximation of the mask opacity
    over = np.asarray(base, dtype=np.float32) * (1 - 0.6 * m[..., None]) + np.array([255, 30, 30]) * 0.6 * m[..., None]
    img = PILImage.fromarray(np.clip(over, 0, 255).astype(np.uint8))
    return [_to_mcp(img), json.dumps({"covered_area": f"{m.mean() * 100:.0f} %",
                                      "note": "red = where the module acts; very dark shadows / pure whites are hard to read"},
                                     ensure_ascii=False)]


@mcp.tool()
def auto_mask(path: str, name: str = "", target: str = "", points: list[list[float]] | None = None,
              exclude: list[list[float]] | None = None, box: list[float] | None = None,
              grow: float = 0.0, border: float = 0.004) -> list:
    """Mask from local segmentation (no API), vectorized into darktable polygons and saved as
    `name` in <photo>.masks.json. It can then be used in any module:
      "mask": {"shapes": [{"type": "auto", "name": "sky"}], "feather": 20}
    (combinable with other shapes, "mode": "difference"/"intersection", "invert", and a parametric mask).

    Three ways to designate the area (0..1 coordinates of the original photo, as in view_photo):
    - target: semantic area — sky, person, tree, vegetation, grass, water, sea, mountain, building,
      ground, road, sand, boat, vehicle, animal, lights, statue, flag, interior_walls, or any ADE20K
      class; several joined with "+" (e.g. "water+sky"); "subject" = salient foreground.
    - points (+ exclude) and/or box [x0, y0, x1, y1]: the designated object (SAM 2.1), most precise for a subject.
    - nothing: returns the scene composition (classes present and their share) to choose from.
    grow: dilate (+) / erode (-) the contour, as a fraction of the short side (e.g. 0.005).
    border: outer feather of the polygon (fraction of the short side); to follow fine details
    (branches, hair) add "feather" to the mask and/or intersect it with a parametric mask.
    Returns the mask as darktable renders it: also check its edges with inspect_detail."""
    photo = _p(path)
    img = _load_any(photo, 1024).convert("RGB")
    if not target and not points and not box:
        summary = sg.scene_summary(img)
        return [json.dumps({"scene_composition_%": summary,
                            "available_targets": sorted(sg.TARGETS) + [sg.SUBJECT]}, ensure_ascii=False)]
    if not name:
        raise ValueError("give the mask a name (e.g. 'sky', 'subject', 'water')")
    if points or box:
        prob, score = sg.sam_prob(img, points, exclude, box)
        source = {"sam": {"points": points, "exclude": exclude, "box": box}, "confidence": round(score, 3)}
        prob = sg.refine(img, prob, radius=4)
    else:
        prob = sg.refine(img, sg.target_prob(img, target))
        source = {"target": target}
    polys = sg.vectorize(prob, grow=grow)
    if not polys:
        return [json.dumps({"error": f"nothing found for {target or 'these points'} in this photo",
                            "scene_composition_%": sg.scene_summary(img)}, ensure_ascii=False)]
    ras = sg.rasterize(polys, img.size)
    fidelity = float(((ras > .5) & (prob > .5)).sum() / max(((ras > .5) | (prob > .5)).sum(), 1))
    f = dt.automask_file(photo)
    store = json.loads(f.read_text()) if f.exists() else {}
    store[name] = {**source, "polygons": polys, "border": border, "grow": grow,
                   "coverage_%": round(float(ras.mean() * 100), 1), "date": time.strftime("%Y-%m-%d %H:%M")}
    f.write_text(json.dumps(store, ensure_ascii=False))
    st = wf.load()
    wf.touch(st)
    wf.save(st)
    shown = preview_mask(path, {"shapes": [{"type": "auto", "name": name}]})
    info = {"mask": name, "polygons": len(polys), "points": sum(len(p["points"]) for p in polys),
            "vectorization_fidelity": round(fidelity, 3), **{k: v for k, v in source.items()},
            "usage": {"mask": {"shapes": [{"type": "auto", "name": name}]}},
            "masks_of_this_photo": sorted(store)}
    return [shown[0], json.dumps(info, ensure_ascii=False)]


@mcp.tool()
def edit_reference() -> str:
    """Documentation of every module and parameter available to edit_photo."""
    doc = {
        "exposure": "exposure (EV, default 0.7 on RAW), black (-0.1..0.1, >0 = denser blacks)",
        "white_balance": "warmth (-1 cool .. +1 warm), tint (-1 green .. +1 magenta) — mostly for RAW; reacts very strongly on HEIC: prefer color_calibration",
        "color_calibration (channelmixerrgb)": {
            "temperature": "CAT16 chromatic-adaptation white balance, in K: 5000 = neutral, 5300-5800 warms, 4300-4800 cools (gradual and clean, HEIC included)",
            "tint": "-1 green .. +1 magenta (0.2-0.5 = noticeable)",
            "red / green / blue": "channel mixer: output rows [R, G, B] (default [1,0,0] / [0,1,0] / [0,0,1]) — film-like shifts, e.g. blue [0.05, 0.1, 0.85]",
            "saturation / lightness": "[R, G, B]: saturation or lightness per primary (-1..1)",
            "grey": "[R, G, B]: BLACK AND WHITE conversion with a colour filter (e.g. [0.8, 0.2, 0] = red filter: dark sky, light skin)",
            "gamut": "gamut compression (default 1)",
        },
        "sigmoid (tone mapper)": "middle_grey_contrast (default 1.5; 1.2 soft, 2.0 punchy), contrast_skewness (-1..1), display_black_target (%; 2-6 = matte blacks), "
                                 "display_white_target (%; 90 = softened whites), hue_preservation (0-100), purity",
        "color_balance (colorbalancergb)": "vibrance, contrast, saturation_global/shadows/midtones/highlights, chroma_global/shadows/midtones/highlights, "
                                           "brilliance_global/shadows/midtones/highlights (-1..1); 4-way grading: shadows_/midtones_/highlights_/global_ + Y, C (0.05-0.2 typical), H (0-360); "
                                           "hue_angle. H angles: ~20 red/magenta, ~60 orange, ~90 yellow, ~140 green, ~200 cyan/teal, ~250 blue, ~300 violet",
        "color_equalizer (colorequal)": "sat_<hue> (0..2), hue_<hue> (-180..180), bright_<hue> (0..2) for red, orange, yellow, green, cyan, blue, lavender, magenta",
        "color_zones (colorzones)": {
            "select_by": "hue (default) | lightness | chroma: what selects the pixels",
            "saturation": "[[x, factor], ...] factor 1 = neutral, 0 = grey, 2 = double",
            "lightness": "[[x, EV], ...] 0 = neutral",
            "hue": "[[x, degrees], ...] hue shift",
            "x": "in natural units: Lab hue 0-360 (as sample_colors), luminance 0-100, chroma 0-180",
            "mode": "smooth | strong",
            "example": "highlights rolling off like a negative: {\"select_by\": \"lightness\", \"saturation\": [[0,1],[65,1],[100,0.55]]}",
        },
        "tone_curve (rgbcurve)": "{\"rgb\": [[x,y],...]} or {\"r\": [...], \"g\": [...], \"b\": [...]} (2-20 points, x=0.5 ≈ middle grey). Matte blacks: [0, 0.05-0.12]. Softened whites: [1, 0.92-0.97]",
        "local_contrast (bilat)": "detail (default 0.25; 0.5 = strong; <0 = softens), sigma_r, sigma_s, midtone",
        "shadows_highlights (shadhi)": "shadows (-100..100), highlights (-100..100), radius, compress",
        "diffuse (diffuse or sharpen)": "\"preset\" among: " + ", ".join(dt.DIFFUSE_PRESETS) +
                                        "; then override iterations, radius, radius_center, first..fourth (speeds), anisotropy_*, regularization, variance_threshold, sharpness, threshold. "
                                        "Optical softness: 'bloom' or 'surface blur' at low opacity; lens sharpness: 'lens deblur | soft'",
        "halation": "{strength (10-40), size (15-60), threshold (80-95: only highlights above it bleed), warmth (0 pure red .. 1 orange), optional mask}: "
                    "highlights bleed red-orange into neighbouring areas, like film without an anti-halation layer. Start low: it is strong.",
        "denoise (nlmeans)": "strength (default 50; 100-300 for night phone shots), radius (patch 1-4), luma (0..1), chroma (0..1). Denoise BEFORE grain. "
                             "Invisible on 1024 px previews: check with inspect_detail. Visible everywhere: diffuse preset 'denoise | fine/medium'",
        "dither": "{} or {\"method\": \"auto\"}: anti-banding dithering at the end of the pipeline. Add it as soon as a sky or gradient is pushed (check with detect_banding)",
        "lut (lut3d)": "{\"file\": \"name.cube\", \"colorspace\": \"srgb\"} — files in luts/ (empty by default). Only when choosing a film stock is part of the direction; dose with blend opacity",
        "vignette": "brightness (-1..1), saturation, scale, falloff_scale",
        "grain": "strength (0-100, default 25), scale (default 7.5), midtones_bias",
        "haze (hazeremoval)": "strength (-1..1): negative = atmospheric haze; distance",
        "glow (soften)": "amount, size, brightness, saturation: Pro-Mist-like diffusion",
        "bloom": "size, threshold, strength: white halo around light sources (prefer halation for a film look)",
        "velvia": "strength, bias: slide-film saturation",
        "graduatednd (graduated filter)": "density (EV), hardness, rotation, offset, hue + saturation (coloured gradient)",
        "black and white": "color_calibration grey [R,G,B] (colour filter) or color_balance chroma_global -1; + curve, local contrast, grain",
        "geometry (ALWAYS applied: 4x6 / 6x4 format enforced)": {
            "rotate": "degrees, + = counter-clockwise", "quarter_turns": "1, 2, 3 (clockwise)",
            "keystone_v / keystone_h": "perspective, -1..1", "format": "landscape | portrait | auto",
            "center_x / center_y": "frame centre (0..1)", "size": "1 = largest frame; 0.5 = 2x zoom (resolution: export warns below 250 dpi)",
        },
        "MULTIPLE INSTANCES": "every module (except white_balance/geometry) accepts a LIST = several stacked instances, each with its own mask and blend.",
        "MASKS (\"mask\" key)": {
            "parametric": "{\"L\": [low, high], \"C\": [...], \"h\": [...], \"invert\": [\"L\"]}; [a,b,c,d] for slopes; h [340, 20] wraps around",
            "shapes": "list of shapes (0..1 coordinates of the ORIGINAL photo):\n"
                      " - auto: {\"type\": \"auto\", \"name\": \"sky\"} — created by auto_mask (segmentation or designated object): THE way to work sky/subject/ground separately\n"
                      " - gradient: anchor [x,y], rotation (0 top, 90 left, 180 bottom, 270 right), compression (0.02 hard … 0.3 soft), curvature\n"
                      " - ellipse: center, radius [rx, ry], rotation, border (0.1-1)\n"
                      " - path: {\"points\": [[x,y], ...], \"border\": 0.01} closed polygon\n"
                      " - brush: {\"points\": [[x,y], ...], \"size\": 0.03, \"hardness\": 0.6, \"density\": 1} brush stroke (dodge & burn)\n"
                      " each shape: \"mode\" union|intersection|difference|exclusion (relative to the previous shapes), \"invert\", \"opacity\" (0..1)",
            "shapes + parametric": "combined by intersection (e.g. auto sky ∩ L > 60 = bright sky only)",
            "invert / feather / blur / contrast / brightness": "feather (0-100) = image-guided softening (follows fine contours); blur = mask blur",
            "check": "preview_mask before use, inspect_detail on the edges afterwards",
        },
        "BLEND (\"blend\" key)": "{\"mode\": normal|multiply|screen|overlay|softlight|hardlight|lighten|darken|color|hue|lightness|chromaticity|"
                                "rgb_red|rgb_green|rgb_blue|lab_l|lab_a|lab_b|hsv_value|hsv_color|..., \"opacity\": 0-100}. "
                                "rgb_*: the module only acts on that channel (no parametric mask with them)",
        "JPEG/HEIC": "already developed in 8-10 bits: sigmoid re-tonemaps, white_balance is harsh; color_calibration, tone_curve and color_balance are predictable. Watch for banding (detect_banding) and add dither",
        "disable": "set a module to null (e.g. {\"vignette\": null})",
    }
    return json.dumps(doc, indent=1, ensure_ascii=False)


# ---------------------------------------------------------------------------
# Series: plan, status, review, blind test
# ---------------------------------------------------------------------------

@mcp.tool()
def plan_series(photos: list[dict], notes: str = "") -> str:
    """Save the series plan AFTER sorting. For each kept photo:
    {"photo": "inbox/IMG_1.HEIC", "direction": "direction name", "references": ["xxx.jpg"],
     "intent": "the intended final image, in one or two sentences"}.
    Analyses how directions are spread (series variety). The plan waits for the user's approval:
    then call launch_series."""
    for p in photos:
        missing = {"photo", "direction", "intent"} - set(p)
        if missing:
            raise ValueError(f"{p.get('photo')}: missing fields {sorted(missing)}")
        p["photo"] = _rel(_p(p["photo"]))
        for r in p.get("references", []):
            if not (REFS / Path(r).name).exists():
                raise ValueError(f"reference not found: {r}")
        if len(p["intent"].strip()) < 25:
            raise ValueError(f"{p['photo']}: describe the intended final image (light, lead colours, texture)")
    st = wf.plan(photos, notes)
    n = len(photos)
    dirs: dict[str, int] = {}
    mainref: dict[str, int] = {}
    for p in photos:
        dirs[p["direction"]] = dirs.get(p["direction"], 0) + 1
        if p.get("references"):
            mainref[p["references"][0]] = mainref.get(p["references"][0], 0) + 1
    alerts = []
    for d, c in dirs.items():
        if n >= 5 and c / n > 0.4:
            alerts.append(f"'{d}' covers {c}/{n} photos: the series risks looking uniform")
    if n >= 4 and len(dirs) < 3:
        alerts.append(f"only {len(dirs)} directions for {n} photos")
    for r, c in mainref.items():
        if c > max(3, n // 3):
            alerts.append(f"reference {r} supports {c} photos: vary the supporting references")
    return json.dumps({"photos": n, "directions": dirs, "alerts": alerts,
                       "next": "present the plan to the user and wait for approval, then launch_series",
                       "status": wf.status_rows(st)}, ensure_ascii=False, indent=1)


@mcp.tool()
def launch_series() -> str:
    """Call once the user has approved the plan. From then on, a stop hook (scripts/series_guard.py)
    can keep the session going until every photo of the plan is "approved" or "abandoned"."""
    st = wf.load()
    if not st.get("photos"):
        raise ValueError("no plan: call plan_series first")
    st["plan_approved"] = True
    st.pop("pause", None)
    wf.touch(st)
    wf.save(st)
    return json.dumps({"series": "launched", "to_do": wf.remaining(st)}, ensure_ascii=False)


@mcp.tool()
def series_status() -> str:
    """Dashboard: status, direction, version, last score and missing checks of each photo."""
    st = wf.load()
    return json.dumps({"plan_approved": st.get("plan_approved"), "pause": st.get("pause"),
                       "remaining": wf.remaining(st), "photos": wf.status_rows(st)}, ensure_ascii=False, indent=1)


@mcp.tool()
def pause_series(reason: str) -> str:
    """Pause the series when the user's input is REALLY needed (blocking question, another request
    from them, broken tool). The pause lifts as soon as editing resumes. Do not use it to stop because
    a photo resists: change direction, or abandon it through review_photo."""
    if len(reason.strip()) < 15:
        raise ValueError("explain the reason for the pause")
    st = wf.load()
    st["pause"] = {"reason": reason, "activity": st.get("activity", 0), "date": time.strftime("%Y-%m-%d %H:%M")}
    wf.save(st)
    return "Series paused. Explain to the user what is blocking; it resumes with the next edit."


@mcp.tool()
def review_photo(path: str, grid: dict, score: int, verdict: str, next_action: str,
                 critic_response: str = "") -> str:
    """Demanding art-direction critique of the current version, REQUIRED after every editing cycle.
    grid: one real sentence for each key: direction, light, sky_backgrounds, colors, blacks_whites,
    texture_grain, phone_signs, mask_edges, framing.
    score: 1-10 (8 = would hold its place among the references). verdict: continue | approved | abandoned.
    next_action: the next correction (or, when abandoning, why; this is shown to the user).
    "approved" is REFUSED while the current version lacks: a compare with a reference, inspect_detail,
    quality_report, a blind test that did not obviously spot it, a score ≥ 8.
    critic_response: required when the blind critic spotted the photo with "likely" certainty."""
    res = wf.review(_p(path), grid, score, verdict, next_action, critic_response)
    res["expected_grid"] = wf.GRID if not res["accepted"] else None
    return json.dumps(res, ensure_ascii=False, indent=1)


def _sheet_cell(im: PILImage.Image, long_side: int) -> PILImage.Image:
    """Same size and compression as the references: the origin must not show through resolution."""
    import io
    im = im.copy()
    im.thumbnail((long_side, long_side), PILImage.LANCZOS)
    buf = io.BytesIO()
    im.save(buf, "JPEG", quality=78)
    return PILImage.open(io.BytesIO(buf.getvalue())).convert("RGB")


@mcp.tool()
def blind_test_sheet(path: str) -> list:
    """RESERVED FOR THE BLIND CRITIC ROLE. Anonymous sheet mixing the current version of a photo with
    5 references, shuffled, at the same resolution. The critic must point out the odd one out (not made
    by the same photographer / print process), then call blind_test_verdict with sheet_id."""
    photo = _p(path)
    st = wf.load()
    e = wf.entry(st, wf.key(photo))
    if e.get("version", 0) < 1:
        raise ValueError("no version to test")
    _, cur, _, v = _resolve(f"{path}#current", 1024)
    refs = _plan_refs(photo)
    others = [r for r in _list(REFS) if r not in refs]
    random.shuffle(others)
    chosen = (refs[:2] + others)[:5]
    ref_imgs = [(r.name, _load_any(r, 1200)) for r in chosen]
    long_side = int(np.median([max(im.size) for _, im in ref_imgs]))
    long_side = max(min(long_side, 900), 400)
    items = [("__photo__", _sheet_cell(cur, long_side))] + [(n, _sheet_cell(im, long_side)) for n, im in ref_imgs]
    random.shuffle(items)
    labels = "ABCDEF"
    sheet_id = hashlib.sha1(f"{photo}{time.time()}".encode()).hexdigest()[:8]
    key_map = {labels[i]: n for i, (n, _) in enumerate(items)}
    st["blind_tests"][sheet_id] = {"photo": wf.key(photo), "version": v, "keys": key_map,
                                   "date": time.strftime("%Y-%m-%d %H:%M")}
    st["blind_tests"] = dict(list(st["blind_tests"].items())[-60:])
    wf.save(st)
    grid = _grid([(labels[i], im) for i, (_, im) in enumerate(items)], cell=520, cols=3)
    return [_to_mcp(grid, 90), json.dumps({"sheet_id": sheet_id, "instructions":
            "These 6 images should come from the same photographer and the same print process. "
            "At least one does not. Judge the RENDERING (light, colour, blacks, whites, texture, grain, "
            "traces of a phone or of digital editing), not the subject or the place. Rank the suspects from "
            "most to least likely, give your certainty (obvious / likely / unsure) and precise reasons, "
            "then call blind_test_verdict."}, ensure_ascii=False)]


@mcp.tool()
def blind_test_verdict(sheet_id: str, suspects: list[str], certainty: str, reasons: str) -> str:
    """RESERVED FOR THE BLIND CRITIC ROLE, after blind_test_sheet. suspects: letters ranked from most
    to least suspicious. certainty: obvious | likely | unsure. reasons: what gives suspect #1 away, concretely."""
    st = wf.load()
    t = st["blind_tests"].get(sheet_id)
    if not t:
        raise ValueError("unknown sheet_id")
    cert = certainty.lower()
    if cert not in ("obvious", "likely", "unsure"):
        raise ValueError("certainty = obvious | likely | unsure")
    photo_label = next(k for k, n in t["keys"].items() if n == "__photo__")
    sus = [s.strip().upper() for s in suspects]
    spotted = bool(sus) and sus[0] == photo_label and cert != "unsure"
    rank = sus.index(photo_label) + 1 if photo_label in sus else None
    photo = ROOT / t["photo"]
    e = wf.entry(st, t["photo"])
    if e.get("version") == t["version"]:
        e["checks"]["blind_test"] = {"version": t["version"], "spotted": spotted, "certainty": cert,
                                     "rank": rank, "reasons": reasons}
    wf.touch(st)
    wf.save(st)
    wf.log(photo, f"**Blind test v{t['version']}** — photo = {photo_label}, suspects {sus}, certainty {cert} → "
                  f"{'SPOTTED' if spotted else 'not spotted'}\n- critic's reasons: {reasons}")
    return json.dumps({"the_edit_was": photo_label, "spotted": spotted, "rank_among_suspects": rank,
                       "certainty": cert, "for_the_retoucher": reasons if photo_label in sus[:2] else
                       "the critic could not tell it apart from the references"}, ensure_ascii=False)


# ---------------------------------------------------------------------------
# Export
# ---------------------------------------------------------------------------

def _feedback_template(done: list[str]) -> None:
    f = EXPORTS / "_feedback.md"
    head = ("# Feedback\n\nOne line per photo: 👍 / 👎 and a few words (what works, what bothers you).\n"
            "Leave empty if there is nothing to say. The agent reads this file at the start of a session "
            "and turns it into observations in style/STYLE_GUIDE.md.\n\n")
    txt = f.read_text() if f.exists() else head
    for name in done:
        if f"- {name}:" not in txt:
            txt += f"- {name}: \n"
    f.write_text(txt)


@mcp.tool()
def export_photos(paths: list[str], quality: int = 92, max_size: int = 0, out_dir: str = "exports",
                  force: bool = False) -> str:
    """Export full-quality JPEGs with the saved settings (<photo>.xmp), at an exact 4x6 ratio.
    Refuses photos of a series whose review was not approved (force=True only if the user explicitly
    asks for it). Adds one line per photo to exports/_feedback.md for the user's feedback."""
    out_root = ROOT / out_dir if not Path(out_dir).is_absolute() else Path(out_dir)
    out_root.mkdir(parents=True, exist_ok=True)
    st = wf.load()
    done, errors, names = [], [], []
    for p in paths:
        photo = _p(p)
        xmp = _xmp_file(photo)
        if not xmp.exists():
            errors.append(f"{photo.name}: not edited yet")
            continue
        e = st["photos"].get(wf.key(photo))
        if e and e.get("status") != "approved" and not force:
            errors.append(f"{photo.name}: status '{e.get('status')}', review not approved")
            continue
        out = out_root / f"{photo.stem}.jpg"
        try:
            if out.exists():
                out.unlink()
            dt.run_cli(photo, out, xmp=xmp, size=max_size or None, quality=quality, hq=True)
            w, h = _enforce_3_2(out, quality)
            dpi = min(w, h) / (10 / 2.54)
            warn = f" ⚠ only {dpi:.0f} dpi at 4x6: crop too tight" if dpi < 250 else ""
            done.append(f"{out} ({w}x{h}, {'6x4' if w > h else '4x6'}, {dpi:.0f} dpi){warn}")
            names.append(out.name)
        except Exception as ex:  # noqa: BLE001
            errors.append(f"{photo.name}: {ex}")
    if names and out_root == EXPORTS:
        _feedback_template(names)
    return json.dumps({"exported": done, "errors": errors}, ensure_ascii=False, indent=1)


def main():
    mcp.run()


if __name__ == "__main__":
    main()
