"""V2.1 bounded work blocks. Live candidates are the only executable actions.
Strategic LLM chooses priorities, CPU schedules and verifies individual steps.
"""
from __future__ import annotations
import game_data,playbook,error_memory,coordination
import json,time,urllib.request
import audit,brain,cognitive,knowledge,life,strategy,mission_engine as v2,mission_runtime as mr
import release,npc_commitment as nc,mission_plan,progress_policy
import opportunity_policy

MOTION=v2.MOTION
PUBLIC={"Town","Forest","Mountain","Beach","BusStop","Backwoods","Railroad","Farm","Desert"}
BASE={"crops":90,"shopping":83,"income":78,"storage":72,"development":75,"clearing":67,"quests":76,"social":66,
    "fishing":64,"animals":85,"home":65,"exploration":45,"resources":45,"mining":40,"festival":95}
def predictive_completed(s,p,k):
    from predictive_schedule import completed
    completed(s,p,k)

def enabled(s):return release.enabled(s)
def group(o):return cognitive.group(o) or o.family
def clock(s):return knowledge.minutes(s["time"])
def ident(o):return o.objective or o.id
def state(s,p):
    r=p.data.setdefault("task_v21",{})
    if r.get("date")!=life.date_key(s):
        r.update(date=life.date_key(s),active=None,completed={},deferred={},recent=[],reviews=0,last_review=-999,
            order=[],reason="",misses={},last_choice=None,wait_at=None,festival=None,paused_blocks=[])
        p.dirty=True
    if s.get("nativeTaskVersion")==1:
        r.setdefault("paused_blocks",[])
    f=(s.get("daily") or {}).get("festival") or {}
    if f.get("known") is True and not r.get("festival"):
        r["festival"]={"id":f.get("id"),"host":f.get("host"),"start":f.get("start"),"end":f.get("end"),"status":"planned" if f.get("entrySupported") else "await_native_event_support"}
        audit.emit("festival_plan",s,r["festival"],action="festival",outcome=r["festival"]["status"])
        p.dirty=True
    return r
def npc_destination_ok(s,name,dest):
    if dest in PUBLIC:return True
    # A private interior is not assumed accessible merely because its NPC is there.
    if dest==s["location"]:return True
    if s["time"]<900 or s["time"]>=1700:return False
    doors=(s.get("daily") or {}).get("doors") or {}
    return isinstance(doors,dict) and any(str(k).endswith(":"+dest) and v is True for k,v in doors.items())
def npc_waypoint(s,g,p,xy,obj):
    """Use a fresh route prefix or real unexplored frontier toward a live NPC.
    This is not permission to walk through unknown tiles."""
    import agency,atlas,navengine
    from navigation import tile_of,DIRECTIONS
    start=tile_of(s)
    goals={(xy[0]+dx,xy[1]+dy) for dx,dy in DIRECTIONS}
    if start in goals:return None
    recent=[x for x in state(s,p)["recent"] if x["objective"]==obj and x["to"][0]==s["location"]]
    search=navengine.Search()
    for row in recent:
        q=tuple(row["to"][1:])
        if all(type(v) is int for v in q):
            search.visits[q]+=1
            if search.visits[q]>=2:search.frontiers.add(q)
    result=search.choose(navengine.view_from(s,p),g,start,goals,agency.route_edges(s)|atlas.failure_edges(s,p))
    if result and result[0]!=start:return result[0]
    return None
def review_due(s,p,raw):
    r=state(s,p)
    if cognitive.night_locked(s,p) or strategy.mission(p) or s["time"]>=2030 or s["energy"]<=18:return False
    if any(cognitive.night_option(o) and o.score>=95 for o in raw):return False
    if r["reviews"]>=5:return False
    if s.get("nativeTaskVersion")==1 and r["reviews"]>0 and mr.review_kind(s,p)!="recovery":
        return False # normal follow-up planning uses the speculative lane
    return bool(any(o.kind!="wait" for o in raw) and (r["reviews"]==0 or clock(s)-r["last_review"]>=150 or mr.review_kind(s,p)=="recovery" and clock(s)-r["last_review"]>=45))
def review(s,p,raw,request_model,refresh=None):
    r=state(s,p)
    d=cognitive.day(s,p)
    r["reviews"]+=1
    r["last_review"]=clock(s)
    p.dirty=True
    mode=mr.review_kind(s,p)
    if mode:mr.charge(s,p,mode)
    choices={}
    for o in raw:
        if o.kind!="wait" and group(o) in BASE:
            choices.setdefault(group(o),[])
            if len(choices[group(o)])<2:choices[group(o)].append({"objective":ident(o),"action":o.why[:110]})
    ids=list(choices)
    if not ids:return
    schema={"type":"object","properties":{"priorities":{"type":"array","items":{"type":"string","enum":ids},"maxItems":len(ids)},
        "reason":{"type":"string","maxLength":240}},"required":["priorities","reason"]}
    context={"date":r["date"],"time":s["time"],"location":s["location"],"energy":s["energy"],"gold":s["money"],
        "seeds":cognitive.usable_seed_count(s),"free_slots":cognitive.free_slots(s),"completed":r["completed"],"available":choices,
        "recent":r["recent"][-6:],"dependencies":strategy.dependencies(s,p),"festival":r.get("festival"),"reference":playbook.context("daily_plan",
        s,raw)[:8]}
    context["structured_data"]=game_data.context(s,raw)
    if s.get("coordinationVersion")==1:context["recent_failure_evidence"]=error_memory.lessons(p)
    spec=brain.select("cognitive_review")
    started=time.monotonic()
    err=None
    payload=spec.adapt({"model":spec.model,"stream":False,"format":schema,"options":{"temperature":.2,"num_predict":180},
        "messages":[{"role":"system","content":"Rank only the available family IDs in JSON priorities. Plan crop growth, income and development first in early game, then useful diverse activities, time windows, quests and relationships. Avoid repetitive clearing and idle. Never invent actions, recipes, targets or commands. CPU handles emergencies and completion. Give a short reason."},
        {"role":"user","content":json.dumps(context,ensure_ascii=False)}]})
    try:
        req=urllib.request.Request("http://127.0.0.1:11434/api/chat",data=json.dumps(payload).encode(),headers={"Content-Type":"application/json"})
        ans=json.loads(request_model(req)["message"]["content"])
        if not isinstance(ans,dict) or not isinstance(ans.get("priorities"),list):raise ValueError("missing priorities")
        order=list(dict.fromkeys(x for x in ans["priorities"] if isinstance(x,str) and x in ids))
        if not order:raise ValueError("no eligible priority")
        reason=str(ans.get("reason",""))[:240]
        if refresh:
            latest=refresh()
            if life.date_key(latest)!=life.date_key(s) or latest.get("location")!=s["location"] or latest.get("session")!=s.get("session") or not latest.get("ready"):
                raise ValueError("live context changed")
        r["order"]=order
        r["reason"]=reason
    except (OSError,ValueError,TypeError,KeyError) as e:
        err=str(e)[:180]
        reason="CPU fallback or retained priorities"
    order=r["order"]+[g for g in cognitive.DEFAULT if g not in r["order"]]
    d["plan"]={"order":order,"goal":"Complete live tasks, then select useful alternatives","reason":reason,"tomorrow":"Review missing prerequisites and income",
        "clear_budget":8,"plant_target":8,"source":"ollama" if not err else "cpu"}
    d["reviews"]=r["reviews"]
    d["last_review"]=r["last_review"]
    if mode:mr.reviewed(s,p,mode,not err)
    p.dirty=True
    audit.emit("cognitive_review",s,{"source":d["plan"]["source"],"review_class":mode or "task_v21","model":spec.model,
        "error":err,"latency_s":round(time.monotonic()-started,3),"plan":d["plan"],"context":context},action="planning",
        outcome="fallback" if err else "planned")
def clear_due(s,p):
    r=state(s,p)
    d=strategy.day_state(s,p)
    now=clock(s)
    for k,t in list(r["deferred"].items()):
        # A limited later retry for moving NPCs. Seed/shop limits are separate.
        if now>=t and k.startswith("social:") and r["misses"].get(k,0)<2:
            d["deferred"].pop(k,None)
            r["deferred"].pop(k,None)
            p.dirty=True
def pick(s,p,raw,permitted):
    r=state(s,p)
    now=clock(s)
    clear_due(s,p)
    pool=cognitive.allowed_options(s,p,raw)
    if progress_policy.enabled(s):
        ids={o.id for o in pool}
        pool=[o for o in permitted if o.id in ids]
    mr.candidates(s,p,pool,permitted)
    idle=next((o for o in pool if o.kind=="wait"),None)
    if not pool:return idle
    nights=[o for o in pool if cognitive.night_option(o)]
    if cognitive.night_locked(s,p) or nights and (s["time"]>=2200 or max(o.score for o in nights)>=95 or all(o.kind=="wait" or cognitive.night_option(o) for o in pool)):
        return max(nights,key=lambda o:o.score) if nights else idle
    # Respect persistent per-target anti-loop cooldown, native prerequisite and farm-first guards.
    v=v2.state(s,p)
    allowed_ids={o.id for o in permitted}
    usable=[o for o in pool if o.kind!="wait" and now>=max(r["deferred"].get(ident(o),-1),-1 if progress_policy.enabled(s) else v["cooldowns"].get(ident(o),-1))]
    if s.get("coordinationVersion")==1:
        usable=[o for o in usable if o.id in allowed_ids]
    urgent=[o for o in usable if o.kind=="eat" and s["energy"]<=18 or o.kind=="refill_water" or o.kind=="loot" or o.objective in ("mail",
        "starter_parcel") or o.family=="crops" and o.kind=="farm" and o.data.get("dry_or_ripe",0)>0]
    food=[o for o in urgent if o.kind=="eat"]
    if food:return max(food,key=lambda o:o.score)
    m=strategy.mission(p)
    capacity=[o for o in usable if cognitive.capacity_task(o)]
    if progress_policy.enabled(s) and cognitive.needs_capacity(s,p) and capacity:
        return max(capacity,key=lambda o:o.score)
    if progress_policy.enabled(s):
        detour=opportunity_policy.pick(s,p,usable,m)
        if detour is not None:
            audit.emit("nearby_opportunity",s,{"objective":ident(detour),
                "resume":m.get("objective") if m else (r.get("active") or {}).get("id"),
                "scope":"admitted local action within five tiles"},action=detour.id,outcome="selected")
            return detour
    if m and nc.active(m):
        same=[o for o in usable if strategy.matches(m,o)]
        # Live map may change while the same NPC walks through an exit.
        # Block stale travel, not the NPC identity.
        same=[o for o in same if o.kind!="travel" or o.data.get("goal")==m["destination"] and nc.route_ready(s,m)]
        if same:
            nc.reset_missing(s,p,m)
            return max(same,key=lambda o:(o.kind not in MOTION,o.score))
        if nc.missing_expired(s,p,m,"No fresh eligible route or interaction for committed NPC"):
            strategy.end(s,p,"NPC continuation absent after bounded fresh-observation grace",False,False)
            # Do not reselect the just-deferred NPC from the old raw list.
            usable=[o for o in usable if not strategy.matches(m,o)]
            allowed_ids.discard(m.get("last_step"))
            urgent=[o for o in urgent if not strategy.matches(m,o)]
        else:
            # Only real necessary capacity/recovery work can interrupt a
            # held NPC. No switching to another relationship target.
            deps=[o for o in usable if cognitive.capacity_task(o) and cognitive.needs_capacity(s,p)]
            if deps:return max(deps,key=lambda o:o.score)
            return idle
        m=None
    if m:
        same=[o for o in usable if strategy.matches(m,o)]
        if same:
            m["missing"]=0
            return max(same,key=lambda o:(o.kind not in MOTION,o.score))
        # Stay in the current town and try other live work if the original
        # target is inaccessible. Do not force a farm return.
        if m.get("missing_at")!=now:
            m["missing_at"]=now
            m["missing"]=m.get("missing",0)+1
            p.dirty=True
        if m.get("missing",0)>=2:
            k=m["id"]
            r["misses"][k]=r["misses"].get(k,0)+1
            r["deferred"][k]=now+45
            strategy.end(s,p,"No currently eligible continuation; retain task for later live review",False,False)
        else:
            deps=[o for o in usable if cognitive.capacity_task(o) or o.kind=="eat"]
            return max(deps,key=lambda o:o.score) if deps else idle
    if urgent:return max(urgent,key=lambda o:o.score)
    capacity=[o for o in usable if cognitive.capacity_task(o)]
    if cognitive.needs_capacity(s,p) and capacity:return max(capacity,key=lambda o:o.score)
    planting=[o for o in usable if o.objective=="crops:plant" and o.kind in ("farm","plan_bed","approach","travel") and s["time"]<1730]
    if planting and cognitive.usable_seed_count(s)>0:return max(planting,key=lambda o:o.score)
    if progress_policy.enabled(s):
        plan=mission_plan.select(s,p,usable)
        if plan:return plan
    a=r.get("active")
    if a and a.get("status")=="running" and now-a["since"]<80 and a.get("effects",0)<(6 if a["family"]=="clearing" else 3):
        same=[o for o in usable if ident(o)==a["id"] and o.kind!="wait"]
        if same:return max(same,key=lambda o:(o.kind not in MOTION,o.score))
    if s.get("nativeTaskVersion")==1:
        for paused in reversed(r.get("paused_blocks",[])):
            if now-paused["since"]>120:continue
            same=[o for o in usable if ident(o)==paused["id"] and o.id in allowed_ids]
            if same:return max(same,key=lambda o:(o.kind not in MOTION,o.score))
    if not usable:
        if progress_policy.enabled(s) and r.get("active") and r["active"].get("status")=="running":
            r["active"]["status"]="paused"
        r["reason"]="No admitted live objective; wait for state change"
        if r["wait_at"]!=now:
            audit.emit("task_wait",s,{"reason":r["reason"],"deferred":r["deferred"]})
            r["wait_at"]=now
        return idle
    def score(o):
        g=group(o)
        n=r["completed"].get(g,0)
        rank=r["order"].index(g) if g in r["order"] else 12
        benefit=BASE.get(g,40)+max(0,12-rank)*1.7+min(110,max(0,o.score))*.18-min(42,n*(6 if g=="clearing" else 4))
        if o.objective.startswith("craft_useful:") or o.data.get("name") in ("machine_load","machine_collect"):benefit+=18
        if g=="shopping" and o.objective=="seed_shop" and 1100<=s["time"]<1530:benefit+=28
        if o.kind=="travel":benefit-=7+3*max(0,len(o.data.get("route",[]))-2)
        if o.kind in MOTION:benefit-=5
        if o.id not in allowed_ids:benefit-=25
        if g=="clearing" and n>=6 and any(group(x) not in ("clearing","exploration") for x in usable):benefit-=20
        if s["location"] not in strategy.HOME and g in ("social","quests","fishing") and o.kind!="travel":benefit+=15
        if o.family=="clearing" and o.objective=="farm_foundation" and s["location"] not in strategy.HOME:benefit-=20
        if s.get("nativeTaskVersion")==1:
            import predictive_schedule
            benefit+=predictive_schedule.priority(s,p,o)
        resumed=mr.state(s,p)["tasks"].get(ident(o),{})
        if resumed.get("status")=="paused" and not resumed.get("batch_done"):benefit+=9
        return benefit
    # Never reward repeated unverified movement just because it has a high base score.
    candidates=[o for o in usable if o.id in allowed_ids]
    # Safe spill only for actual local verified actions, not rejected movement.
    if not candidates and s.get("coordinationVersion")!=1:candidates=[o for o in usable if o.kind not in MOTION and o.kind not in ("building_plan",
        ) and ident(o) not in {x["objective"] for x in r["recent"][-6:] if x["outcome"] in v2.BAD}]
    if not candidates:
        r["reason"]="All live routes filtered; reobserve from current position"
        return idle
    recent=p.data.get("coordination_v23",{}).get("recent",[])
    recovery=coordination.opportunity(s,p,candidates) if sum(x["objective"]=="wait" for x in recent[-3:])>=2 else None
    if recovery is not None:
        audit.emit("idle_recovery",s,{"objective":ident(recovery),"reason":"Verified local opportunity after repeated waits"},action=recovery.id,outcome="selected")
        return recovery
    choice=max(candidates,key=lambda o:(score(o),o.id))
    r["reason"]="Highest feasible priority after progress, time-window, route and diversity weighting"
    return choice
def begin(s,p,o):
    if not enabled(s):return
    r=state(s,p)
    if o.kind=="wait":return
    if progress_policy.enabled(s):
        opportunity_policy.commit(s,p,o)
        mission_plan.begin(s,p,o)
    a=r.get("active")
    if not a or a["id"]!=ident(o) or a.get("status")!="running":
        if s.get("nativeTaskVersion")==1:
            paused=r.setdefault("paused_blocks",[])
            if a and a.get("status")=="running" and a["family"] not in ("rest","social"):
                paused[:]=[v for v in paused if v["id"]!=a["id"]]
                paused.append(dict(a))
                paused[:]=paused[-8:]
                audit.emit("task_block_pause",s,dict(a),action=a["id"],outcome="paused")
            resume=next((v for v in paused if v["id"]==ident(o) and clock(s)-v["since"]<=120),None)
            if resume:
                paused.remove(resume)
                r["active"]={**resume,"status":"running"}
                audit.emit("task_block_resume",s,r["active"],action=o.id,outcome="resumed")
                p.dirty=True
                return
        r["active"]={"id":ident(o),"family":group(o),"since":clock(s),"effects":0,"status":"running","authority":"task_director"}
        audit.emit("task_block_start",s,{**r["active"],"reason":r["reason"]},action=o.id)
    p.dirty=True
def record(s,a,p,o,outcome,meta):
    if not enabled(s):return
    r=state(s,p)
    g=group(o)
    k=ident(o)
    effect=mr.actual_effect(s,a,o,outcome,meta)
    if progress_policy.enabled(s):mission_plan.record(s,a,p,o,outcome,effect)
    note={"objective":k,"family":g,"time":s["time"],"outcome":outcome,"verified":effect,"from":[s["location"],s.get("tileX"),s.get("tileY")],"to":[a["location"],a.get("tileX"),a.get("tileY")]}
    r["recent"].append(note)
    r["recent"]=r["recent"][-16:]
    active=r.get("active")
    if s.get("nativeTaskVersion")==1 and active and active["id"]==k and g not in ("rest","social"):
        progress=effect or s.get("coordinationVersion")==1 and o.kind in MOTION and outcome=="confirmed" and note["from"]!=note["to"]
        active["no_effect"]=0 if progress else active.get("no_effect",0)+1
        if active["no_effect"]>=(6 if s.get("coordinationVersion")==1 else 14) and not strategy.mission(p) and not (progress_policy.enabled(s) and k.startswith("sector:")):
            active["status"]="blocked"
            r["deferred"][k]=clock(a)+40
            audit.emit("task_stall_checkpoint",a,{"objective":k,"phases":active["no_effect"]},action=o.id,outcome="deferred")
    if effect:
        r["completed"][g]=r["completed"].get(g,0)+1
        if active and active["id"]==k:
            active["effects"]+=1
            if active["effects"]>=(6 if g=="clearing" else 3):
                active["status"]="batch_done"
                audit.emit("task_block_end",a,active,action=o.id,outcome="batch_done")
                if s.get("nativeTaskVersion")==1:predictive_completed(s,p,k)
    elif o.kind in MOTION and not progress_policy.enabled(s):
        recent=[x for x in r["recent"][-6:] if x["objective"]==k and not x["verified"]]
        if len(recent)>=3 and note["from"]!=note["to"] and sum(x["to"]==note["to"] for x in recent)>=2 and any(x["from"]==note["to"] and x["to"]==note["from"] for x in recent):
            r["deferred"][k]=clock(s)+45
            if active and active["id"]==k:active["status"]="blocked"
            audit.emit("task_route_loop",a,note,action=k,outcome="cooldown")
    p.dirty=True
