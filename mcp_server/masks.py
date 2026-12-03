"""darktable masks: parametric (L / C / h), drawn (gradient, ellipse, path, brush) and blend modes.

A module setting can carry a "mask" and/or a "blend" key:
  "mask": {
     "parametric": {"L": [lo, hi] | [a, b, c, d], "C": [...], "h": [...], "invert": ["h"]},
     "shapes": [{"type": "gradient", "anchor": [x, y], "rotation": deg, "compression": 0..1,
                 "steepness": 0..1, "curvature": -2..2},
                {"type": "ellipse", "center": [x, y], "radius": [rx, ry], "rotation": deg, "border": 0.05},
                {"type": "path", "points": [[x, y], ...], "border": 0.01},        # closed polygon
                {"type": "brush", "points": [[x, y], ...], "size": 0.03, "hardness": 0.6},  # stroke
                {"type": "auto", "name": "sky"}],  # segmented mask saved by auto_mask
     "shapes_combine": "union" | "intersection",   # between shapes; a per-shape "mode" is possible
     # shapes AND parametric are combined by intersection
     "invert": false, "feather": 0..100, "blur": 0..100, "contrast": -1..1, "brightness": -1..1
  },
  "blend": {"mode": "normal", "opacity": 100}
Shape coordinates: 0..1 in the ORIGINAL photo as shown by view_photo (before geometry).
"""
from __future__ import annotations

import math
import struct

# --- darktable constants (src/develop/blend.h, masks.h) --------------------
MASK_ENABLED, MASK_DRAWN, MASK_PARAMETRIC = 1, 2, 4
CS_LAB, CS_RGB_SCENE = 2, 4
COMBINE_INV, COMBINE_INCL = 1, 2
BLENDIF_L, BLENDIF_C, BLENDIF_h = 0, 8, 9
FORM_PATH, FORM_GRADIENT, FORM_ELLIPSE, FORM_GROUP, FORM_BRUSH = 2, 16, 32, 4, 64
STATE_USE, STATE_SHOW, STATE_INVERSE, STATE_UNION, STATE_INTERSECTION = 1, 2, 4, 8, 16
STATE_DIFFERENCE, STATE_EXCLUSION = 32, 64
SHAPE_OPS = {"union": STATE_UNION, "intersection": STATE_INTERSECTION,
             "difference": STATE_DIFFERENCE, "exclusion": STATE_EXCLUSION}
POINT_NORMAL = 1
MASKS_VERSION = 6
BLEND_MODES = {
    "normal": 0x18, "lighten": 0x02, "darken": 0x03, "multiply": 0x04, "average": 0x05,
    "add": 0x06, "subtract": 0x07, "difference": 0x17, "screen": 0x09, "overlay": 0x0A,
    "softlight": 0x0B, "hardlight": 0x0C, "vividlight": 0x0D, "linearlight": 0x0E,
    "pinlight": 0x0F, "lightness": 0x10, "chromaticity": 0x11, "hue": 0x12, "color": 0x13,
    "coloradjust": 0x16, "lab_lightness": 0x1A, "lab_color": 0x1B,
    "hsv_value": 0x1C, "hsv_color": 0x1D, "lab_l": 0x1E, "lab_a": 0x1F, "lab_b": 0x20,
    # isolated RGB channels: apply the module to one channel only (e.g. halation = blur on red only)
    "rgb_red": 0x21, "rgb_green": 0x22, "rgb_blue": 0x23,
    "divide": 0x26, "geometric_mean": 0x28, "harmonic_mean": 0x29,
}
RGB_ONLY_MODES = {0x21, 0x22, 0x23, 0x1C, 0x1D}
_CH = {"L": (BLENDIF_L, 100.0, 8.0), "C": (BLENDIF_C, 128.0 * math.sqrt(2), 8.0), "h": (BLENDIF_h, 360.0, 15.0)}


def _keyframe(vals: list, scale: float, soft: float) -> tuple[list[float], bool]:
    """[lo, hi] or [a, b, c, d] -> 4 normalized values; lo > hi (hue) = wrapping range -> inversion."""
    if len(vals) == 2:
        lo, hi = float(vals[0]), float(vals[1])
        if lo > hi:  # e.g. h [330, 30]: select the outside of [30, 330]
            k = [hi, hi + soft, lo - soft, lo]
            return [v / scale for v in k], True
        k = [lo - soft, lo, hi, hi + soft]
    elif len(vals) == 4:
        k = [float(v) for v in vals]
    else:
        raise ValueError("a mask range = [low, high] or [a, b, c, d]")
    return [min(max(v / scale, -0.01), 1.01) for v in k], False


def blend_params(spec: dict | None, blend: dict | None, group_id: int = 0) -> str:
    spec, blend = spec or {}, blend or {}
    unknown = set(spec) - {"parametric", "shapes", "shapes_combine", "invert",
                           "feather", "blur", "contrast", "brightness"}
    if unknown:
        raise ValueError(f"unknown mask keys: {sorted(unknown)}")
    par = spec.get("parametric") or {}
    mode = BLEND_MODES.get(str(blend.get("mode", "normal")).lower())
    if mode is None:
        raise ValueError(f"unknown blend mode. Valid: {sorted(BLEND_MODES)}")

    mask_mode = MASK_ENABLED
    if group_id:
        mask_mode |= MASK_DRAWN
    blendif = 0
    params = [0.0, 0.0, 1.0, 1.0] * 16
    invert = set(par.get("invert", []))
    for ch, vals in par.items():
        if ch == "invert":
            continue
        if ch not in _CH:
            raise ValueError(f"unknown parametric channel: {ch} (L, C, h)")
        idx, scale, soft = _CH[ch]
        k, wrapped = _keyframe(vals, scale, soft)
        params[idx * 4: idx * 4 + 4] = k
        blendif |= 1 << idx
        if wrapped ^ (ch in invert):
            blendif |= 1 << (idx + 16)
    if blendif:
        mask_mode |= MASK_PARAMETRIC

    combine = 0  # shapes ∩ parametric (union is unreliable in darktable-cli: use 2 instances)
    if spec.get("invert"):
        combine |= COMBINE_INV
    uses_mask = mask_mode != MASK_ENABLED
    # without an explicit blend colour space darktable applies neither mask nor blend mode
    if mode in RGB_ONLY_MODES and blendif:
        raise ValueError("rgb_red/green/blue and hsv_* modes blend in RGB: no L/C/h parametric mask "
                         "with them (use shapes, or a separate instance)")
    cst = CS_LAB if blendif else CS_RGB_SCENE

    head = struct.pack("<IiIffIiIfIffffI2I",
                       mask_mode, cst, mode, 0.0, float(blend.get("opacity", 100.0)),
                       combine, group_id, blendif,
                       float(spec.get("feather", 0.0)), 5,  # guide = input after blur
                       float(spec.get("blur", 0.0)), float(spec.get("contrast", 0.0)),
                       float(spec.get("brightness", 0.0)), 0.0, 1, 0, 0)
    body = struct.pack("<64f", *params) + struct.pack("<16f", *([0.0] * 16))
    tail = b"\0" * 20 + struct.pack("<iii", 0, -1, 0)
    blob = head + body + tail
    assert len(blob) == 420
    if not uses_mask and mode == 0x18 and float(blend.get("opacity", 100.0)) == 100.0:
        return ""  # nothing special: keep the default blendop
    return blob.hex()


# --- drawn shapes --------------------------------------------------------

class Orientation:
    """Map "displayed photo" coordinates to darktable's mask space.
    t = (swap, flip_x, flip_y) applied in the normalized mask space -> display."""

    def __init__(self, swap=False, fx=False, fy=False, aspect=1.0):
        self.swap, self.fx, self.fy = swap, fx, fy
        self.aspect = aspect  # width / height of the displayed image

    def to_view(self, x, y):
        if self.fx:
            x = 1 - x
        if self.fy:
            y = 1 - y
        return (y, x) if self.swap else (x, y)

    def to_mask(self, u, v):
        x, y = (v, u) if self.swap else (u, v)
        if self.fx:
            x = 1 - x
        if self.fy:
            y = 1 - y
        return x, y

    def angle_to_mask(self, deg: float) -> float:
        # direction vector in pixels (y pointing down); darktable uses the angle -rotation
        a = math.radians(-deg)
        du, dv = math.cos(a), math.sin(a)
        dx, dy = (dv, du) if self.swap else (du, dv)
        if self.fx:
            dx = -dx
        if self.fy:
            dy = -dy
        return -math.degrees(math.atan2(dy, dx))


def _polyline_ctrl(pts: list[tuple[float, float]], closed: bool):
    """Bézier control points: straight segments (controls at one third), faithful to the contour."""
    n = len(pts)
    out = []
    for i, (x, y) in enumerate(pts):
        if closed or 0 < i < n - 1:
            px, py = pts[(i - 1) % n]
            nx, ny = pts[(i + 1) % n]
        else:  # ends of an open stroke
            px, py = pts[max(i - 1, 0)] if i else (2 * x - pts[1][0], 2 * y - pts[1][1])
            nx, ny = pts[i + 1] if i < n - 1 else (2 * x - pts[-2][0], 2 * y - pts[-2][1])
        c1 = (x + (px - x) / 3, y + (py - y) / 3)
        c2 = (x + (nx - x) / 3, y + (ny - y) / 3)
        out.append((c1, c2))
    return out


def _dedupe(pts: list[tuple[float, float]], eps: float = 1e-4) -> list[tuple[float, float]]:
    out = []
    for p in pts:
        if not out or abs(p[0] - out[-1][0]) > eps or abs(p[1] - out[-1][1]) > eps:
            out.append(p)
    if len(out) > 2 and abs(out[0][0] - out[-1][0]) <= eps and abs(out[0][1] - out[-1][1]) <= eps:
        out.pop()
    return out


def shape_forms(shapes: list[dict], orient: Orientation, base_id: int, shapes_combine: str = "union"):
    """-> (group_id, [forms]); each form is a dict ready for masks_history."""
    forms, members = [], []
    for i, s in enumerate(shapes):
        fid = base_id + 1 + i
        t = s.get("type")
        nb = 1
        if t == "group":  # nested group (e.g. auto mask: polygons + holes)
            _, sub = shape_forms(s["shapes"], orient, fid * 1000, "union")
            forms.extend(sub[:-1])
            g = sub[-1]
            g["id"], g["name"] = fid, s.get("name", f"group {fid}")
            members_blob = bytearray(bytes.fromhex(g["points"]))
            for k in range(0, len(members_blob), 16):
                struct.pack_into("<i", members_blob, k + 4, fid)
            g["points"] = bytes(members_blob).hex()
            forms.append(g)
            op_name = str(s.get("mode", shapes_combine if i else "union")).lower()
            op = SHAPE_OPS[op_name] if i else STATE_UNION
            state = STATE_USE | STATE_SHOW | op | (STATE_INVERSE if s.get("invert") else 0)
            members.append(struct.pack("<iiif", fid, base_id, state, float(s.get("opacity", 1.0))))
            continue
        if t == "gradient":
            ax, ay = orient.to_mask(*s.get("anchor", [0.5, 0.5]))
            pts = struct.pack("<6fi", ax, ay, orient.angle_to_mask(float(s.get("rotation", 0.0))),
                              float(s.get("compression", 0.5)), float(s.get("steepness", 0.0)),
                              float(s.get("curvature", 0.0)), 2)
            ftype = FORM_GRADIENT
        elif t == "ellipse":
            cx, cy = orient.to_mask(*s.get("center", [0.5, 0.5]))
            rx, ry = s.get("radius", [0.2, 0.2])
            if orient.swap:
                rx, ry = ry, rx
            pts = struct.pack("<6fi", cx, cy, float(rx), float(ry),
                              orient.angle_to_mask(float(s.get("rotation", 0.0))),
                              float(s.get("border", 0.05)), 1)  # proportional border
            ftype = FORM_ELLIPSE
        elif t in ("path", "brush"):
            raw = [tuple(map(float, p)) for p in s.get("points", [])]
            P = _dedupe([orient.to_mask(x, y) for x, y in raw])
            closed = t == "path"
            if len(P) < (3 if closed else 2):
                raise ValueError(f"{t}: at least {3 if closed else 2} distinct points")
            ctrl = _polyline_ctrl(P, closed)
            buf = b""
            if closed:
                b = float(s.get("border", 0.01))  # outer feather, fraction of the short side
                for (x, y), (c1, c2) in zip(P, ctrl):
                    buf += struct.pack("<8fi", x, y, *c1, *c2, b, b, POINT_NORMAL)
                ftype = FORM_PATH
            else:
                r = float(s.get("size", 0.03))  # brush radius, fraction of the short side
                for (x, y), (c1, c2) in zip(P, ctrl):
                    buf += struct.pack("<10fi", x, y, *c1, *c2, r, r, float(s.get("density", 1.0)),
                                       float(s.get("hardness", 0.6)), POINT_NORMAL)
                ftype = FORM_BRUSH
            pts, nb = buf, len(P)
        else:
            raise ValueError(f"unknown shape: {t} (gradient, ellipse, path, brush, auto)")
        forms.append({"id": fid, "type": ftype, "name": f"{t} {i + 1}", "points": pts.hex(), "nb": nb})
        op_name = str(s.get("mode", shapes_combine if i else "union")).lower()
        if op_name not in SHAPE_OPS:
            raise ValueError(f"unknown shape mode: {op_name} ({sorted(SHAPE_OPS)})")
        op = SHAPE_OPS[op_name] if i else STATE_UNION
        state = STATE_USE | STATE_SHOW | op | (STATE_INVERSE if s.get("invert") else 0)
        members.append(struct.pack("<iiif", fid, base_id, state, float(s.get("opacity", 1.0))))
    forms.append({"id": base_id, "type": FORM_GROUP, "name": f"group {base_id}",
                  "points": b"".join(members).hex(), "nb": len(members)})
    return base_id, forms
