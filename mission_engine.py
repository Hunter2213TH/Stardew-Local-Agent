"""V2 CPU mission director. Selects only candidates validated by existing skill
and navigation gates; never sends input. All data is scoped to one save.
"""
from __future__ import annotations
from collections import Counter
import audit, life, knowledge
from navigation import tile_of
import cognitive

VERSION=1
MOTION={"travel","approach","explore","recover","mine_move"}
BAD={"blocked","unconfirmed","no_work","no_site","stopped","return incomplete","unsupported"}
TRANSACTIONS={"ship","service","deliver","gift","romance","machine_load","machine_collect","place_chest","place_path","place","place_surface","eat","feed_hay"}
FAMILIES=("crops","income","storage","clearing","development","shopping","quests","animals","social","fishing","home","mining")
def enabled(s):return s.get("cognitiveV2Version")==VERSION
def key(o):return o.objective or o.id
def clock(s):return knowledge.minutes(s["time"])
def state(s,p):
    root=p.data.setdefault("v2_runtime",{})
    if root.get("day")!=life.date_key(s):
        previous=root.get("day")
        if previous:
            history=root.setdefault("days",[])
            history.append({"date":previous,"verified":root.get("verified",{}),"failed":root.get("failed",{}),"waits":root.get("waits",0),"active":root.get("active")})
            del history[:-30]
        # Keep interrupted objectives as advisory history, not permission
        # to replay transactions in a new day.
        root.update(day=life.date_key(s),active=None,paused=[],verified={},failed={},cooldowns={},recent=[],waits=0,wait_streak=0,last_reason="",last_effect=clock(s),wake=None,last_diversified_at=0)
        p.dirty=True
    return root

def capabilities(s,p):
    import cognitive, strategy, progression, projects
    dep=strategy.dependencies(s,p)
    stage,metrics=progression.assess(s,p)
    graph=[]
    def node(goal,status,requires=(),**fields):
        graph.append({"id":goal,"state":status,"requires":list(requires),**fields})
    free=cognitive.free_slots(s)
    seed=cognitive.usable_seed_count(s)
    crop_need=dep.get("vacant_beds",0)
    node("inventory_capacity","unknown" if free is None else "ready" if free>0 else "blocked",free_slots=free)
    node("seasonal_seeds","ready" if seed>0 else "resource_blocked",count=seed)
    node("crop_expansion","ready" if seed>0 and crop_need else "needs_site" if seed>0 else "blocked",["seasonal_seeds","inventory_capacity"],vacant=crop_need)
    node("farm_foundation","completed" if stage!="early" else "in_progress",["crop_expansion","inventory_capacity"],stage=stage,metrics=metrics)
    node("progression_mine","ready_for_review" if stage!="early" else "locked_by_policy",["farm_foundation"])
    q=projects.root(p).get("goals",{})
    for ident,row in list(q.items())[:10]:
        missing=[r for r in row.get("requires",[]) if isinstance(r,dict) and r.get("verified") is not True]
        node(ident,row.get("state","unknown"),[str(r.get("id") or r.get("name") or r.get("kind")) for r in missing],
            gold_missing=row.get("gold_missing"),materials=row.get("materials",[])[:8],supported=row.get("supported"))
    return graph

def context(s,p):
    r=state(s,p)
    return {"active":r.get("active"),"paused":r.get("paused",[])[-5:],"verified":r.get("verified",{}),"failed":r.get("failed",{}),
            "recent":r.get("recent",[])[-6:],"wait_streak":r.get("wait_streak"),"wake":r.get("wake"),
            "dependency_graph":capabilities(s,p),"last_reason":r.get("last_reason"),"recent_days":r.get("days",[])[-2:]}

def is_critical(s,o):
    return o is not None and (o.kind in ("sleep","eat","refill_water","mine_native","mine_move") or o.family in ("combat",
        "rest") and o.kind!="wait" or o.objective in ("crops:care","crops:plant","mail","bag_space","starter_parcel") or o.objective.startswith("capacity:") or o.kind=="loot")
def actionable(s,p,raw,permitted):
    import cognitive, mission_runtime as mr
    allowed={o.id for o in cognitive.allowed_options(s,p,raw) if mr.allowed(s,p,o)}
    r=state(s,p)
    now=clock(s)
    return [o for o in permitted if o.id in allowed and o.kind!="wait" and now>=r["cooldowns"].get(key(o),-1) and o.family not in ("exploration","recovery")]

def choose(s,p,raw,permitted,selected):
    """Existing urgent decisions, active long travel/sector, and LLM plan keep
    authority. Fix idle/starvation only with prevalidated alternatives."""
    if not enabled(s) or p is None:return selected
    import cognitive, strategy, sectors, projects, inventory_brain
    r=state(s,p)
    if cognitive.night_locked(s,p) or s["time"]>=2130 or s.get("health",100)<40 or s.get("energy",270)<18 or is_critical(s,selected):return selected
    if strategy.mission(p) or projects.root(p).get("local"):return selected
    opts=actionable(s,p,raw,permitted)
    if not opts:
        if selected and selected.kind!="wait" and clock(s)<r["cooldowns"].get(key(selected),-1):
            return next((o for o in permitted if o.kind=="wait"),None)
        return selected
    # Keep phase when an actual continuation remains, never replay a
    # successful transaction merely because its tool authorized.
    active=r.get("active")
    if active and active.get("family") not in ("clearing","exploration") and active.get("status") in ("running","paused"):
        same=[o for o in opts if key(o)==active["id"]]
        if same:
            return max(same,key=lambda o:(o.kind not in MOTION,o.score))
    if selected and selected.family=="clearing":
        # At a batch boundary make room for a real market, farming or
        # development opportunity before clearing another distant sector.
        count=r["verified"].get("clearing",0)
        if count>=8 and count-r.get("last_diversified_at",0)>=6:
            other=[o for o in opts if o.family in ("crops","income","shopping","development","storage") and (o.kind not in MOTION or o.family=="shopping" and o.objective=="seed_shop")]
            if other:
                choice=max(other,key=lambda o:(o.family=="crops",o.family=="income",o.score))
                r["last_diversified_at"]=count
                p.dirty=True
                r["last_reason"]="Completed clearing batch; act on a live farm/economy dependency"
                return choice
    if selected and selected.kind!="wait" and clock(s)>=r["cooldowns"].get(key(selected),-1):return selected
    # No idle if there is a concrete, permitted productive phase. No
    # speculative exploration or new commands. Prefer under-served families.
    def rank(o):
        group=cognitive.group(o) or o.family
        base=FAMILIES.index(group) if group in FAMILIES else 30
        return (o.kind in MOTION,base+min(8,r["verified"].get(group,0)),r["failed"].get(key(o),0),-o.score,o.id)
    choice=min(opts,key=rank)
    r["last_reason"]="Alternative verified work instead of waiting"
    p.dirty=True
    audit.emit("v2_alternative",s,{"choice":choice.id,"replaced":getattr(selected,"id",None),"reason":r["last_reason"]},action=choice.id,outcome="selected")
    return choice

def begin(s,p,o):
    if not enabled(s) or not p:return
    r=state(s,p)
    if o.kind=="wait":
        r["wake"]={"reason":"no admitted alternative","recheck_game_time":s["time"],"condition":"fresh tick or changed live options"}
        p.dirty=True
        return
    old=r.get("active")
    if old and old["id"]!=key(o) and old.get("status")=="running":
        r["paused"].append({**old,"status":"paused"})
        r["paused"]=r["paused"][-12:]
    r["active"]={"id":key(o),"step":o.id,"kind":o.kind,"family":o.family,"status":"running","location":s["location"],"time":s["time"],"revision":s.get("snapshotRevision")}
    r["wake"]=None
    p.dirty=True

def pause(s,p,reason):
    if not enabled(s) or not p:return
    r=state(s,p)
    if r.get("active") and r["active"].get("status")=="running":
        r["active"].update(status="paused",reason=str(reason)[:160])
        p.dirty=True

def record(s,after,p,o,outcome,meta,report=None):
    if not enabled(s) or not p:return
    import mission_runtime as mr
    r=state(s,p)
    before_counts=Counter()
    after_counts=Counter()
    for frame,counts in ((s,before_counts),(after,after_counts)):
        for i in frame.get("inventory") or []:
            if isinstance(i,dict) and isinstance(i.get("id"),str):counts[i["id"]]+=i.get("count",0)
    delta={k:after_counts[k]-before_counts[k] for k in before_counts.keys()|after_counts.keys() if before_counts[k]!=after_counts[k]}
    effect=mr.actual_effect(s,after,o,outcome,meta)
    if o.kind=="sleep":effect=life.date_key(s)!=life.date_key(after) and (after.get("lastSaved") or {}).get("date")==life.date_key(after)
    if o.kind=="life" and o.data.get("name") in ("machine_load","machine_collect"):effect=outcome=="confirmed" and bool(delta)
    if o.kind=="life" and o.data.get("name")=="service":effect=bool(delta or s.get("money")!=after.get("money"))
    # A route is a prerequisite, not goal completion. Preserve active
    # objectives through transitions and do not count movement as work.
    note={"id":o.id,"objective":key(o),"family":o.family,"outcome":outcome,"verified":effect,"time":s["time"],
        "location":s["location"],"end_location":after["location"],"from":list(tile_of(s)),"to":list(tile_of(after)),"inventory_delta":delta,
        "money_delta":after.get("money",0)-s.get("money",0),"error":str(meta.get("error",""))[:160]}
    r["recent"].append(note)
    r["recent"]=r["recent"][-32:]
    if effect:
        r["verified"][o.family]=r["verified"].get(o.family,0)+1
        r["last_effect"]=clock(s)
        r["wait_streak"]=0
        r["failed"].pop(key(o),None)
        if r.get("active") and r["active"]["id"]==key(o):r["active"]["status"]="completed"
    elif o.kind=="wait":
        if s["time"]!=after["time"]:
            r["waits"]+=1
            r["wait_streak"]+=1
            if r["wait_streak"]>=2 and s["time"]<2100 and s.get("energy",0)>18 and not cognitive.night_locked(s,p):
                mr.incident(s,p,"idle_without_effect",key(o),wait_ticks=r["wait_streak"])
    elif outcome in BAD:
        k=key(o)
        r["failed"][k]=r["failed"].get(k,0)+1
        if r["failed"][k]>=2:
            r["cooldowns"][k]=clock(s)+45
            if r.get("active") and r["active"]["id"]==k:r["active"].update(status="blocked",reason=outcome)
    if o.kind in MOTION and (note["from"]!=note["to"] or note["location"]!=note["end_location"]):
        same=[x for x in r["recent"][-8:] if x["location"]==note["location"]==x["end_location"] and x["objective"]==key(o) and not x["verified"]]
        if len(same)>=3 and sum(x["from"]==note["from"] and x["to"]==note["to"] for x in same)>=2 and any(x["from"]==note["to"] and x["to"]==note["from"] for x in same):
            r["cooldowns"][key(o)]=clock(s)+45
            if r.get("active") and r["active"]["id"]==key(o):r["active"]["status"]="blocked"
            audit.emit("v2_route_loop",s,{"objective":key(o),"edge":[note["from"],note["to"]],"cooldown":45},action=o.id,outcome="deferred")
    p.dirty=True
    audit.emit("v2_skill_result",after,note,action=o.id,outcome="verified" if effect else outcome)
