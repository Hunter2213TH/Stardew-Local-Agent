"""Evidence-driven daily dependency chain used by the sole Task Director.

This is an HTN-style finite set of live prerequisites, not a second input
owner. Existing strategy and project ledgers remain compatible.
"""
from __future__ import annotations
import audit, cognitive, strategy, daily, life, knowledge
from navigation import tile_of

PHASES = ("care", "prepare_bed", "capacity", "buy_seed", "return_to_farm", "plant", "grow", "ship", "develop")


def state(s, p):
    r = p.data.setdefault("htn_v26", {})
    day = life.date_key(s)
    if r.get("date") != day:
        r.update(date=day, phase=None, completed=[], suspended=[], active=None,shop_deferred_logged=False)
        p.dirty = True
    return r


def select(s, p, options):
    """Only pick from already admitted live options; no coordinate guessing."""
    r = state(s, p)
    usable = [o for o in options if o.kind != "wait"]
    if not usable:
        return None
    seeds = cognitive.usable_seed_count(s)
    need = strategy.seed_needed(s, p)
    shop_due = need and daily.shop_open(s, "SeedShop") and 900 <= s["time"] < 1500
    if need:
        r["next_seed_check"]="current_live_window" if shop_due else "next_open_window"
        if not shop_due and s["time"]>=900 and not r.get("shop_deferred_logged"):
            r["shop_deferred_logged"]=True
            audit.emit("htn_dependency_wait",s,{"phase":"buy_seed","reason":"shop_closed_or_outside_departure_window","fallback":"continue other work","seeds":seeds},action="buy_seed",outcome="deferred")
            p.dirty=True
    else:r.pop("next_seed_check",None)
    def pick(phase, rows):
        if not rows:
            return None
        if r.get("phase") != phase:
            r["phase"] = phase
            audit.emit("htn_stage", s, {"phase": phase, "seeds": seeds, "need_seed": need,
                "free_slots": cognitive.free_slots(s), "vacant_beds": strategy.vacant_beds(s,p),
                "actions": [o.id for o in rows][:12]}, action=phase, outcome="selected")
            p.dirty = True
        return max(rows, key=lambda o: (o.kind not in ("travel","approach","explore"), o.score, o.id))
    # Urgent mature/dry crop and watering source first.
    care = [o for o in usable if o.kind == "refill_water" or o.objective == "crops:care"
            and (o.kind != "travel" or seeds > 0)]
    if care:
        return pick("care", care)
    if shop_due and cognitive.needs_capacity(s, p):
        capacity = [o for o in usable if cognitive.capacity_task(o)]
        if capacity:
            return pick("capacity", capacity)
    # Have a crop bed planned before buying more seed where feasible, but
    # absence of a plan never permanently cancels a live affordable errand.
    if s["location"] == "Farm" and s["time"] < 1500 and (need or seeds):
        beds = [o for o in usable if o.kind == "plan_bed"]
        if beds:
            return pick("prepare_bed", beds)
    if shop_due:
        shop = [o for o in usable if o.objective == "seed_shop"]
        if shop:
            return pick("buy_seed", shop)
    if seeds > 0 and s["time"] < 1730:
        crops = [o for o in usable if o.objective == "crops:plant"]
        if crops:
            return pick("plant", crops)
        if s["location"] not in strategy.HOME:
            back = [o for o in usable if o.kind == "travel" and o.data.get("goal") == "Farm"]
            if back:
                return pick("return_to_farm", back)
    # After a sale or storage action is verified, the regular director can
    # choose other work. No mandatory wait for growing crops.
    return None


def begin(s, p, o):
    r = state(s, p)
    obj = o.objective or o.id
    old = r["active"]
    if o.kind == "wait":
        return
    if old and old["objective"] != obj and old.get("status") == "running":
        r["suspended"] = [x for x in r["suspended"] if x["objective"] != old["objective"]]
        r["suspended"].append({**old, "status": "paused"})
        r["suspended"] = r["suspended"][-12:]
    if old and old["objective"] == obj:
        old.update(status="running",last_action=o.id)
        p.dirty=True
    else:
        resume = next((x for x in r["suspended"] if x["objective"] == obj), None)
        if resume:
            r["suspended"].remove(resume)
        r["active"] = {**(resume or {}), "objective": obj, "family": o.family,
                       "status": "running", "last_action": o.id}
        r["active"].setdefault("effects", 0)
        p.dirty = True


def record(s, a, p, o, outcome, effect):
    r = state(s, p)
    active = r.get("active")
    if not active or active["objective"] != (o.objective or o.id):
        return
    if effect:
        active["effects"] += 1
        active["status"] = "verified_effect"
        r["completed"] = (r["completed"] + [{"objective": active["objective"],
                            "time": a["time"], "action": o.id}])[-30:]
    elif outcome in ("blocked", "unconfirmed", "no_work", "no_site", "stopped"):
        active["status"] = "deferred"
    elif outcome == "planned":
        active["status"] = "planned"
    p.dirty = True
