"""Strictly admitted fallback after a bounded period with no progress.

Never creates a command or weakens a hard constraint. The caller still
refreshes the chosen option against the live snapshot before dispatch.
"""
from __future__ import annotations

import audit
import cognitive
import progress_policy
import strategy


def alternate(s, profile, policy, choices):
    if policy.stage < 10 or not progress_policy.actor_ready(s) or cognitive.night_locked(s, profile):
        return None
    m = strategy.mission(profile)
    if m:
        # Resume the original task whenever its continuation is feasible.
        same = [o for o in choices if o.kind != "wait" and strategy.matches(m, o)]
        if same:
            return None
        if m.get("objective") == "seed_shop" and s["time"] >= 1500:
            return None
    permitted = [o for o in choices if o.kind != "wait"]
    # Do not switch to another long-distance mission while preserving intent.
    local = [o for o in permitted if o.kind in ("farm","loot","refill_water")
        or o.kind == "life" and o.data.get("name") in ("mail","quest_board","forage","clear","harvest")
        or o.kind == "estate" and o.data.get("action") in ("merge","deposit")]
    if not local and not m:
        local = [o for o in permitted if o.kind in ("approach","explore","travel")]
    if local:
        o = max(local, key=lambda x: (x.kind not in progress_policy.MOVEMENT, x.score, x.id))
        audit.emit("recovery_fallback", s, {"stage":policy.stage,"retained_mission":m.get("id") if m else None,
            "chosen":o.id,"hard_guards_retained":True},action=o.id,outcome="selected")
        return o
    marker=(s.get("location"),s.get("time"),policy.stage)
    if getattr(policy,"last_no_fallback",None)!=marker:
        policy.last_no_fallback=marker
        audit.emit("recovery_no_candidate",s,{"stage":policy.stage,"admitted":len(permitted),
            "reason":"No safe independent live action; observe without new input"},
            action="recovery",outcome="deferred")
    return None
