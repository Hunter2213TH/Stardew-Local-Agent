"""Small, bounded detours from already admitted live actions.

The persistent strategy mission remains the owner; no inputs or new targets.
"""
from __future__ import annotations

import audit
import knowledge
import life
from navigation import tile_of

MAX_DETOURS = 6


def ledger(s, profile):
    row = profile.data.setdefault("opportunities", {})
    if row.get("date") != life.date_key(s):
        row.clear()
        row.update(date=life.date_key(s), attempts={}, total=0)
        profile.dirty = True
    return row


def rank(o):
    if o.objective in ("mail", "starter_parcel"):
        return 3
    if o.objective == "quest_board":
        return 2
    if o.objective.startswith("forage:"):
        return 1
    return 0


def pick(s, profile, candidates, mission=None):
    import cognitive
    if not s.get("decisionVersion") or not s.get("ready") or s.get("menu") or s.get("gameEvent"):
        return None
    if cognitive.night_locked(s, profile) or s["time"] >= 2000 or s.get("energy", 0) <= 18:
        return None
    free = cognitive.free_slots(s)
    if free is None or free < 1:
        return None
    # Avoid missing a shopping window for an optional detour.
    if mission and mission.get("objective") == "seed_shop" and s["time"] >= 1500:
        return None
    row = ledger(s, profile)
    if row["total"] >= MAX_DETOURS:
        return None
    pos = tile_of(s)
    choices = []
    for o in candidates:
        priority = rank(o)
        if not priority or o.kind not in ("life", "approach"):
            continue
        if priority == 1 and (free < 2 or o.kind != "life"):
            continue
        target = o.data.get("target", o.data.get("tile"))
        if not isinstance(target, (tuple, list)) or len(target) != 2:
            continue
        if any(type(v) is not int for v in target):
            continue
        distance = abs(pos[0] - target[0]) + abs(pos[1] - target[1])
        if distance > 5 or row["attempts"].get(o.id, 0):
            continue
        # At most two approach phases plus one actual action per objective.
        count = sum(v for k, v in row["attempts"].items() if k.startswith("approach:" + o.objective))
        if o.kind == "approach" and count >= 2:
            continue
        choices.append((priority, o.kind == "life", -distance, o.score, o.id, o))
    return max(choices, key=lambda x: x[:-1])[-1] if choices else None


def commit(s, profile, o):
    if not rank(o) or o.kind not in ("life", "approach") or not s.get("decisionVersion"):
        return
    row = ledger(s, profile)
    row["attempts"][o.id] = row["attempts"].get(o.id, 0) + 1
    row["total"] += 1
    profile.dirty = True
