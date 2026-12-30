"""Strategic state machine: persistent missions, explicit dependencies and
a bounded optional daily LLM plan. All input still uses current live options."""
from __future__ import annotations
import json,urllib.request
import agent,audit,brain,knowledge,life,daily,farmfirst,sectors,homestead,manager as manager,agency,playbook
from navigation import Grid,tile_of,manhattan,DIRECTIONS
import atlas,navengine
import career
import inventory_brain
import journey
import mission_runtime
import npc_commitment
import release

HOME={"Farm","FarmHouse"}
MISSION_FAMILIES={"shopping","quests","social","income","development","fishing","animals","home","crops","clearing"}
OPTIONAL_FAMILIES={"quests","social","fishing","exploration","development","animals"}
ACTIVE_STATUS={"active","paused"}
BUDGET_TARGET={1:2000,2:5000,3:10000,4:25000} # planning targets, never transaction quotes
def enabled(s):return s.get("strategyVersion")==1
def root(p):return p.data.setdefault("strategy",{"mission":None,"history":[],"plan":{},"day":{},"services":{}})
def day_state(s,p):
    r=root(p)
    date=life.date_key(s)
    if r.get("day",{}).get("date")!=date:
        r["day"]={"date":date,"outings":0,"deferred":{},"seed_trip_attempts":0,"mission_steps":0}
        p.dirty=True
    return r["day"]

def mission(p):
    if not p:return None
    r=root(p).get("mission")
    return r if isinstance(r,dict) and r.get("status") in ACTIVE_STATUS else None

def seed_count(s):
    # Scoped import: avoids an existing dependency cycle.
    import cognitive
    if s.get("cognitiveVersion")==1:return cognitive.usable_seed_count(s)
    # Full bag count, not merely the visible toolbar. The shop still validates
    # actual seed season/growth on each offer before spending.
    inv=s.get("inventory",[])
    if inv and all(isinstance(i,dict) and "kind" in i for i in inv):
        return sum(i.get("count",0) for i in inv if i.get("kind")=="seed")
    return sum(i.get("count",0) for i in s.get("toolbar",[]) if i and i.get("kind")=="seed")

def vacant_beds(s,p):
    beds,_=homestead.plot_sets(p)
    from farming import plots_from
    try:plots=plots_from(s) if s["location"]=="Farm" else {}
    except (ValueError,KeyError,TypeError):plots={}
    remembered=p.data.get("crops",{})
    return sum(1 for q in beds if (plots.get(q,{}).get("kind") in ("diggable","tilled") or
               q not in plots and f"{q[0]},{q[1]}" not in remembered))

def target_seeds(s,p):
    # Twelve per normal purchase trip, only expand with observed bed capacity.
    # Reserve a small initial batch even before the first plan exists.
    # Scoped import: avoids an existing dependency cycle.
    import cognitive
    target=cognitive.day(s,p).get("plan",{}).get("plant_target",8) if s.get("cognitiveVersion")==1 else 12
    return max(4,min(target,vacant_beds(s,p) or 4))

def seed_needed(s,p):
    beds,_=homestead.plot_sets(p)
    if beds and vacant_beds(s,p)==0:return False
    if s.get("coordinationVersion")==1 and beds:
        target=min(target_seeds(s,p),vacant_beds(s,p))
        stock=seed_count(s)
        return (s["season"]!="winter" and s["day"]<=24 and stock<target and (stock<=2 or stock*2<target)
                and s["money"]>homestead.cash_reserve(s) and not day_state(s,p)["deferred"].get("seed_shop"))
    return (s["season"]!="winter" and s["day"]<=24 and seed_count(s)<target_seeds(s,p)
            and s["money"]>homestead.cash_reserve(s) and not manager.select_seed(s)
            and (s.get("cognitiveVersion")!=1 or seed_count(s)==0)
            and not day_state(s,p)["deferred"].get("seed_shop"))

def upgrade_plan(s,p):
    need=sectors.upgrade_needs(s,p)
    tools={i.get("toolType"):i for i in s.get("toolbar",[]) if i and i.get("toolType") in ("Axe","Pickaxe","WateringCan","Hoe")}
    for t,i in tools.items():
        # Even if all nearby obstacles are small, prioritize basic equipment
        # only after the farm foundation is established.
        if farmfirst.stage(s,p)!="early" and (i.get("upgradeLevel") or 0)==0 and t in ("Axe","Pickaxe"):
            need.setdefault(t,{"level":1,"tiles":0,"sectors":[]})
    if not need:return {}
    t,why=max(need.items(),key=lambda r:(r[1]["tiles"],r[0]=="Axe"))
    i=tools.get(t)
    current=(i.get("upgradeLevel") or 0) if i else None
    next_tier=min(4,current+1) if current is not None and current<4 else None
    if next_tier is None:return {"tool":t,"required_level":why["level"],"state":"verify_tool_in_bag"}
    bar={1:"(O)334",2:"(O)335",3:"(O)336",4:"(O)337"}[next_tier]
    ore={1:"(O)378",2:"(O)380",3:"(O)384",4:"(O)386"}[next_tier]
    bars=life.count_item(s,bar)
    price=BUDGET_TARGET[next_tier]
    return {"tool":t,"current_level":current,"next_level":next_tier,"required_level":why["level"],"blocked_tiles":why["tiles"],
            "savings_target_estimate":price,"gold_shortfall":max(0,price-s["money"]),
            "estimated_bar_target":5,"bar_id":bar,"bars_in_bag":bars,"bar_shortfall":max(0,5-bars),
            "ore_id":ore,"ore_in_bag":life.count_item(s,ore),"sectors":why["sectors"],
            "state":"earn_gold" if s["money"]<price else "collect_materials" if bars<5 else "quote_needed",
            "execution":"planning_only: no verified native tool-upgrade transaction in this bridge; never spend a guessed price"}

def dependencies(s,p):
    k,row=sectors.active(p)
    u=upgrade_plan(s,p)
    crops=len(p.data.get("crops",{}))
    vac=vacant_beds(s,p)
    seed=seed_count(s)
    chain=[
       {"id":"care_crops","requires":[],"state":"ready_if_live","purpose":"Water, harvest and protect existing investments"},
       {"id":"clear_sector","requires":[],"state":"active" if k else "survey","sector":k,"bounds":row.get("bounds") if row else None},
       {"id":"prepare_beds","requires":["clear_sector"],"state":"ready_if_live","vacant":vac},
       {"id":"buy_seed","requires":["prepare_beds","cash_available","shop_open"],"state":"needed" if seed_needed(s,p) else "not_needed_now","target":target_seeds(s,p)},
       {"id":"plant","requires":["prepare_beds","season_safe_seed","water","energy"],"state":"ready_if_live" if seed else "blocked_seed"},
       {"id":"harvest","requires":["plant","growth_days","water"],"state":"wait_for_crop_maturity"},
       {"id":"ship","requires":["harvest_or_surplus"],"state":"ready_if_live"},
       {"id":"collect_revenue","requires":["ship","verified_next_day_save"],"state":"overnight"},
       {"id":"save_for_upgrade","requires":["collect_revenue"],"state":u.get("state","no_upgrade_needed")},
       {"id":"upgrade_materials","requires":["eligible_material_source","farm_stage"],"state":"needed" if u.get("bar_shortfall",0) else "not_needed_now"},
       {"id":"upgrade_quote","requires":["save_for_upgrade","upgrade_materials","verified_native_offer"],"state":"planning_only" if u else "not_needed_now"}
    ]
    remaining=28-s["day"]
    roadmap=[{"horizon":"today","goals":["care_crops","clear_sector","prepare_beds","buy_seed","plant","ship"]},
             {"horizon":"next 2-7 game days (adjust to season)","goals":["care_crops","harvest","ship","collect_revenue","save_for_upgrade"]},
             {"horizon":"after foundation + resources","goals":["upgrade_materials","upgrade_quote"]}]
    return {"chain":chain,"roadmap":roadmap,"upgrade":u,"gold":s["money"],"seed_count":seed,"crops_remembered":crops,"vacant_beds":vac,
            "season_days_left":remaining,"stage":farmfirst.stage(s,p),"weather":daily.weather(s)}

def plan_day(s,p,request_model=None):
    """Strategist ranks only optional work. Strict CPU dependencies and live
    checks cannot be overridden. Store before next movement; one call/day."""
    r=root(p)
    day=day_state(s,p)
    date=day["date"]
    if r.get("plan",{}).get("date")==date:return r["plan"]
    dep=dependencies(s,p)
    choices=["farm_sector","crop_growth","cash_flow","upgrade_materials","community","fishing","relationships"]
    default=["farm_sector","crop_growth","cash_flow","upgrade_materials","community","fishing","relationships"]
    plan={"date":date,"order":default,"reason":"CPU dependency fallback: protect crops, clear one sector, reinvest, reserve upgrades","source":"cpu",
          "horizon_days":min(7,max(1,28-s["day"])),"dependencies":dep}
    r["plan"]=plan
    p.dirty=True
    p.flush(s)
    if request_model is not None:
        # No raw player strings are instructions. Model is a strategist only;
        # no coordinates, input, code, price quotes or tool calls accepted.
        schema={"type":"object","properties":{"order":{"type":"array","items":{"type":"string","enum":choices},"minItems":3,"maxItems":7,"uniqueItems":True},
                "reason":{"type":"string","maxLength":360},"tomorrow":{"type":"string","maxLength":220}},"required":["order","reason","tomorrow"],"additionalProperties":False}
        spec=brain.select("daily_plan")
        payload=spec.adapt({"model":spec.model,"stream":False,"format":schema,"options":{"temperature":.25,"num_predict":260},"messages":[
           {"role":"system","content":"Plan over the next several in-game days. Rank ONLY the allowed strategies based on actual deficits, remaining season, blocked farm sectors, cash/material savings and prior mission. Explain concise economic dependencies and next-day objective. Never override early-game mine gate, active missions, native safety, or spend estimates. No action commands or invented game facts."},
                          {"role":"user","content":json.dumps({"available":choices,"resources_and_dependencies":dep,"mission":mission(p),
               "previous_days":p.data.get("daily",[])[-3:],"sector_history":sectors.state(p).get("history",[])[-5:],
               "actual_quests":[{k:v.get(k) for k in ("id","title","objective","completed","daysLeft")} for v in life.rows(s.get("world") or {},"quests")][:12],
               "learned_reference_advice":playbook.context("daily_plan",s)},ensure_ascii=False)}]})
        try:
            req=urllib.request.Request("http://127.0.0.1:11434/api/chat",data=json.dumps(payload).encode(),headers={"Content-Type":"application/json"})
            reply=json.loads(request_model(req)["message"]["content"])
            order=reply["order"]
            if not isinstance(order,list) or not 3<=len(order)<=7 or any(x not in choices for x in order) or len(set(order))!=len(order) or not isinstance(reply["reason"],
                str) or not isinstance(reply["tomorrow"],str):raise ValueError("Invalid strategy")
            plan.update(order=order+[x for x in default if x not in order],reason=reply["reason"][:360],tomorrow=reply["tomorrow"][:220],source="ollama_strategist")
        except (ValueError,KeyError,TypeError,OSError):pass
    p.dirty=True
    p.flush(s)
    audit.emit("strategy_plan",s,plan,full=True,action="planning",outcome="planned")
    print("STRATEGY:",plan["source"],"|",plan["order"],"|",plan["reason"],flush=True)
    if dep["upgrade"]:print("UPGRADE TARGET:",dep["upgrade"],flush=True)
    return plan

def refresh_dependencies(s,p):
    plan=root(p).get("plan",{})
    if plan.get("date")!=life.date_key(s):return
    now=knowledge.minutes(s["time"])
    if plan.get("refresh_min")==now:return
    dep=dependencies(s,p)
    old=plan.get("dependencies",{}).get("upgrade",{})
    new=dep["upgrade"]
    if old.get("state")!=new.get("state") or old.get("tool")!=new.get("tool"):
        audit.emit("upgrade_goal",s,new,action="planning",outcome="updated")
    plan.update(dependencies=dep,refresh_min=now)
    p.dirty=True

def commit_npc(s,p,o):
    """Latch an NPC as intent even if its next fresh coordinate invalidates
    the selected move. No native input/transaction is authorized here."""
    import npc_commitment as nc,release
    if not release.enabled(s) or not p or not nc.is_option(o) or mission(p):return
    d=day_state(s,p)
    if o.objective in d["deferred"]:return
    dest=o.data.get("goal") if o.kind=="travel" else s["location"]
    if not isinstance(dest,str) or not dest:return
    m={"id":o.objective,"objective":o.objective,"family":"social","destination":dest,"status":"active",
       "date":d["date"],"started":s["time"],"failures":0,"surveys":0,"retargets":0,"last_step":o.id,"arrival_only":False}
    nc.ensure(s,m)
    if s["location"] in HOME and dest not in HOME:d["outings"]+=1
    root(p)["mission"]=m
    p.dirty=True
    p.flush(s)
    audit.emit("npc_lock_start",s,{"npc":nc.name(m),"destination":dest,"objective":m["id"],"max_game_minutes":nc.MAX_GAME_MIN},action=o.id,outcome="locked")
    audit.emit("mission_start",s,dict(m),action=o.id,outcome="started")
    print("NPC LOCK:",nc.name(m),"->",dest,flush=True)

def begin(s,p,o):
    """Call once immediately before any selected live input. Persist intent,
    not the command. Resumed phases generate new guarded inputs."""
    commit_npc(s,p,o)
    m=mission(p)
    d=day_state(s,p)
    if m:
        if matches(m,o) and m.get("status")=="paused":
            m["status"]="active"
            audit.emit("mission_resume",s,dict(m),action=o.id,outcome="resumed")
        if matches(m,o):
            m["last_step"]=o.id
            p.dirty=True
            p.flush(s)
        return
    # Local tool work belongs to sector/crop tasks, not a new long trip.
    if o.kind!="travel" and o.objective!="seed_shop":return
    if o.family not in MISSION_FAMILIES or o.data.get("goal")=="FarmHouse" and o.objective=="night":return
    if o.objective=="seed_shop":
        if d["deferred"].get("seed_shop"):return
        m={"id":"seed_shop","objective":"seed_shop","family":"shopping","destination":"SeedShop","status":"active",
           "date":d["date"],"started":s["time"],"baseline":seed_count(s),"target":target_seeds(s,p),"failures":0,"surveys":0,"closed":False,"last_step":o.id,
           "start_gold":s["money"],"budget":min(max(0,s["money"]-homestead.cash_reserve(s)),max(80,s["money"]//3))}
        d["seed_trip_attempts"]+=1
    else:
        dest=o.data.get("goal")
        if not dest:return
        m={"id":o.objective or o.id,"objective":o.objective,"family":o.family,"destination":dest,"status":"active","date":d["date"],
           "started":s["time"],"failures":0,"surveys":0,"retargets":0,"last_step":o.id}
        # Return to farm/home means reach location; the farm sector is a
        # separate persistent goal, not an endless fixed travel objective.
        m["arrival_only"]=dest in HOME or o.family=="exploration"
    if s["location"] in HOME and m["destination"] not in HOME:d["outings"]+=1
    root(p)["mission"]=m
    p.dirty=True
    p.flush(s)
    audit.emit("mission_start",s,dict(m),action=o.id,outcome="started")
    print("MISSION START:",m["id"],"->",m["destination"],flush=True)

def matches(m,o):
    return bool(m and (o.objective==m["objective"] or m["id"]=="seed_shop" and o.data.get("name")=="service" and o.objective=="seed_shop"))

def pause(s,p,reason):
    m=mission(p)
    if not m:return
    if m.get("status")!="paused" or m.get("pause_reason")!=str(reason):
        m.update(status="paused",pause_reason=str(reason)[:160])
        p.dirty=True
        p.flush(s)
        audit.emit("mission_pause",s,dict(m),action=m["id"],outcome="paused")

def end(s,p,reason,success=False,return_home=False):
    # Scoped import: avoids an existing dependency cycle.
    import task_director
    r=root(p)
    m=mission(p)
    if not m:return
    if release.enabled(s) and npc_commitment.active(m):
        npc_commitment.finish(s,p,m,reason,success)
        if not success:
            r0=task_director.state(s,p)
            r0["misses"][m["id"]]=r0["misses"].get(m["id"],0)+1
            r0["deferred"][m["id"]]=knowledge.minutes(s["time"])+45
    d=day_state(s,p)
    m.update(status="completed" if success else "deferred",reason=reason,ended=s["time"])
    r["history"].append(dict(m))
    r["history"]=r["history"][-50:]
    if not success:d["deferred"][m["id"]]=reason
    audit.emit("mission_end",s,dict(m),action=m["id"],outcome=m["status"])
    print("MISSION",m["status"].upper()+":",m["id"],"|",reason,flush=True)
    r["mission"]=None
    if return_home and s["location"] not in HOME and s.get("missionVersion") and m["id"]=="seed_shop" and success and s["time"]<1450 and not mission_runtime.state(s,p).get("board_checked"):
        r["mission"]={"id":"quest_board","objective":"quest_board","family":"quests","destination":"Town","date":d["date"],
            "status":"active","started":s["time"],"failures":0,"surveys":0,"last_step":"shopping completed"}
        audit.emit("mission_start",s,dict(r["mission"]),action="quest_board",outcome="chained_errand")
    elif return_home and s["location"] not in HOME and not (release.enabled(s) and m.get("family") in ("social","quests","fishing")):
        r["mission"]={"id":"farm_return","objective":"strategic_return","family":"clearing","destination":"Farm","status":"active",
                      "date":d["date"],"started":s["time"],"failures":0,"surveys":0,"arrival_only":True}
        audit.emit("mission_start",s,dict(r["mission"]),action="return",outcome="started")
    p.dirty=True
    p.flush(s)

def shop_closed(s,p,reason):
    m=mission(p)
    if m and m["id"]=="seed_shop":
        m["closed"]=True
        m["shop_result"]=reason
        p.dirty=True
        p.flush(s)

def observe(s,p):
    # Scoped import: avoids an existing dependency cycle.
    import cognitive
    import task_director
    if not enabled(s) or not p:return
    d=day_state(s,p)
    r=root(p)
    for v in life.rows(s.get("world") or {},"services"):
        if v.get("kind") and type(v.get("x")) is int and type(v.get("y")) is int:
            r["services"][s["location"]+":"+v["kind"]]=[v["x"],v["y"]]
            p.dirty=True
    if s.get("cognitiveVersion")==1 and cognitive.night_locked(s,p):return
    m=mission(p)
    # A previous uncertain portal may complete after the mission was deferred.
    # Adopt once, only from same-day evidence of the actual shop.
    if s["location"]=="SeedShop" and s["time"]<1700 and (not m or m["id"]=="farm_return"):
        prior=next((v for v in reversed(r["history"]) if v.get("id")=="seed_shop" and v.get("date")==d["date"]),None)
        if prior and prior.get("status")=="deferred" and not prior.get("closed") and not prior.get("late_adopted") and seed_count(s)<prior.get("target",0):
            prior["late_adopted"]=True
            m={**prior,"status":"active","failures":0,"surveys":0,"missing":0,"late_adopted":True}
            d["deferred"].pop("seed_shop",None)
            r["mission"]=m
            p.dirty=True
            p.flush(s)
            audit.emit("mission_resume",s,dict(m),action="seed_shop",outcome="late_arrival")
    if not m:return
    # New day: resume a safe pending goal if feasible, but treat yesterday's
    # seed purchase baseline as historical, not an authorization.
    if m["date"]!=d["date"]:
        if m["id"]=="seed_shop":
            if seed_count(s)>=m["target"]:
                end(s,p,"Seed target observed after new day",True)
                return
            m.update(date=d["date"],baseline=seed_count(s),closed=False,failures=0,surveys=0,started=s["time"],
                start_gold=s["money"],budget=min(max(0,s["money"]-homestead.cash_reserve(s)),max(80,s["money"]//3)))
        elif m["id"]=="farm_return" or m.get("arrival_only"):
            m.update(date=d["date"],started=s["time"],failures=0)
        else:
            end(s,p,"Day changed; re-evaluate today's quest or NPC location")
            return
    if s["location"] not in HOME:m["departed"]=True
    npc=None
    if m.get("family")=="social" and m["objective"].startswith("social:"):
        npc=m["objective"].split(":",1)[1]
    elif m.get("family")=="quests" and m["objective"].startswith("quest:"):
        qid=m["objective"].split(":",1)[1]
        q=next((v for v in life.rows(s.get("world") or {},"quests") if v.get("id")==qid),None)
        if q and q.get("completed") is True:
            end(s,p,"Quest completion verified",True,True)
            return
        if q:npc=q.get("target")
    if npc and release.enabled(s) and npc_commitment.active(m):
        import npc_commitment as nc
        lock=nc.ensure(s,m)
        if not lock.get("talked_before") and life.relation(s,npc).get("talked") is True:
            d.setdefault("talk_observed",[]).append(npc)
            end(s,p,"Actual NPC conversation flag observed",True,False)
            return
        dest=nc.location(s,npc)
        if dest and journey.allowed_location(dest) and task_director.npc_destination_ok(s,npc,dest):
            nc.retarget(s,p,m,dest)
        if nc.exhausted(s,m):
            end(s,p,"NPC pursuit exceeded bounded game-time or movement budget",False,False)
            return
        if m.get("status")=="paused" and s.get("ready"):
            m["status"]="active"
            p.dirty=True
            audit.emit("mission_resume",s,dict(m),action=m["id"],outcome="resumed")
        return
    if npc:
        dest=next((v.get("location") for v in life.rows(s.get("world") or {},"npcDirectory") if v.get("id")==npc),None)
        if dest and dest!=m["destination"] and journey.allowed_location(dest) and (not release.enabled(s) or task_director.npc_destination_ok(s,npc,dest)):
            if m.get("retargets",0)>=2:
                end(s,p,"Moving NPC changed location repeatedly; defer to a later visit",False,True)
                return
            m["retargets"]=m.get("retargets",0)+1
            m["destination"]=dest
            p.dirty=True
            audit.emit("mission_resume",s,{**m,"reason":"actual NPC location changed"},action=m["id"],outcome="retargeted")
    if m.get("arrival_only") and s["location"]==m["destination"]:
        end(s,p,"Actual destination observed",True)
        return
    if m["id"]=="seed_shop":
        n=seed_count(s)
        m["observed_seeds"]=n
        if n>=m["target"]:
            end(s,p,"Seed target verified in inventory",True,True)
            return
        if m.get("closed"):
            acquired=n>m["baseline"]
            end(s,p,"Shop closed: "+str(m.get("shop_result") or "no further eligible offer"),acquired,True)
            return
        if s["season"]=="winter" or s["day"]>24 or s["time"]>=1700:
            end(s,p,"Season or shop window expired; replan without buying",False,True)
            return
    if m.get("failures",0)>=3:
        end(s,p,"Three verified planning/input failures, not an interruption",False,m["destination"] not in HOME)
        return
    if m["id"]!="seed_shop" and not m.get("arrival_only") and knowledge.minutes(s["time"])-knowledge.minutes(m["started"])>=120:
        end(s,p,"Mission exceeded two in-game hours; defer rather than chase",False,True)
        return
    if m.get("status")=="paused" and s.get("ready"):
        # No completion implied; next action revalidates mission intent.
        m["status"]="active"
        p.dirty=True
        audit.emit("mission_resume",s,dict(m),action=m["id"],outcome="resumed")

def record(s,after,p,o,outcome,meta=None):
    m=mission(p)
    if not m or not matches(m,o):return
    if (meta or {}).get("failed_portal"):
        pause(after,p,"Distinct live portal must be revalidated")
        return
    if release.enabled(s) and npc_commitment.active(m):
        npc_commitment.record(s,after,p,m,o,outcome)
        if o.kind=="life" and o.data.get("name") in ("talk","gift","romance") and outcome=="confirmed":
            if o.data.get("npc")==npc_commitment.name(m):
                if o.data.get("name")=="talk":
                    d=day_state(s,p)
                    seen=d.setdefault("talk_observed",[])
                    if o.data["npc"] not in seen:seen.append(o.data["npc"])
                end(after,p,"Verified interaction with committed NPC",True,False)
                return
        # Native/route failures are recorded by the other guards. The NPC
        # controller owns when a missing continuation can release this lock.
        if outcome in ("blocked","unconfirmed","no_work","stopped","return incomplete","no_site"):m["failures"]=m.get("failures",0)+1
        elif outcome=="confirmed":m["failures"]=0
        p.dirty=True
        observe(after,p)
        return
    if o.kind=="explore":
        m["surveys"]=m.get("surveys",0)+1
        m.setdefault("survey_points",[]).append(list(o.data["tile"]))
    if outcome in ("blocked","unconfirmed","no_work","stopped","return incomplete","no_site"):
        # A transition may have arrived late. Actual destination supersedes
        # old route failure; no duplicate portal request.
        if o.kind=="travel" and after.get("location")==m["destination"]:m["failures"]=0
        else:m["failures"]=m.get("failures",0)+1
    elif outcome=="confirmed":m["failures"]=0
    complete=outcome=="confirmed" and not o.id.startswith("quest_gather:")
    if o.data.get("name")=="service":
        # Opening a service is not a purchase or completed upgrade.
        complete=complete and (after.get("money")!=s.get("money") or after.get("inventory")!=s.get("inventory") or (after.get("world") or {}).get("repairs")!=(s.get("world") or {}).get("repairs") or (after.get("world") or {}).get("houseUpgradeDays")!=(s.get("world") or {}).get("houseUpgradeDays"))
    if m["id"]=="bouquet_shop":complete=life.count_item(after,"(O)458")>life.count_item(s,"(O)458")
    if m["id"]!="seed_shop" and not m.get("arrival_only") and o.kind in ("life","estate","farm","fish") and (complete or m["id"]=="quest_board" and (meta or {}).get("quest_board_inspected")):
        end(after,p,"Verified mission work completed",True,m["destination"] not in HOME and farmfirst.stage(after,p)=="early")
        return
    p.dirty=True
    observe(after,p)

def can_depart(s,p,o):
    # Scoped import: avoids an existing dependency cycle.
    import cognitive
    if s.get("cognitiveVersion")==1 and not cognitive.allow(s,p,o):return False
    if not enabled(s) or not p:return True
    if s.get("decisionVersion")==1 and o.objective=="seed_shop" and not daily.shop_open(s,"SeedShop"):return False
    if release.enabled(s) and npc_commitment.is_option(o):
        if o.objective in day_state(s,p)["deferred"] and not matches(mission(p),o):return False
    if o.kind!="travel":return True
    d=day_state(s,p)
    m=mission(p)
    goal=o.data.get("goal")
    if goal in HOME or o.family=="rest" or matches(m,o):return True
    if s.get("cognitiveVersion")==1 and o.objective=="seed_shop" and d["seed_trip_attempts"]>=1+int(bool(d.get("seed_retry_allowed"))):return False
    if o.objective in d["deferred"]:return False
    if farmfirst.stage(s,p)=="early" and s["location"] in HOME:
        if o.objective=="seed_shop":return seed_needed(s,p) and d["seed_trip_attempts"]<1+int(bool(d.get("seed_retry_allowed"))) or bool(m and m["id"]=="seed_shop")
        if d["outings"]>=(3 if release.enabled(s) else 1):return False
        # A new seed errand beats optional social/quest excursions.
        if seed_needed(s,p) and daily.shop_open(s,"SeedShop"):
            if s.get("coordinationVersion")!=1:return False
            import cognitive
            free=cognitive.free_slots(s)
            if free is not None and free>=cognitive.BAG_MIN and d["seed_trip_attempts"]<1+int(bool(d.get("seed_retry_allowed"))):return False
    return True

def inject(s,g,p,add,action,travel,out):
    # Scoped import: avoids an existing dependency cycle.
    import task_director
    if not enabled(s) or not p:return
    m=mission(p)
    if m and s["location"]!=m["destination"]:
        if release.enabled(s) and npc_commitment.active(m):
            if not task_director.npc_destination_ok(s,m["id"],m["destination"]) or not npc_commitment.route_ready(s,m):return
        travel(m["destination"],"Resume unfinished mission "+m["id"],110,m["family"],m["objective"])
        return
    if not m and seed_needed(s,p) and 900<=s["time"]<1500 and daily.shop_open(s,"SeedShop") and day_state(s,p)["seed_trip_attempts"]<1+int(bool(day_state(s,p).get("seed_retry_allowed"))):
        if s["location"]!="SeedShop":
            travel("SeedShop","Buy seed for the next crop revenue cycle, then return to farm",97,"shopping","seed_shop")
        # A manual/delayed arrival with no active mission should adopt a
        # verified counter interaction rather than return to the farm.
    if s["location"]=="SeedShop" and ((m and m["id"]=="seed_shop") or not m and seed_needed(s,p)):
        tool=career.tool_for_talk(s)
        if tool and not daily.service_blocked(s,p,"seed_shop"):
            for v in life.rows(s.get("world") or {},"services"):
                if v.get("kind")=="seed_shop":
                    action("service:seed_shop",life.Action("service",(v["x"],v["y"]),tool["slot"],tool["id"],object_id=v["key"]),
                           "Reach verified native seed shop counter to finish purchase",112,"shopping","seed_shop",True)
        if not any(o.objective=="seed_shop" for o in out) and (not m or m.get("surveys",0)<4):
            start=tile_of(s)
            bad=agency.route_edges(s)|atlas.failure_edges(s,p)
            reachable,_=atlas.reachable(g,start,bad,limit=1000)
            known=root(p).get("services",{}).get("SeedShop:seed_shop")
            # Scan interior from actual reachable tiles, avoid known exit.
            prior=set(tuple(x) for x in (m or {}).get("survey_points",[]))
            exits=[(v["x"],v["y"]) for v in s.get("journeyTargets") or []]
            qs=[q for q,n in reachable.items() if 3<=n<=10 and q not in prior and all(manhattan(q,e)>2 for e in exits)]
            if qs:
                if known: q=min(qs,key=lambda q:(manhattan(q,known),reachable[q],q))
                else:q=max(qs,key=lambda q:(sum(g.cell((q[0]+dx*8,q[1]+dy*8))=="?" for dx,dy in DIRECTIONS),min((manhattan(q,e) for e in exits),default=0),reachable[q],q))
                add("seed_counter_survey:"+str(q),"explore","Survey the shop interior for its real counter; no guessed click",{"tile":q},94,"shopping","seed_shop")

def pick(s,p,raw,filtered):
    """High-level decision order over fresh options. Returns None only for
    unsupported contexts. Legacy activity filtering remains for optional work."""
    if not enabled(s) or not p or farmfirst.mine_location(s["location"]):return None
    raw=[o for o in farmfirst.filter_options(s,p,raw) if can_depart(s,p,o)]
    if not raw:return None
    now=knowledge.minutes(s["time"])
    d=day_state(s,p)
    m=mission(p)
    urgent=[o for o in raw if o.kind=="sleep" or o.family=="rest" and o.objective=="night" and (o.score>=95 or s["time"]>=2200)]
    if urgent:return max(urgent,key=lambda o:o.score)
    food=[o for o in raw if o.kind=="eat" and s["energy"]<=18]
    if food:return max(food,key=lambda o:o.score)
    # Crop watering/harvest and a necessary refill can interrupt only local
    # work. Never turn a shopping trip into a mid-trip farm shuttle.
    local_care=[o for o in raw if s["location"]=="Farm" and (o.kind=="refill_water" or o.kind=="farm" and o.data.get("dry_or_ripe",0)>0)]
    if local_care and (not m or m["destination"] in HOME or m["id"]=="seed_shop" and s["location"] in HOME and not m.get("departed")):
        return max(local_care,key=lambda o:o.score)
    if m:
        choices=[o for o in raw if matches(m,o)]
        if choices:
            m["missing"]=0
            return max(choices,key=lambda o:(o.kind not in ("travel","explore","approach"),o.score))
        # Local bag/health action is a legitimate temporary dependency.
        bag=[o for o in raw if o.kind=="estate" and o.family in ("storage","income") and inventory_brain.pressure(s)>=.9]
        if bag:return max(bag,key=lambda o:o.score)
        if m.get("missing_at")!=now:
            m["missing_at"]=now
            m["missing"]=m.get("missing",0)+1
            p.dirty=True
        if m.get("missing",0)>=2:
            end(s,p,"No live eligible next step after two game-clock observations",False,m["destination"] not in HOME)
        # Retain intent while waiting for a moving NPC, animation or new map.
        return next((o for o in raw if o.kind=="wait"),None)
    k,row=sectors.active(p)
    work=[o for o in raw if sectors.sector_option(o,k)]
    if s["location"] in HOME:
        parcel=[o for o in raw if o.data.get("name")=="parcel"]
        if parcel:return max(parcel,key=lambda o:o.score)
        critical_storage=[o for o in raw if o.kind=="estate" and o.data.get("action")=="relocate" or o.family in ("income",
            "storage") and inventory_brain.pressure(s)>=.85 and o.kind not in ("wait","travel")]
        if critical_storage:return max(critical_storage,key=lambda o:o.score)
        plant=[o for o in raw if o.family=="crops" and o.kind not in ("travel","wait")]
        if plant and not work:return max(plant,key=lambda o:o.score)
        ready_plant=[o for o in plant if o.kind=="farm" and o.data.get("max_new",0)>0 and seed_count(s)>0]
        if ready_plant:return max(ready_plant,key=lambda o:o.score)
        # Seed purchase has a closing window and protects future crop income.
        # Finish morning sector work first; between noon and closing reserve
        # the trip, after which the same sector resumes.
        seeds=[o for o in raw if o.objective=="seed_shop"]
        if seeds and (s["time"]>=1100 or not work):
            return max(seeds,key=lambda o:o.score)
        sales=[o for o in raw if o.family=="income" and o.kind!="travel"]
        upgrade=root(p).get("plan",{}).get("dependencies",{}).get("upgrade",{})
        if sales and (s["time"]>=1730 or upgrade.get("gold_shortfall",0)>0 and s["money"]<300):return max(sales,key=lambda o:o.score)
        if work:return max(work,key=lambda o:(o.kind=="life",o.kind=="approach",o.score))
        if sales:return max(sales,key=lambda o:o.score)
        discover=[o for o in raw if o.objective=="sector_discover"]
        if discover:return max(discover,key=lambda o:o.score)
        farm=[o for o in raw if o.family in farmfirst.FARM_FAMILIES and o.kind not in ("wait","building_plan") and (o.kind!="travel" or o.data.get("goal") in HOME) and not o.id.startswith("sector_")]
        if farm:return max(farm,key=lambda o:o.score)
        if seeds:return max(seeds,key=lambda o:o.score)
    # Outside home with no active mission finish actual local commerce first.
    # Early game, return once after one outing rather than farm-town shuttles.
    if s["location"]=="SeedShop":
        seeds=[o for o in raw if o.objective=="seed_shop"]
        if seeds:return max(seeds,key=lambda o:o.score)
    if farmfirst.stage(s,p)=="early" and s["location"] not in HOME:
        back=[o for o in raw if o.kind=="travel" and o.data.get("goal")=="Farm"]
        if back:return max(back,key=lambda o:o.score)
    # Strategic LLM order ranks only remaining optional, live, anti-loop-
    # filtered actions. Hard mission, farm and safety rules stayed above.
    ids={o.id for o in raw}
    pool=[o for o in filtered if o.id in ids and o.kind!="wait"]
    if pool:
        order=root(p).get("plan",{}).get("order",[])
        groups={"crops":"crop_growth","clearing":"farm_sector","income":"cash_flow","storage":"cash_flow",
                "shopping":"crop_growth","mining":"upgrade_materials","development":"upgrade_materials","quests":"community",
                "social":"relationships","fishing":"fishing","animals":"farm_sector","blueprint":"farm_sector"}
        def rank(o):
            g=groups.get(o.family)
            i=order.index(g) if g in order else len(order)
            return (-i,o.score)
        return max(pool,key=rank)
    return next((o for o in raw if o.kind=="wait"),None)

def purchase_reserve(s,p):
    m=mission(p)
    if not m or m["id"]!="seed_shop":return 0
    # Fixed spending cap across all purchases and menu interruptions.
    return max(0,m.get("start_gold",s["money"])-m.get("budget",0))

def seed_offer_rate(o):
    # Advertised live metadata, not invented expected yield. Positive
    # base profit, shorter days, conservative preference.
    d=o.data
    v=d.get("base_sale_price")
    days=d.get("growth_days")
    price=d["offer"]["price"]
    if not isinstance(v,(int,float)) or not isinstance(days,(int,float)) or days<=0:return (-1,-price)
    regrow=d.get("regrow_days")
    cycles=1+max(0,(d.get("days_remaining",0)-days)//regrow) if type(regrow) is int and regrow>0 else 1
    return ((v*cycles-price)/max(1,days+(cycles-1)*(regrow or 0)),-price)

def shop_pick(s,p,opts):
    m=mission(p)
    if not m:return None
    if m["id"]=="bouquet_shop":
        return next((o for o in opts if o.kind=="buy" and o.data["offer"].get("id")=="(O)458"),next((o for o in opts if o.kind=="close"),None))
    if m["id"]!="seed_shop":return None
    if seed_count(s)>=m["target"]:return next((o for o in opts if o.kind=="close"),None)
    buys=[o for o in opts if o.kind=="buy" and o.data["offer"].get("id")!="(O)458"]
    # Positive conservative profit when sale metadata is known. If unknown,
    # do not spend speculative upgrade savings on an unverified investment.
    positive=[o for o in buys if seed_offer_rate(o)[0]>0]
    if positive:return max(positive,key=seed_offer_rate)
    # Metadata may be unavailable for a modded/unrecognized crop. At most
    # one affordable, season-validated trial seed, only if bag has no seed.
    unknown=[o for o in buys if o.data.get("base_sale_price") is None]
    if unknown and seed_count(s)==0:
        return min(unknown,key=lambda o:o.data["offer"]["price"])
    return next((o for o in opts if o.kind=="close"),None)
