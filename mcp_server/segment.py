"""Local segmentation (ONNX, no API calls) used to build darktable "path" masks.

- SegFormer-B5 ADE20K (150 classes: sky, person, tree, water, building, mountain...)
- RMBG-1.4 (BRIA): main subject / salient foreground. Non-commercial licence.
- SAM 2.1 small: object designated by points and/or a box.

Models are downloaded once into .cache/models. Probability maps are cached per photo; contours are
vectorized into polygons (0..1 coordinates of the displayed photo).
"""
from __future__ import annotations

import hashlib
import json
import threading
import urllib.request
from pathlib import Path

import numpy as np
from PIL import Image

ROOT = Path(__file__).resolve().parent.parent
MODELS = ROOT / ".cache" / "models"
PROBS = ROOT / ".cache" / "seg"

_URLS = {
    "segformer_b5_ade.onnx": "https://huggingface.co/Xenova/segformer-b5-finetuned-ade-640-640/resolve/main/onnx/model.onnx",
    "segformer_config.json": "https://huggingface.co/Xenova/segformer-b5-finetuned-ade-640-640/resolve/main/config.json",
    "rmbg14.onnx": "https://huggingface.co/briaai/RMBG-1.4/resolve/main/onnx/model.onnx",
}
_SAM = "https://huggingface.co/onnx-community/sam2.1-hiera-small-ONNX/resolve/main/onnx/"
for _f in ("vision_encoder.onnx", "vision_encoder.onnx_data",
           "prompt_encoder_mask_decoder.onnx", "prompt_encoder_mask_decoder.onnx_data"):
    _URLS[f"sam21s/{_f}"] = _SAM + _f

# Readable targets -> ADE20K classes
TARGETS: dict[str, list[str]] = {
    "sky": ["sky"],
    "person": ["person"],
    "tree": ["tree", "palm"],
    "vegetation": ["tree", "palm", "plant", "grass", "flower", "field"],
    "grass": ["grass", "field"],
    "water": ["water", "sea", "river", "lake", "swimming pool", "waterfall", "fountain"],
    "sea": ["sea"],
    "mountain": ["mountain", "hill", "rock"],
    "building": ["building", "house", "skyscraper", "tower", "hovel", "wall", "column"],
    "ground": ["floor", "road", "sidewalk", "earth", "path", "sand", "land", "dirt track", "grass", "field", "runway",
               "stairs", "step", "stairway"],
    "road": ["road", "sidewalk", "path"],
    "sand": ["sand"],
    "boat": ["boat", "ship"],
    "vehicle": ["car", "bus", "truck", "van", "bicycle", "minibike", "boat", "ship", "airplane"],
    "animal": ["animal"],
    "lights": ["light", "lamp", "chandelier", "sconce", "streetlight"],
    "interior_walls": ["wall", "ceiling", "floor"],
    "statue": ["sculpture", "base"],
    "flag": ["flag"],
}
SUBJECT = "subject"  # salient foreground (RMBG)

_lock = threading.Lock()
_sessions: dict = {}


def _ensure(name: str) -> Path:
    f = MODELS / name
    f.parent.mkdir(parents=True, exist_ok=True)
    if not f.exists():
        tmp = f.with_suffix(f.suffix + ".part")
        urllib.request.urlretrieve(_URLS[name], tmp)
        tmp.rename(f)
    return f


def _session(name: str):
    import onnxruntime as ort
    if name not in _sessions:
        so = ort.SessionOptions()
        so.log_severity_level = 3
        _sessions[name] = ort.InferenceSession(str(_ensure(name)), so, providers=["CPUExecutionProvider"])
    return _sessions[name]


def labels() -> list[str]:
    cfg = json.loads(_ensure("segformer_config.json").read_text())
    return [cfg["id2label"][str(i)].strip() for i in range(len(cfg["id2label"]))]


def _box(x: np.ndarray, r: int) -> np.ndarray:
    import cv2
    return cv2.boxFilter(x, -1, (2 * r + 1, 2 * r + 1), borderType=cv2.BORDER_REFLECT)


def guided_filter(guide: np.ndarray, p: np.ndarray, r: int = 8, eps: float = 1e-3) -> np.ndarray:
    """Guided filter (He et al.): snaps the edges of a probability map to the image edges."""
    I = guide.astype(np.float32)
    p = p.astype(np.float32)
    mI, mp = _box(I, r), _box(p, r)
    a = (_box(I * p, r) - mI * mp) / (_box(I * I, r) - mI * mI + eps)
    b = mp - a * mI
    return np.clip(_box(a, r) * I + _box(b, r), 0, 1)


def _key(img: Image.Image, tag: str) -> Path:
    h = hashlib.sha1(img.tobytes()[:: 97] + str(img.size).encode() + tag.encode()).hexdigest()[:16]
    return PROBS / f"{tag}_{h}.npz"


def ade_probs(img: Image.Image) -> np.ndarray:
    """-> probabilities (150, H, W) at the size of img (float16)."""
    f = _key(img, "ade")
    if f.exists():
        return np.load(f)["p"]
    with _lock:
        sess = _session("segformer_b5_ade.onnx")
        x = np.asarray(img.convert("RGB").resize((640, 640), Image.BILINEAR), dtype=np.float32) / 255.0
        x = (x - [0.485, 0.456, 0.406]) / [0.229, 0.224, 0.225]
        x = x.transpose(2, 0, 1)[None].astype(np.float32)
        logits = sess.run(None, {sess.get_inputs()[0].name: x})[0][0]  # (150, 160, 160)
    import cv2
    W, H = img.size
    up = np.stack([cv2.resize(l, (W, H), interpolation=cv2.INTER_CUBIC) for l in logits])
    up = np.exp(up - up.max(0, keepdims=True))
    up /= up.sum(0, keepdims=True)
    PROBS.mkdir(parents=True, exist_ok=True)
    np.savez_compressed(f, p=up.astype(np.float16))
    return up.astype(np.float16)


def subject_prob(img: Image.Image) -> np.ndarray:
    f = _key(img, "rmbg")
    if f.exists():
        return np.load(f)["p"]
    with _lock:
        sess = _session("rmbg14.onnx")
        x = np.asarray(img.convert("RGB").resize((1024, 1024), Image.BILINEAR), dtype=np.float32) / 255.0 - 0.5
        x = x.transpose(2, 0, 1)[None].astype(np.float32)
        out = sess.run(None, {sess.get_inputs()[0].name: x})[0][0, 0]
    import cv2
    out = (out - out.min()) / max(out.max() - out.min(), 1e-6)
    W, H = img.size
    m = cv2.resize(out, (W, H), interpolation=cv2.INTER_CUBIC).clip(0, 1)
    PROBS.mkdir(parents=True, exist_ok=True)
    np.savez_compressed(f, p=m.astype(np.float16))
    return m


def _sam_embeddings(img: Image.Image):
    f = _key(img, "sam")
    if f.exists():
        z = np.load(f)
        return [z[f"e{i}"].astype(np.float32) for i in range(3)]
    for n in ("vision_encoder.onnx_data", "prompt_encoder_mask_decoder.onnx",
              "prompt_encoder_mask_decoder.onnx_data"):
        _ensure(f"sam21s/{n}")
    with _lock:
        sess = _session("sam21s/vision_encoder.onnx")
        x = np.asarray(img.convert("RGB").resize((1024, 1024), Image.BILINEAR), dtype=np.float32) / 255.0
        x = ((x - [0.485, 0.456, 0.406]) / [0.229, 0.224, 0.225]).transpose(2, 0, 1)[None].astype(np.float32)
        emb = sess.run(None, {"pixel_values": x})
    PROBS.mkdir(parents=True, exist_ok=True)
    np.savez_compressed(f, **{f"e{i}": e.astype(np.float16) for i, e in enumerate(emb)})
    return emb


def sam_prob(img: Image.Image, points: list | None = None, exclude: list | None = None,
             box: list | None = None) -> tuple[np.ndarray, float]:
    """Object designated by points (0..1) to include / exclude and/or a box [x0, y0, x1, y1] -> (0..1 map, score)."""
    emb = _sam_embeddings(img)
    pts = [(p, 1) for p in (points or [])] + [(p, 0) for p in (exclude or [])]
    if not pts and not box:
        raise ValueError("SAM: give at least one point or a box")
    feeds = {f"image_embeddings.{i}": emb[i] for i in range(3)}
    if pts:
        feeds["input_points"] = np.array([[[[x * 1024, y * 1024] for (x, y), _ in pts]]], np.float32)
        feeds["input_labels"] = np.array([[[l for _, l in pts]]], np.int64)
    else:
        feeds["input_points"] = np.zeros((1, 1, 0, 2), np.float32)
        feeds["input_labels"] = np.zeros((1, 1, 0), np.int64)
    feeds["input_boxes"] = (np.array([[[box[0] * 1024, box[1] * 1024, box[2] * 1024, box[3] * 1024]]], np.float32)
                            if box else np.zeros((1, 0, 4), np.float32))
    with _lock:
        sess = _session("sam21s/prompt_encoder_mask_decoder.onnx")
        iou, masks_, _ = sess.run(None, feeds)
    k = int(np.argmax(iou[0, 0]))
    logit = masks_[0, 0, k].astype(np.float32)
    import cv2
    W, H = img.size
    up = cv2.resize(logit, (W, H), interpolation=cv2.INTER_LINEAR)
    return 1 / (1 + np.exp(-up)), float(iou[0, 0, k])


def scene_summary(img: Image.Image) -> dict[str, float]:
    """Classes present (share of the image, %), to know which targets are worth using."""
    p = ade_probs(img)
    arg = p.argmax(0)
    names = labels()
    counts = np.bincount(arg.ravel(), minlength=len(names)) / arg.size
    return {names[i]: round(float(counts[i]) * 100, 1) for i in np.argsort(-counts) if counts[i] >= 0.01}


def target_prob(img: Image.Image, target: str) -> np.ndarray:
    """0..1 map of a readable target, a raw ADE class, or several of them joined with "+"."""
    parts = [t.strip().lower() for t in target.split("+")]
    names = labels()
    acc = None
    for t in parts:
        if t == SUBJECT:
            m = subject_prob(img).astype(np.float32)
        else:
            classes = TARGETS.get(t, [t])
            idx = [names.index(c) for c in classes if c in names]
            if not idx:
                raise ValueError(f"unknown target: {t}. Targets: {sorted(TARGETS) + [SUBJECT]} or an ADE20K class "
                                 f"(e.g. {', '.join(names[:12])}...)")
            m = ade_probs(img)[idx].astype(np.float32).sum(0)
        acc = m if acc is None else np.maximum(acc, m)
    return np.clip(acc, 0, 1)


def refine(img: Image.Image, prob: np.ndarray, radius: int = 6) -> np.ndarray:
    gray = np.asarray(img.convert("L"), dtype=np.float32) / 255.0
    return guided_filter(gray, prob, r=radius, eps=2e-3)


def vectorize(mask: np.ndarray, grow: float = 0.0, min_area: float = 0.002, max_points: int = 160,
              max_polys: int = 12) -> list[dict]:
    """Binary mask -> polygons (0..1), holes included. grow: dilation (+) / erosion (-) as a fraction of the short side."""
    import cv2
    H, W = mask.shape
    m = (mask > 0.5).astype(np.uint8)
    k = max(1, int(round(min(H, W) * 0.004)))
    m = cv2.morphologyEx(m, cv2.MORPH_OPEN, np.ones((k, k), np.uint8))
    m = cv2.morphologyEx(m, cv2.MORPH_CLOSE, np.ones((k, k), np.uint8))
    if grow:
        g = int(round(abs(grow) * min(H, W)))
        if g:
            ker = cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (2 * g + 1, 2 * g + 1))
            m = cv2.dilate(m, ker) if grow > 0 else cv2.erode(m, ker)
    contours, hier = cv2.findContours(m, cv2.RETR_CCOMP, cv2.CHAIN_APPROX_NONE)
    if hier is None:
        return []
    polys = []
    for c, h in zip(contours, hier[0]):
        area = cv2.contourArea(c) / (H * W)
        if area < min_area:
            continue
        per = cv2.arcLength(c, True)
        eps = per * 0.001
        approx = cv2.approxPolyDP(c, eps, True)
        while len(approx) > max_points:
            eps *= 1.4
            approx = cv2.approxPolyDP(c, eps, True)
        if len(approx) < 3:
            continue
        pts = [[round(float(x) / (W - 1), 5), round(float(y) / (H - 1), 5)] for x, y in approx[:, 0, :]]
        polys.append({"points": pts, "hole": bool(h[3] >= 0), "area": area})
    outer = sorted([p for p in polys if not p["hole"]], key=lambda p: -p["area"])[:max_polys]
    holes = sorted([p for p in polys if p["hole"]], key=lambda p: -p["area"])[:max_polys]
    return [{"points": p["points"], "hole": p["hole"]} for p in outer + holes]


def rasterize(polys: list[dict], size: tuple[int, int]) -> np.ndarray:
    """Polygons -> mask (to check how faithful the vectorization is)."""
    import cv2
    W, H = size
    m = np.zeros((H, W), np.uint8)
    for p in sorted(polys, key=lambda q: q["hole"]):
        pts = np.array([[x * (W - 1), y * (H - 1)] for x, y in p["points"]], np.int32)
        cv2.fillPoly(m, [pts], 0 if p["hole"] else 1)
    return m.astype(np.float32)
