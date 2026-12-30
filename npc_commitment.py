"""NPC pursuit stability for agent 2.1.1. No game inputs in this module.

Keep one NPC identity, follow freshly observed geometry, and distinguish an
absent option from a real failed mission. Timers are bounded and never override
native route, emergency, menu or transaction guards.
"""
from __future__ import annotations
import audit, knowledge, life, release, agent

GRACE_MS=25000
GRACE_GAME_MIN=40
SAMPLE_GAP_MS=2500
MIN_MISSING_SAMPLES=3
RETARGET_MS=850
MAX_GAME_MIN=180
MAX_STEPS=24

def is_option(o):
    return bool(o and o.family=="social" and o.objective.startswith("social:") and len(o.objective)>7
                and o.kind in ("travel","approach","life"))

def active(m):
    return bool(m and m.get("family")=="social" and str(m.get("objective","")).startswith("social:"))

def name(m):
    return m["objective"].split(":",1)[1]

def tick(s):
    return knowledge.minutes(s["time"])

def sample_ms(s):
    n=s.get("publishedAt")
    return n if type(n) is int and n>0 else agent.unix_ms()

def live_npc(s,npc):
    # npcLive is sampled frequently by the bridge; only fall back if this
    # channel is absent, not when it explicitly says the NPC is absent.
    rows=s.get("npcLive")
    if not isinstance(rows,list):rows=life.rows(s.get("world") or {},"npcs")
    return next((v for v in rows if isinstance(v,dict) and v.get("id")==npc and type(v.get("x")) is int and type(v.get("y")) is int),None)

def location(s,npc):
    if live_npc(s,npc):return s["location"]
    return next((v.get("location") for v in life.rows(s.get("world") or {},"npcDirectory") if v.get("id")==npc and isinstance(v.get("location"),str)),None)

def ensure(s,m):
    # Existing V2.1 mission memory migrates without deleting the player's data.
    q=m.get("npc_lock")
    if not isinstance(q,dict):
        w=s.get("world") or {}
        prior=next((v for v in life.rows(w,"relationships") if v.get("id")==name(m)),{})
        q={"target":name(m),"started":tick(s),"steps":0,"last_progress":tick(s),
           "talked_before":prior.get("talked") is True,"missing":None,"retarget":None,"session":s.get("session")}
        m["npc_lock"]=q
    if q.get("session")!=s.get("session"):
        q.update(session=s.get("session"),missing=None,retarget=None)
    return q

def reset_missing(s,p,m):
    q=ensure(s,m)
    if q.get("missing") is not None:
        audit.emit("npc_lock_resume",s,{"npc":name(m),"reason":"live continuation available"},action=m["id"],outcome="resumed")
        q["missing"]=None
        p.dirty=True

def exhausted(s,m):
    q=ensure(s,m)
    if s.get("decisionVersion")==1:
        stagnant=q.get("stagnant_steps",0)
        if stagnant>=10 and tick(s)-q.get("last_closer",q["started"])>=40:
            return True
        return tick(s)-q["started"]>=MAX_GAME_MIN and tick(s)-q["last_progress"]>=40 or tick(s)-q["last_progress"]>=60
    return tick(s)-q["started"]>=MAX_GAME_MIN or q["steps"]>=MAX_STEPS

def missing_expired(s,p,m,reason):
    q=ensure(s,m)
    now=sample_ms(s)
    game=tick(s)
    w=q.get("missing")
    if not w:
        q["missing"]={"first_ms":now,"last_ms":now,"first_game":game,"last_game":game,"samples":1,"reason":reason}
        audit.emit("npc_lock_wait",s,{"npc":name(m),"destination":m["destination"],"reason":reason,"grace_seconds":GRACE_MS//1000,"grace_game_minutes":GRACE_GAME_MIN},action=m["id"],outcome="holding")
        p.dirty=True
        return False
    # Count genuinely new, spaced observations, not repetitions of a
    # single cached frame or a scheduler spinning several times per second.
    if now<w["first_ms"]:
        q["missing"]=None
        p.dirty=True
        return False
    if now-w["last_ms"]>=SAMPLE_GAP_MS or game>w["last_game"]:
        w.update(last_ms=now,last_game=game,samples=w["samples"]+1,reason=reason)
        p.dirty=True
    grace_ms,grace_game=(9000,20) if s.get("decisionVersion")==1 else (GRACE_MS,GRACE_GAME_MIN)
    return w["samples"]>=MIN_MISSING_SAMPLES and (now-w["first_ms"]>=grace_ms or game-w["first_game"]>=grace_game)

def retarget(s,p,m,dest):
    """Debounce changes of MAP, never changes of NPC identity."""
    q=ensure(s,m)
    if not dest or dest==m["destination"]:
        if q.get("retarget"):
            q["retarget"]=None
            p.dirty=True
        return False
    # Being on the same map with an actual live NPC is direct evidence.
    verified_here=dest==s["location"] and live_npc(s,name(m)) is not None
    candidate=q.get("retarget")
    now=sample_ms(s)
    if not verified_here:
        if not candidate or candidate["location"]!=dest or now<candidate["since"]:
            q["retarget"]={"location":dest,"since":now}
            p.dirty=True
            return False
        if now-candidate["since"]<RETARGET_MS:return False
    old=m["destination"]
    m["destination"]=dest
    m["retargets"]=m.get("retargets",0)+1
    q["retarget"]=None
    p.dirty=True
    audit.emit("npc_lock_retarget",s,{"npc":name(m),"from":old,"to":dest,"identity_unchanged":True},action=m["id"],outcome="retargeted")
    return True

def route_ready(s,m):
    # Do not walk toward yesterday's map when the live directory says that
    # the NPC moved or is temporarily absent.
    return location(s,name(m))==m["destination"]

def record(s,a,p,m,o,outcome):
    q=ensure(s,m)
    if o.kind in ("travel","approach","explore"):
        q["steps"]+=1
        axy=(a.get("tileX"),a.get("tileY"))
        sxy=(s.get("tileX"),s.get("tileY"))
        if outcome=="confirmed" and (a["location"]!=s["location"] or axy!=sxy):
            old_npc,new_npc=live_npc(s,name(m)),live_npc(a,name(m))
            if s.get("decisionVersion")==1 and a["location"]==s["location"] and old_npc and new_npc and all(type(v) is int for v in (*axy,*sxy)):
                old_dist=abs(sxy[0]-old_npc["x"])+abs(sxy[1]-old_npc["y"])
                new_dist=abs(axy[0]-new_npc["x"])+abs(axy[1]-new_npc["y"])
                if new_dist<q.get("best_distance",old_dist) or new_dist<=1:
                    q.update(best_distance=new_dist,stagnant_steps=0,last_closer=tick(a),last_progress=tick(a))
                else:
                    q.setdefault("best_distance",old_dist)
                    q["stagnant_steps"]=q.get("stagnant_steps",0)+1
            else:
                q["last_progress"]=tick(a)
                q.update(stagnant_steps=0,last_closer=tick(a))
                q.pop("best_distance",None)
            audit.emit("npc_lock_progress",a,{"npc":name(m),"destination":m["destination"],"steps":q["steps"],"from":[s["location"],*sxy],"to":[a["location"],*axy]},action=m["id"],outcome="movement")
        p.dirty=True

def finish(s,p,m,reason,success):
    if not active(m):return
    q=ensure(s,m)
    audit.emit("npc_lock_release",s,{"npc":name(m),"reason":reason,"steps":q["steps"],"missing":q.get("missing"),"success":success},action=m["id"],outcome="completed" if success else "deferred")
