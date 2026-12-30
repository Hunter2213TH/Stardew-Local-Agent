"""V1.9: persistent intent, bounded recovery, live candidate arbitration.
No thread owns game inputs here. Only observer's existing lease executes actions.
"""
from __future__ import annotations
from collections import Counter
import audit, life, knowledge
from navigation import tile_of
import projects
import sectors

ROUTING={"approach","explore","travel"}
BAD={"blocked","unconfirmed","no_work","no_site","stopped","return incomplete","unsupported"}
RECOVERY_LIMIT=4
ROUTINE_LIMIT=8
def enabled(s):return s.get("missionVersion")==1
def clock(s):return knowledge.minutes(s["time"])
def state(s,p):
    r=p.data.setdefault("mission_runtime",{"day":None,"tasks":{},"history":[],"lessons":[]})
    if r.get("day")!=life.date_key(s):
        for v in r["tasks"].values():
            if v.get("status") not in ("completed","waiting"):
                v.update(status="paused",batch_done=False,reason="new_day_revalidate")
        r.update(day=life.date_key(s),active=None,recovery_reviews=0,normal_reviews=0,pending=None,
            recent=[],idle=0,review_at=-999,last_effect=clock(s),blocked={},candidate_summary={},board_checked=False,last_incident=None,agenda=[])
        p.dirty=True
    return r
def ident(o):return o.objective or o.id
def persistent(o):
    # A sector has its own ledger; crop batches have their own verified counts.
    return ident(o).startswith(("ship:","project:path:","quest:","social:","storage:","loot:","mail","quest_board"))
def fingerprint(s,o):
    """Only meaningful changes allow a failed transaction to be reconsidered.
    Coordinates/clock/noisy snapshot timestamp cannot clear a failure."""
    if o is None:return ""
    w=s.get("world") or {}
    e=s.get("estate") or {}
    rows=tuple(sorted((str(i.get("id")),int(i.get("count",0)),int(i.get("slot",-1))) for i in e.get("slots",[]) if isinstance(i,dict)))
    return str((s.get("location"),rows,s.get("money"),tuple(e.get("emptySlots",[])), 
        str(o.data.get("target",o.data.get("tile"))) if o.kind not in ROUTING else "", 
        tuple((q.get("id"),q.get("completed")) for q in w.get("quests",[]) or [])))[:1500]
def incident(s,p,reason,objective=None,**detail):
    r=state(s,p)
    now=clock(s)
    key=str(reason)+":"+str(objective or "")
    old=r.get("last_incident") or {}
    if old.get("key")==key and now-old.get("at",-999)<30:return
    ent={"key":key,"at":now,"date":life.date_key(s),"time":s["time"],"location":s["location"],"xy":list(tile_of(s)),"reason":reason,"objective":objective,**detail}
    r["last_incident"]=ent
    r["pending"]=ent
    r["lessons"].append(ent)
    r["lessons"]=r["lessons"][-60:]
    p.dirty=True
    audit.emit("activity_watchdog",s,ent,action=objective or "review",outcome="detected")
def review_kind(s,p):
    r=state(s,p)
    if r.get("pending") and r.get("recovery_reviews",0)<RECOVERY_LIMIT and clock(s)-r.get("review_at",-999)>=20:return "recovery"
    if r.get("normal_reviews",0)<ROUTINE_LIMIT:return "routine"
    return None
def charge(s,p,kind):
    r=state(s,p)
    key="recovery_reviews" if kind=="recovery" else "normal_reviews"
    r[key]=r.get(key,0)+1
    r["review_at"]=clock(s)
    p.dirty=True
def refund(s,p,kind):
    r=state(s,p)
    key="recovery_reviews" if kind=="recovery" else "normal_reviews"
    r[key]=max(0,r.get(key,0)-1)
    p.dirty=True
def reviewed(s,p,kind,ok):
    r=state(s,p)
    if ok and kind=="recovery":r["pending"]=None
    p.dirty=True
def context(s,p):
    r=state(s,p)
    return {"active":r.get("active"),"tasks":list(r["tasks"].values())[-12:],
            "pending_incident":r.get("pending"),"agenda":r.get("agenda",[]),"filtered_candidates":r.get("candidate_summary"),
            "reviews":{"routine":r.get("normal_reviews"),"recovery":r.get("recovery_reviews")},
            "last_effect_minutes":r.get("last_effect"),"lessons":r["lessons"][-5:]}

def task(s,p,o):
    r=state(s,p)
    k=ident(o)
    if k not in r["tasks"]:
        if len(r["tasks"])>=80:
            removable=next((x for x,v in r["tasks"].items() if x!=r.get("active") and v.get("status")!="active"),None)
            if removable:r["tasks"].pop(removable)
        r["tasks"][k]={"id":k,"family":o.family,"status":"planned","first_date":life.date_key(s),"attempts":0,"effects":0}
    return r["tasks"][k]
def pause(s,p,reason):
    if not enabled(s) or not p:return
    r=state(s,p)
    v=r["tasks"].get(r.get("active"))
    if v and v["status"]=="active":
        v.update(status="paused",reason=str(reason)[:140])
        p.dirty=True

def quarantine(s,p,o,reason,minutes=40):
    r=state(s,p)
    k=ident(o)
    r["blocked"][k]={"until":clock(s)+minutes,"reason":reason,"fingerprint":fingerprint(s,o)}
    if k.startswith("sector:") and reason=="route_oscillation":
        import sectors
        if sectors.active(p)[0]==k.removeprefix("sector:"):
            sectors.finish(s,p,"Repeated actual reverse edges; deferred until new survey/next day")
    v=r["tasks"].get(k)
    if v:v.update(status="blocked",reason=reason)
    if r["active"]==k:r["active"]=None
    p.dirty=True
def allowed(s,p,o):
    if not enabled(s) or not p:return True
    if o.kind in ("wait","sleep","eat") or o.objective=="night":return True
    r=state(s,p)
    b=r["blocked"].get(ident(o))
    if not b:return True
    # Route failures cannot be bypassed merely by moving; retry after bounded cooldown.
    return clock(s)>=b["until"]

def begin(s,p,o):
    if not enabled(s) or not p or not (persistent(o) or ident(o) in state(s,p).get("agenda",[])):return
    r=state(s,p)
    k=ident(o)
    v=task(s,p,o)
    old=r["tasks"].get(r["active"])
    # Preserves previous mission through capacity/reflex/UI interruptions.
    if old and old["id"]!=k and old["status"]=="active":old.update(status="paused",reason="preempted by "+k)
    prev=v["status"]
    v.update(status="active",last_step=o.id,location=s["location"],time=s["time"],target=o.data.get("target",o.data.get("tile")),attempts=v["attempts"]+1)
    r["active"]=k
    p.dirty=True
    if prev!="active":audit.emit("mission_runtime_resume",s,dict(v),action=k,outcome="active")

def actual_effect(s,a,o,outcome,meta):
    if o.kind in ROUTING or o.kind=="wait":return False
    if o.kind=="loot":return outcome=="confirmed" and s.get("inventory")!=a.get("inventory")
    if o.kind in ("farm","layout"):return any(int(v)>0 for v in (meta.get("farm_counts") or {}).values())
    if o.kind=="plan_bed":return outcome=="planned"
    if o.kind=="life" and o.data.get("name")=="mail":return bool(meta.get("mail_read") or s.get("inventory")!=a.get("inventory"))
    if o.kind=="life" and o.data.get("name")=="quest_board":return bool(meta.get("quest_board_inspected"))
    if o.kind=="life" and o.data.get("name")=="service":return s.get("money")!=a.get("money") or s.get("inventory")!=a.get("inventory")
    return outcome=="confirmed"

def record(s,a,p,o,outcome,meta):
    # Scoped import: avoids an existing dependency cycle.
    import cognitive
    if not enabled(s) or not p:return
    r=state(s,p)
    k=ident(o)
    v=r["tasks"].get(k)
    effect=actual_effect(s,a,o,outcome,meta)
    entry={"time":s["time"],"id":o.id,"objective":k,"kind":o.kind,"from":list(tile_of(s)),"to":list(tile_of(a)),
        "location":s["location"],"destination":a["location"],"effect":effect,"outcome":outcome,"error":str(meta.get("error",
        ""))[:180]}
    r["recent"].append(entry)
    r["recent"]=r["recent"][-24:]
    if effect:
        r["last_effect"]=clock(s)
        r["idle"]=0
        if v:
            v["effects"]+=1
            v["failures"]=0
            # Craft/withdraw are prerequisites, not project completion.
            final=(not k.startswith("project:path:") or o.data.get("name")=="place_path" and projects.root(p)["goals"].get(k.removeprefix("project:"),{}).get("done"))
            if final:
                # A sector comprises many clear actions, not just one.
                if k.startswith("sector:") and sectors.active(p)[0]==k.removeprefix("sector:"):
                    final=False
                    if v["effects"]>=8:
                        v.update(status="paused",batch_done=True,reason="clearing batch done; sector remains unfinished")
                        if r["active"]==k:r["active"]=None
                if final:
                    v.update(status="completed",reason="verified effect")
                    r["active"]=None if r["active"]==k else r["active"]
                if final:
                    r["history"].append(dict(v))
                    r["history"]=r["history"][-60:]
    if o.kind=="wait" and s["time"]!=a["time"] and 600<=s["time"]<2100 and s.get("energy",0)>18:
        r["idle"]+=1
        if r["idle"]>=2 and not cognitive.night_locked(s,p):
            incident(s,p,"idle_without_effect",r.get("active"),wait_ticks=r["idle"],candidate_summary=r.get("candidate_summary"))
    elif o.kind!="wait":r["idle"]=0
    if outcome in BAD and not meta.get("failed_portal"):
        if v:
            v["failures"]=v.get("failures",0)+1
            if v["failures"]>=2 and not (s.get("decisionVersion")==1 and k.startswith("sector:")):
                quarantine(s,p,o,"repeated_failure")
                incident(s,p,"repeated_failure",k,error=entry["error"])
    if o.kind in ROUTING and s.get("decisionVersion")!=1:
        recent=[x for x in r["recent"][-8:] if x["kind"] in ROUTING and x["location"]==s["location"] and x["destination"]==a["location"] and (not s.get("taskV21Version") or x["objective"]==k)]
        reverses=sum(x["from"]==entry["to"] and x["to"]==entry["from"] for x in recent[:-1])
        repeat=sum(x["from"]==entry["from"] and x["to"]==entry["to"] for x in recent[:-1])
        if (reverses>=1 and repeat>=1 or repeat>=2) and not any(x["effect"] for x in r["recent"][-4:]):
            quarantine(s,p,o,"route_oscillation",60)
            incident(s,p,"route_oscillation",k,edge=[entry["from"],entry["to"]])
    p.dirty=True

def candidates(s,p,raw,permitted):
    """Expose the difference between available and filtered actions, not raw map dumps."""
    r=state(s,p)
    r["candidate_summary"]={"raw":dict(Counter(o.family or o.kind for o in raw if o.kind!="wait")),"permitted":dict(Counter(o.family or o.kind for o in permitted if o.kind!="wait"))}
    p.dirty=True

def resume(s,p,opts):
    r=state(s,p)
    v=r["tasks"].get(r.get("active"))
    if not v:
        paused=[o for o in opts if ident(o) in r["tasks"] and r["tasks"][ident(o)].get("status")=="paused"
                and not ident(o).startswith("loot:") and not r["tasks"][ident(o)].get("batch_done") and allowed(s,p,o)]
        if paused:
            return max(paused,key=lambda o:(o.kind not in ROUTING,o.score))
        return None
    matches=[o for o in opts if ident(o)==v["id"] and o.kind!="wait" and allowed(s,p,o)]
    if matches:return max(matches,key=lambda o:(o.kind not in ROUTING,o.score))
    # Missing live candidate does not mean completed. Keep paused, allow other work.
    v.update(status="paused",reason="no current verified continuation")
    r["active"]=None
    p.dirty=True
    incident(s,p,"mission_candidate_missing",v["id"])
    return None

def fallback(s,p,opts):
    """CPU backup agenda. No random walking or bypass of safety/departure gates."""
    r=state(s,p)
    order={"crops":0,"income":1,"development":2,"quests":3,"storage":4,"animals":5,"clearing":6,"social":7,"fishing":8,"home":9,"exploration":10}
    recent={x["id"] for x in r["recent"][-6:] if x["outcome"] in BAD}
    work=[o for o in opts if o.kind in ("life","estate","farm","fish","plan_bed","loot") and o.id not in recent and allowed(s,p,o)]
    if not work:
        # Only directed movement with actual target/route, never blind discovery.
        recent_goals={x["objective"] for x in r["recent"][-5:] if x["kind"] in ROUTING}
        work=[o for o in opts if allowed(s,p,o) and ident(o) not in recent_goals and o.family in order and
              (o.kind=="approach" and o.data.get("target") or o.kind=="travel" and o.data.get("route") and o.family not in ("exploration","clearing"))]
    if not work:return None
    return min(work,key=lambda o:(order.get(o.family,20),-o.score,o.id))

def agenda_ids(raw):
    # Small, meaningful live candidates, highest score per objective. No
    # coordinates invented by the model. Exclude speculative exploration.
    by={}
    for o in raw:
        if o.kind in ("wait","sleep","eat") or o.family in ("rest","exploration","recovery") or not ident(o):continue
        if ident(o) not in by or by[ident(o)].score<o.score:by[ident(o)]=o
    return [ident(o) for o in sorted(by.values(),key=lambda o:(-o.score,o.id))[:32]]
def assign_agenda(s,p,ids,raw):
    r=state(s,p)
    allowed=set(agenda_ids(raw))
    r["agenda"]=[k for k in ids if k in allowed][:6]
    by={ident(o):o for o in raw}
    for k in r["agenda"]:
        row=task(s,p,by[k])
        if (row.get("status")=="completed" or row.get("batch_done")) and row.get("time")!=s["time"]:
            row.update(status="planned",effects=0,batch_done=False,reason="new live objective requested by strategist")
    p.dirty=True
    audit.emit("mission_agenda",s,{"ordered_objectives":r["agenda"]},action="planning",outcome="planned")
def agenda_pick(s,p,opts):
    r=state(s,p)
    for k in r.get("agenda",[]):
        row=r["tasks"].get(k,{})
        if row.get("status")=="completed" or row.get("batch_done"):continue
        choices=[o for o in opts if ident(o)==k and allowed(s,p,o) and o.kind!="wait"]
        if choices:return max(choices,key=lambda o:(o.kind not in ROUTING,o.score))
        if row and row.get("status")!="blocked":row.update(status="paused",reason="requires new live candidate")
    return None
