"""Preemptive CPU supervisor. Observe-only heartbeat, one input owner.
Interrupt at released-key or pre-input checkpoints; do not replay transactions."""
from dataclasses import dataclass
from navigation import NavigationStop
import inference

class Preempted(NavigationStop):pass
@dataclass(frozen=True)
class Alert:
    code:str
    detail:str

def detect(s):
    if not isinstance(s,dict) or not s.get("reflexVersion"):return None
    if (s.get("fishing") or {}).get("active"):return Alert("fishing","Fast fishing feedback")
    if s.get("menu"):return Alert("menu","Native menu or event")
    if s.get("gameEvent"):return Alert("event","Native cutscene or event")
    if not s.get("ready"):return None
    loc=str(s.get("location",""))
    if s.get("farmFirstVersion") and loc.startswith("UndergroundMine"):
        import minecontrol,knowledge
        reason=minecontrol.risk(s,knowledge.ACTIVE)
        if reason:return Alert("danger",reason)
        if minecontrol.near(s):return Alert("hostile","Live nearby monster; stop mining")
        return None
    if loc.startswith("UndergroundMine") and s.get("health",100)<45:return Alert("danger","Low mine health; leave or recover")
    if s.get("goalVersion") and loc.startswith("UndergroundMine"):
        import minebrain
        if minebrain.threats(s,4):return Alert("hostile","Nearby hostile monster; defend or leave before mining")
    if s.get("time",0)>=2200:return Alert("night","Return and save")
    if s.get("energy",100)<=18:return Alert("energy","Recover energy or do non-tool work")
    return None

def observe(s):
    a=detect(s)
    if a:inference.preempt_background(2)
    return a

def pick(s,options):
    """Select only native-validated options already produced by controllers."""
    a=detect(s)
    if not a:return None
    if a.code=="night":
        candidates=[o for o in options if o.kind=="sleep" or o.kind=="travel" and o.family=="rest" and o.data.get("goal")=="FarmHouse"]
    elif a.code=="hostile":
        candidates=[o for o in options if o.family=="combat" or o.family=="rest" and o.kind!="wait"]
    elif a.code=="danger":
        candidates=[o for o in options if o.kind=="eat" or o.kind=="life" and o.data.get("name")=="mine_exit" or o.kind=="travel" and o.family=="rest"]
    elif a.code=="energy":
        candidates=[o for o in options if o.kind=="eat" or o.kind=="estate" and o.data.get("category")=="food"]
    else:return None
    return max(candidates,key=lambda o:o.score) if candidates else None

def progress_token(s):
    if not isinstance(s,dict):return None
    return (s.get("session"),s.get("saveKey"),s.get("location"),s.get("year"),s.get("season"),s.get("day"),
            s.get("menu"),(s.get("autoMenu") or {}).get("token"),bool((s.get("fishing") or {}).get("active")),bool(s.get("gameEvent")))

def changed(before,after):
    if not before or not after or not after.get("reflexVersion"):return False
    if progress_token(before)!=progress_token(after):return True
    a,b=detect(before),detect(after)
    return bool(b and (not a or a.code!=b.code))

def checkpoint(s,phase=None):
    """Called in the single controller before movement / next tool strike.
    Do not interrupt expected sleep, menu handling or recovery actions."""
    if not s.get("reflexVersion"):return
    if phase is None:
        import autonomy_context as ac
        phase=getattr(ac.ACTIVE,"reflex_phase",None) if ac.ACTIVE is not None else None
    if not phase:return
    a=detect(s)
    if not a:return
    if a.code in ("menu","fishing","event"):
        if phase.kind not in ("sleep","fish"):raise Preempted(a.detail)
    elif a.code=="night" and phase.family!="rest" and phase.kind!="sleep":
        raise Preempted(a.detail)
    elif a.code=="hostile" and phase.family not in ("combat","rest") and phase.kind!="eat":
        raise Preempted(a.detail)
    elif a.code=="danger" and phase.family!="rest" and phase.kind!="eat" and phase.data.get("name")!="fight" and not (phase.kind=="mine_native" and phase.data.get("verb")=="fight"):
        raise Preempted(a.detail)
    elif a.code=="energy" and phase.family in ("clearing","mining","crops") and phase.kind not in ("eat","refill_water","travel"):
        raise Preempted(a.detail)
