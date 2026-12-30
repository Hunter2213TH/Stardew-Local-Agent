"""Single foreground action owner; typed readiness and bounded recovery.
No game writes from background workers. All input remains in existing guards.
"""
from __future__ import annotations
import time
import audit

def enabled(s):return s.get("coordinationVersion")==1

def walk_interruption(status):
    code=status.get("code","") or "unknown"
    reason=str(status.get("reason","walk not admitted"))[:180]
    if code=="action_busy" or code=="menu_or_event":
        return "Game not ready (menu/animation): "+reason
    if code in ("expiry","start_changed","context"):
        return "Live state stale: "+reason
    if code=="foreground_lost":return "Game lost foreground: "+reason
    if code=="emergency_stop":return "Observer stopped: F9 emergency stop"
    return "Movement lease unavailable: "+reason

def await_walk_ready(ctl,s,timeout=1.2):
    from navigation import ObservationInterrupted
    until=time.monotonic()+timeout
    while s.get("walkGate")!="ready":
        code=s.get("walkGate","unavailable")
        if code!="action_busy":
            raise ObservationInterrupted(walk_interruption({"code":code,"reason":code}))
        if time.monotonic()>=until:
            raise ObservationInterrupted("Game not ready (menu/animation): bounded movement readiness wait")
        time.sleep(.035)
        s=ctl.current() # F9/focus/lease checks remain authoritative
    return s

def opportunity(s,p,candidates):
    """Rank only admitted non-motion alternatives, not fictional actions.
    Called after existing mission/urgent priorities, never to bypass guards."""
    if not enabled(s) or s.get("time",0)>=2100 or s.get("energy",0)<=15:return None
    if not candidates:return None
    recent=p.data.get("coordination_v23",{}).get("recent",[])
    bad={x["objective"] for x in recent[-8:] if x["outcome"] in ("blocked","unconfirmed","stopped")}
    usable=[o for o in candidates if o.kind not in ("wait","sleep","travel","approach","explore","mine_move") and (o.objective or o.id) not in bad]
    if not usable:return None
    family_order={"crops":35,"income":29,"storage":25,"shopping":24,"clearing":23,"development":21,"quests":20,"fishing":18,"social":12}
    return max(usable,key=lambda o:(family_order.get(o.family,0)+o.score,o.id))

def record(s,p,o,outcome,meta):
    if not enabled(s):return
    import life
    r=p.data.setdefault("coordination_v23",{})
    if r.get("date")!=life.date_key(s):
        r.clear()
        r.update(date=life.date_key(s),recent=[])
    k=o.objective or o.id
    r["recent"].append({"objective":k,"outcome":outcome,"reason":str(meta.get("error",""))[:160]})
    r["recent"]=r["recent"][-24:]
    p.dirty=True
    if outcome in ("blocked","unconfirmed","stopped") and meta.get("error"):
        import error_memory
        error_memory.note(s,p,k,str(meta["error"]))
