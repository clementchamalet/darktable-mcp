#!/usr/bin/env python3
"""Stop hook: keeps the agent from ending its turn while a launched series is unfinished.

Wire it as a "stop" hook in agent clients that support one. It reads the hook payload on stdin
(ignored) and prints {"decision": "block", "reason": ...} when the agent should keep working.

It lets the agent stop when: no series is launched (plan not approved by the user), every photo is
"approved" or "abandoned", an explicit pause (pause_series) is active with no work since, or the
agent was already sent back twice in a row without any progress (avoids an endless loop when a tool
is broken: the agent must then explain what is blocking).
"""
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
STATE = ROOT / "inbox" / "_series.json"
GUARD = ROOT / ".cache" / "series_guard.json"
MAX_RETRIES_WITHOUT_PROGRESS = 2


def main() -> int:
    try:
        json.load(sys.stdin)
    except Exception:  # noqa: BLE001
        pass
    if not STATE.exists():
        return 0
    try:
        st = json.loads(STATE.read_text())
    except Exception:  # noqa: BLE001
        return 0
    if not st.get("plan_approved"):
        return 0
    photos = st.get("photos", {})
    rest = {k: e for k, e in photos.items() if e.get("status") not in ("approved", "abandoned")}
    if not rest:
        return 0
    act = int(st.get("activity", 0))
    pause = st.get("pause")
    if pause and int(pause.get("activity", -1)) == act:
        return 0

    guard = {}
    if GUARD.exists():
        try:
            guard = json.loads(GUARD.read_text())
        except Exception:  # noqa: BLE001
            guard = {}
    if guard.get("activity") == act:
        guard["retries"] = int(guard.get("retries", 0)) + 1
    else:
        guard = {"activity": act, "retries": 1}
    GUARD.parent.mkdir(parents=True, exist_ok=True)
    GUARD.write_text(json.dumps(guard))
    if guard["retries"] > MAX_RETRIES_WITHOUT_PROGRESS:
        return 0  # truly stuck: let the agent hand back and explain

    lines = []
    for k, e in list(rest.items())[:12]:
        last = (e.get("reviews") or [{}])[-1]
        lines.append(f"- {k}: {e.get('status')}, v{e.get('version', 0)}"
                     + (f", last score {last.get('score')}/10" if last.get("score") else "")
                     + (f", refusals: {' | '.join(last.get('refusals', []))}" if last.get("refusals") else ""))
    reason = (
        f"The series is not finished: {len(rest)} photo(s) neither approved nor abandoned.\n"
        + "\n".join(lines)
        + "\nContinue the loop (series_status lists the missing checks): edit → checks → "
          "blind test by the critic role → review_photo. If a direction does not work, change it. "
          "Only if the user's input is really needed (or a tool is broken), call "
          "pause_series(reason) and explain."
    )
    print(json.dumps({"decision": "block", "reason": reason}, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    sys.exit(main())
