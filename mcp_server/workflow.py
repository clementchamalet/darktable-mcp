"""Series tracking: art-direction plan, per-photo status, versions, checks and blind tests.

The state lives in inbox/_series.json. It is human-readable and can be read by an agent client's
stop hook (see scripts/series_guard.py) to keep a launched series from ending while some photo is
neither approved nor abandoned.
"""
from __future__ import annotations

import json
import threading
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
STATE = ROOT / "inbox" / "_series.json"
VERSIONS = ROOT / ".cache" / "versions"
_lock = threading.RLock()

DONE = {"approved", "abandoned"}

# Critique grid required for every review (key -> question)
GRID = {
    "direction": "Does the photo tell the announced direction, pushed all the way? Is the intended final image reached?",
    "light": "Is the light physically credible (time of day, direction, temperature of shadows and reflections)?",
    "sky_backgrounds": "Are the sky and large flat areas clean, without banding or muddy colour?",
    "colors": "Do the 1-2 lead colours sing while the rest stays quiet?",
    "blacks_whites": "Blacks and whites: density, texture, clipping, as in the references?",
    "texture_grain": "Texture, grain, softness: film or digital?",
    "phone_signs": "Is any 'phone' sign left (HDR, crunchy micro-contrast, smoothing, cyan sky, digital white, everything sharp)?",
    "mask_edges": "Does any mask give itself away (halo, fringe, blotch)?",
    "framing": "Is the framing decisive and serving the subject?",
}
MIN_SCORE_TO_APPROVE = 8
MIN_VERSIONS_TO_ABANDON = 6


def key(photo: Path) -> str:
    try:
        return str(photo.resolve().relative_to(ROOT))
    except ValueError:
        return str(photo.resolve())


def load() -> dict:
    with _lock:
        if STATE.exists():
            return json.loads(STATE.read_text())
        return {"plan_approved": False, "activity": 0, "photos": {}, "blind_tests": {}}


def save(st: dict) -> None:
    with _lock:
        STATE.parent.mkdir(parents=True, exist_ok=True)
        tmp = STATE.with_suffix(".tmp")
        tmp.write_text(json.dumps(st, indent=1, ensure_ascii=False))
        tmp.replace(STATE)


def entry(st: dict, k: str) -> dict:
    e = st["photos"].setdefault(k, {"status": "todo", "version": 0, "checks": {}, "reviews": []})
    e.setdefault("checks", {})
    e.setdefault("reviews", [])
    return e


def touch(st: dict) -> None:
    st["activity"] = int(st.get("activity", 0)) + 1


def log(photo: Path, text: str) -> None:
    f = photo.with_name(photo.name + ".log.md")
    stamp = time.strftime("%Y-%m-%d %H:%M")
    with open(f, "a") as fh:
        fh.write(f"\n### {stamp}\n{text.strip()}\n")


# ---------------------------------------------------------------------------
# Versions
# ---------------------------------------------------------------------------

def _vdir(k: str) -> Path:
    return VERSIONS / k.replace("/", "__")


def record_version(photo: Path, edits: dict, note: str, preview: str) -> int:
    with _lock:
        st = load()
        k = key(photo)
        e = entry(st, k)
        e["version"] = int(e.get("version", 0)) + 1
        e["preview"] = preview
        if e["status"] in ("todo", "approved"):
            e["status"] = "in_progress"  # any edit after approval reopens the photo
        touch(st)
        save(st)
    d = _vdir(k)
    d.mkdir(parents=True, exist_ok=True)
    v = e["version"]
    (d / f"v{v:03d}.json").write_text(json.dumps({"version": v, "date": time.strftime("%Y-%m-%d %H:%M"),
                                                  "note": note, "preview": preview, "edits": edits},
                                                 indent=1, ensure_ascii=False))
    log(photo, f"**v{v}** — {note or '(no note)'}")
    return v


def versions(photo: Path) -> list[dict]:
    d = _vdir(key(photo))
    if not d.exists():
        return []
    return [json.loads(f.read_text()) for f in sorted(d.glob("v*.json"))]


def version(photo: Path, v: int) -> dict:
    f = _vdir(key(photo)) / f"v{int(v):03d}.json"
    if not f.exists():
        raise ValueError(f"version v{v} not found for {photo.name}")
    return json.loads(f.read_text())


def mark(photo: Path, check: str, extra: dict | None = None) -> None:
    """Record that a check was run on the current version."""
    with _lock:
        st = load()
        e = entry(st, key(photo))
        e["checks"][check] = {"version": e.get("version", 0), **(extra or {})}
        touch(st)
        save(st)


def missing_checks(e: dict) -> list[str]:
    v = e.get("version", 0)
    c = e.get("checks", {})
    missing = []
    if v < 1:
        return ["no edit yet"]
    if c.get("compare_ref", {}).get("version") != v:
        missing.append("side-by-side compare with a reference (compare with a '…#current' path and a reference)")
    if c.get("inspect", {}).get("version") != v:
        missing.append("inspect_detail on the current version")
    if c.get("quality", {}).get("version") != v:
        missing.append("quality_report on the current version")
    t = c.get("blind_test", {})
    if t.get("version") != v:
        missing.append("blind test by the critic role on the current version")
    return missing


# ---------------------------------------------------------------------------
# Review
# ---------------------------------------------------------------------------

def review(photo: Path, grid: dict, score: int, verdict: str, next_action: str,
           critic_response: str = "") -> dict:
    verdict = verdict.lower()
    if verdict not in ("continue", "approved", "abandoned"):
        raise ValueError("verdict = continue | approved | abandoned")
    absent = [k for k in GRID if len(str(grid.get(k, "")).strip()) < 12]
    if absent:
        raise ValueError("incomplete grid: answer every question with a real sentence — "
                         + " ; ".join(f"{k}: {GRID[k]}" for k in absent))
    with _lock:
        st = load()
        k = key(photo)
        e = entry(st, k)
        refusals = []
        if verdict == "approved":
            refusals += missing_checks(e)
            if int(score) < MIN_SCORE_TO_APPROVE:
                refusals.append(f"score {score}/10 < {MIN_SCORE_TO_APPROVE}: not yet at the level of the references")
            t = e["checks"].get("blind_test", {})
            if t.get("version") == e.get("version") and t.get("spotted"):
                if t.get("certainty") == "obvious":
                    refusals.append("the blind critic spotted the edit as obvious: "
                                    f"{t.get('reasons', '')}")
                elif len(critic_response.strip()) < 30:
                    refusals.append("the blind critic spotted the edit (likely): explain in critic_response "
                                    "why their reasons do not hold, or continue")
        if verdict == "abandoned":
            if e.get("version", 0) < MIN_VERSIONS_TO_ABANDON:
                refusals.append(f"abandon refused before {MIN_VERSIONS_TO_ABANDON} versions: change direction instead")
            if len(next_action.strip()) < 20:
                refusals.append("explain in next_action why the photo is abandoned (it will be shown to the user)")
        rev = {"version": e.get("version", 0), "date": time.strftime("%Y-%m-%d %H:%M"), "score": int(score),
               "requested_verdict": verdict, "accepted": not refusals, "grid": grid,
               "next_action": next_action, "critic_response": critic_response, "refusals": refusals}
        e["reviews"] = (e["reviews"] + [rev])[-12:]
        if not refusals and verdict in DONE:
            e["status"] = verdict
            if verdict == "abandoned":
                e["abandon_reason"] = next_action
        elif e["status"] in ("todo",):
            e["status"] = "in_progress"
        touch(st)
        save(st)
    lines = "\n".join(f"- {k}: {v}" for k, v in grid.items())
    log(photo, f"**Review v{rev['version']}** — score {score}/10, requested: {verdict} → "
               f"{'accepted' if not refusals else 'REFUSED'}\n{lines}\n- next: {next_action}"
               + (f"\n- refusals: {' | '.join(refusals)}" if refusals else ""))
    return {"accepted": not refusals, "status": e["status"], "refusals": refusals}


# ---------------------------------------------------------------------------
# Series plan
# ---------------------------------------------------------------------------

def plan(photos: list[dict], notes: str = "") -> dict:
    with _lock:
        st = load()
        keep = st.get("photos", {})
        new = {}
        for p in photos:
            k = p["photo"]
            e = keep.get(k, {"status": "todo", "version": 0, "checks": {}, "reviews": []})
            e.update({"direction": p["direction"], "references": p.get("references", []),
                      "intent": p.get("intent", "")})
            new[k] = e
        st["photos"] = new
        st["plan_approved"] = False
        st["plan_notes"] = notes
        st.pop("pause", None)
        touch(st)
        save(st)
    return st


def status_rows(st: dict) -> list[dict]:
    rows = []
    for k, e in st.get("photos", {}).items():
        rows.append({"photo": k, "status": e.get("status"), "direction": e.get("direction", ""),
                     "version": e.get("version", 0),
                     "last_score": (e.get("reviews") or [{}])[-1].get("score"),
                     "missing_checks": [] if e.get("status") in DONE else missing_checks(e)})
    return rows


def remaining(st: dict) -> list[str]:
    return [k for k, e in st.get("photos", {}).items() if e.get("status") not in DONE]
