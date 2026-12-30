"""V1.8 persistent project proposals and observed eligibility. No project
may unlock itself; runtime observations and supported native actions authorize.
"""
from __future__ import annotations
from collections import Counter
import audit,life,homestead,knowledge,design,re
from navigation import Grid,tile_of,manhattan
from farming import plots_from,adjacent_path
import farmfirst

PATH_RECIPES=("Wood Path","Gravel Path","Cobblestone Path","Stone Walkway Floor","Wood Floor","Stone Floor")
BUILDINGS=("Coop","Big Coop","Deluxe Coop","Barn","Big Barn","Deluxe Barn","Silo","Well","Stable","Fish Pond","Shed","Big Shed","Mill","Shipping Bin")

def enabled(s):return s.get("projectVersion")==1
def root(p):return p.data.setdefault("project_director",{"goals":{},"active":None,"local":None,"history":[],"quests":{}})
def recipes(s):return {r["name"]:r for r in homestead.estate(s).get("recipes",[]) if isinstance(r,dict) and r.get("name")}
def bag(s):return Counter({i["id"]:life.count_item(s,i["id"]) for i in s.get("inventory",[]) if i.get("id")})
def stock(s):
    b=bag(s)
    chest=Counter()
    for c in homestead.estate(s).get("chests",[]):
        if c.get("regular"):
            for i in c.get("items",[]):chest[i["id"]]+=i["count"]
    return b,chest

def quest_rows(s):
    return {str(q["id"]):q for q in life.rows(s.get("world") or {},"quests") if q.get("id") is not None}

def future_quest_ids(s,p):
    # A narrow extraction from actual catalog conditions, not a guessed
    # game rule. If an opaque condition cannot be interpreted, stay unknown.
    catalog=p.data.get("quest_catalog",{})
    ids={}
    for b in life.rows(s.get("world") or {},"catalog"):
        if b.get("id") not in BUILDINGS:continue
        condition=b.get("condition") or ""
        for q in re.findall(r"(?i)\bPLAYER_HAS_COMPLETED_QUEST\s+(?:Current|Any|Host)\s+([^,\s]+)",condition):
            if q in catalog or q in quest_rows(s):ids[q]=b["id"]
    return ids

def inspect(s,p):
    """Return fact-based dependency states, including future buildings whose
    prerequisite upgrade has not been obtained. Static catalog is not a quote.
    Chest totals are only currently visible, not an entire-farm assertion."""
    w=s.get("world") or {}
    b,stored=stock(s)
    learned=recipes(s)
    out={}
    for name in PATH_RECIPES:
        r=learned.get(name)
        ident="path:"+name
        need=[] if not r else [{"id":i["id"],"bag_missing":max(0,i["count"]-b[i["id"]]),"visible_stock_missing":max(0,
            i["count"]-b[i["id"]]-stored[i["id"]])} for i in r.get("ingredients",[]) if b[i["id"]]<i["count"]]
        state="unknown_recipe" if r is None else "ready" if b[r["output"]]>0 or s.get("missionVersion") and stored[r["output"]]>0 or r.get("craftable") and not need else "resource_blocked"
        out[ident]={"id":ident,"kind":"path","name":name,"state":state,"requires":[{"kind":"learned_recipe","name":name,"verified":r is not None}],"materials":need,"supported":True}
    existing={v.get("type"):v for v in life.rows(w,"buildings")}
    completed={k for k,v in existing.items() if not (v.get("construction") or 0) and not (v.get("upgrade") or 0)}
    future=future_quest_ids(s,p)
    for v in life.rows(w,"catalog"):
        name=v.get("id")
        if name not in BUILDINGS:continue
        pre=v.get("from")
        cost=v.get("cost")
        required=[{"kind":"building","name":pre,"verified":pre in completed} ] if pre else []
        condition=v.get("condition")
        if condition:required.append({"kind":"game_condition","condition":condition,"verified":None})
        for q,building in future.items():
            if building==name:required.append({"kind":"quest_condition","id":q,"verified":root(p)["quests"].get(q,{}).get("completed") is True})
        missing=[{"id":life.qid(i.get("id")),"bag_missing":max(0,i["count"]-b[life.qid(i.get("id"))]),"visible_stock_missing":max(0,
            i["count"]-b[life.qid(i.get("id"))]-stored[life.qid(i.get("id"))])} for i in (v.get("materials") or []) if i.get("id") and type(i.get("count")) is int]
        money=max(0,cost+homestead.cash_reserve(s)-s["money"]) if type(cost) is int else None
        has=existing.get(name)
        state=("under_construction" if (has.get("construction") or 0)>0 or (has.get("upgrade") or 0)>0 else "completed") if has else "locked" if pre and pre not in completed else "unlock_unverified" if condition else "resource_blocked" if money or any(i["bag_missing"] for i in missing) else "native_offer_required"
        out["building:"+name]={"id":"building:"+name,"kind":"building","name":name,"state":state,"requires":required,
            "gold_missing":money,"materials":missing,"size":[v.get("w"),v.get("h")],"supported":False,"reason":"Carpenter construction executor not available; verify actual live offer before building."}
    return out

def observe(s,p):
    if not enabled(s) or not p:return
    r=root(p)
    facts=inspect(s,p)
    live_quests=quest_rows(s)
    for k,v in r.get("quest_queue",{}).items():
        q=live_quests.get(k)
        v["status"]="completed_observed" if r["quests"].get(k,{}).get("completed") is True or q and q.get("completed") is True else "active" if q else "awaiting_live_quest"
    for k,q in live_quests.items():
        old=r["quests"].get(k,{})
        r["quests"][k]={**old,"title":q.get("title"),"objective":q.get("objective"),"completed":q.get("completed") is True,"last_seen":life.date_key(s)}
    for ident,row in list(r["goals"].items()):
        fact=facts.get(ident)
        if not fact:continue
        # A missing recipe from a non-home snapshot is not evidence of a lock.
        if row["kind"]=="path" and s["location"] not in ("Farm","FarmHouse"):continue
        before=row.get("state")
        row.update(fact)
        if row.get("done") and row["kind"]=="path":row["state"]="completed"
        if before!=row["state"]:
            audit.emit("project_state",s,row,action=ident,outcome=row["state"])
    p.dirty=True

def context(s,p):
    facts=inspect(s,p)
    r=root(p)
    return {"active_project":r.get("active"),"committed_projects":list(r["goals"].values())[:8],
            "eligible_project_proposals":list(facts.values())[:20],"quest_progress":list(r["quests"].values())[-12:],
                "future_quest_conditions":future_quest_ids(s,p),"quest_queue":r.get("quest_queue",{}),
            "unlocks":{"repairs":(s.get("world") or {}).get("repairs"),"tool_levels":{i.get("toolType"):i.get("upgradeLevel") for i in s.get("toolbar",
                []) if i and i.get("toolType")},"mine_access_policy":farmfirst.can_start_mine(s,p) if s.get("farmFirstVersion") else None},
                            "blueprint_current":p.data.get("farm_blueprint"),"blueprint_future":p.data.get("future_blueprint"),
            "native_limits":('Building plans require future verified carpenter executor; static catalog is not unlock proof. Missing re'
                'cipes are unknown/not learned, never grant them. Prioritize achievable small physical improvements. Quest'
                ' links are hypotheses unless verified by actual game state.')}

def commit(s,p,ident,quest=None,style=None):
    facts=inspect(s,p)
    r=root(p)
    if quest and (quest in quest_rows(s) or quest in future_quest_ids(s,p)):
        r.setdefault("quest_queue",{}).setdefault(quest,{"id":quest,"planned_on":life.date_key(s),"status":"active" if quest in quest_rows(s) else "awaiting_live_quest"})
        p.dirty=True
    if style:
        import blueprints
        blueprints.commit(s,p,style)
    if ident in facts:
        f=facts[ident]
        old=r["goals"].get(ident,{})
        row={**old,**f,"planned_on":old.get("planned_on",life.date_key(s))}
        if quest and (quest in future_quest_ids(s,p) or quest in quest_rows(s) and not quest_rows(s)[quest].get("completed")):
            row["quest_to_investigate"]=quest # not a proven unlock relation
        r["goals"][ident]=row
        if row["state"]!="completed":r["active"]=ident
        if row!=old:audit.emit("project_plan",s,row,action=ident,outcome=row["state"])
        # Persist concrete predecessor project, not a speculative quest unlock.
        for req in row["requires"]:
            dep="building:"+str(req.get("name"))
            if req["kind"]=="quest_condition" and not req["verified"]:
                q=req["id"]
                r.setdefault("quest_queue",{}).setdefault(q,{"id":q,"needed_for":ident,"status":"awaiting_live_quest","planned_on":life.date_key(s)})
            if req["kind"]=="building" and not req["verified"] and dep in facts and dep not in r["goals"]:
                r["goals"][dep]={**facts[dep],"planned_on":life.date_key(s),"needed_for":ident}
        p.dirty=True
    p.flush(s)

def floor_tiles(s):
    rows=(s.get("world") or {}).get("flooring")
    return {(i["x"],i["y"]) for i in rows if isinstance(i,dict)} if isinstance(rows,list) else None

def safe_tile(s,g,p,q):
    if s["location"]!="Farm" or q==tile_of(s) or not g.free(q) or q in homestead.exit_reserved(s):return False
    floors=floor_tiles(s)
    if floors is None or q in floors:return False
    plots=plots_from(s)
    beds,aisles=homestead.plot_sets(p)
    if q in beds or plots.get(q,{}).get("kind")!="diggable":return False
    if q not in aisles:return False
    w=life.world(s)
    if not isinstance(w.get("objects"),list) or not isinstance(w.get("furniture"),list):return False
    if any((o.get("x"),o.get("y"))==q for o in w["objects"]+w["furniture"]):return False
    return bool(adjacent_path(g,tile_of(s),q))

def plan_targets(s,g,p):
    home=tuple(p.data.get("home_anchor") or tile_of(s))
    for bed in p.data.get("beds",[]):
        qs=[tuple(q) for q in bed.get("aisle",[]) if safe_tile(s,g,p,tuple(q))]
        if qs:
            # Build a contiguous short segment rather than disconnected tiles.
            first=min(qs,key=lambda q:(manhattan(home,q),q[1],q[0]))
            line=[first]
            pool=set(qs)-{first}
            while len(line)<6:
                nxt=next((q for q in sorted(pool) if manhattan(q,line[-1])==1),None)
                if nxt is None:break
                line.append(nxt)
                pool.remove(nxt)
            return line
    return []

def path_work(s,g,p,add,action):
    if not enabled(s) or not p or s["location"]!="Farm" or s["time"]>=1900 or s["energy"]<15:return
    r=root(p)
    facts=inspect(s,p)
    learn=recipes(s)
    b,_=stock(s)
    # If the LLM has selected a future building, keep it in the ledger but
    # do small feasible improvements instead of standing idle.
    ids=[r.get("active")]+["path:"+n for n in PATH_RECIPES]
    ident=next((i for i in ids if i in facts and facts[i]["kind"]=="path" and facts[i]["state"]=="ready" and not r["goals"].get(i,{}).get("done")),None)
    if not ident:
        # Only fetch materials for a persistent planned path recipe, from a
        # currently visible regular chest. Whole-stack transfer is validated.
        for key,row in r["goals"].items():
            rec=learn.get(row.get("name"))
            if row.get("kind")!="path" or row.get("done") or not rec:continue
            need={i["id"] for i in rec["ingredients"] if b[i["id"]]<i["count"]}
            if not need or not homestead.estate(s).get("emptySlots"):continue
            for c in homestead.estate(s).get("chests",[]):
                if not c.get("regular") or not adjacent_path(g,tile_of(s),(c["x"],c["y"])):continue
                for i in c.get("items",[]):
                    if i["id"] in need and i["id"] not in life.reserved_items(s) and None not in life.reserved_items(s):
                        add("project:"+key+":material:"+i["id"],"estate","Retrieve verified materials for planned path",
                            {"action":"project_withdraw","x":c["x"],"y":c["y"],"slot":i["slot"],"id":i["id"],"count":i["count"],"project":key},
                            96,"development","project:"+key)
                        return
        return
    f=facts[ident]
    rec=learn[f["name"]]
    beds,aisles=homestead.plot_sets(p)
    row=r["goals"].get(ident,{})
    floors=floor_tiles(s)
    if floors is None:return
    if s.get("missionVersion"):
        # Retrieve existing project output, rather than craft duplicates.
        # A non-visible chest is only a routing hint, not transfer authority.
        if not b[rec["output"]]:
            import cognitive,agency
            for c in cognitive.root(p).get("storage",{}).values():
                q=tuple(c.get("tile",[]))
                if c.get("location")!=s["location"] or len(q)!=2 or not c.get("items",{}).get(rec["output"]) or max(abs(tile_of(s)[0]-q[0]),abs(tile_of(s)[1]-q[1]))<=10:continue
                wp=agency.waypoint(s,g,q)
                if wp is not None and wp!=tile_of(s):
                    add("approach:project:"+ident+":remembered_output","approach","Inspect remembered chest before crafting duplicate path",{"tile":wp,"target":q},104,"development","project:"+ident)
                    return
        if not b[rec["output"]] and rec["output"] not in life.reserved_items(s) and None not in life.reserved_items(s) and homestead.estate(s).get("emptySlots"):
            for c in homestead.estate(s).get("chests",[]):
                if not c.get("regular"):continue
                for i in c.get("items",[]):
                    if i.get("id")!=rec["output"]:continue
                    q=(c["x"],c["y"])
                    if adjacent_path(g,tile_of(s),q):
                        add("project:"+ident+":retrieve_output","estate","Retrieve previously crafted path from owned chest",
                            {"action":"project_withdraw","x":q[0],"y":q[1],"slot":i["slot"],"id":i["id"],"count":i["count"],"project":ident},
                            104,"development","project:"+ident)
                        return
                    import agency
                    wp=agency.waypoint(s,g,q)
                    if wp is not None and wp!=tile_of(s):
                        add("approach:project:"+ident+":retrieve","approach","Return to chest containing committed flooring",{"tile":wp,"target":q},103,"development","project:"+ident)
                        return
    targets=[tuple(x) for x in row.get("targets",[])]
    if not targets:
        targets=plan_targets(s,g,p)
    if targets and all(q in floors for q in targets):
        if row and row.get("targets"):
            row["done"]=True
            row["state"]="completed"
            p.dirty=True
            audit.emit("project_complete",s,row,action=ident,outcome="verified")
        return
    q=next((q for q in targets if safe_tile(s,g,p,q)),None)
    if q is None:
        # In V1.9, even a nearby aisle may have no stand position. Check
        # route to other pending aisle targets rather than silently wait.
        # A distant persistent work site is a route hint only, never a
        # placement authorization. Move on an actual observed free prefix.
        import agency
        for target in targets:
            if target in floors or (not s.get("missionVersion") and manhattan(tile_of(s),target)<=10):continue
            waypoint=agency.waypoint(s,g,target)
            if waypoint is not None and waypoint!=tile_of(s):
                add("approach:project:"+ident+":"+str(target),"approach","Return to planned aisle and recheck live tile",{"tile":waypoint,"target":target},92,"development","project:"+ident)
                break
        if s.get("missionVersion") and targets and all(manhattan(tile_of(s),t)<=8 for t in targets):
            # A changed layout can invalidate all prior tiles. Replan from
            # the existing reservation, preserving already placed tiles.
            other=plan_targets(s,g,p)
            if other and row.get("targets") and not row.get("placed"):
                row["targets"]=[list(t) for t in other]
                p.dirty=True
                audit.emit("project_site_revalidated",s,{"project":ident,"targets":row["targets"]},action=ident,outcome="replan")
        return
    objective="project:"+ident
    common={"project":ident,"targets":[list(t) for t in targets]}
    item=next((i for i in s.get("toolbar",[]) if i and i.get("id")==rec["output"] and i.get("count",0)>0),None)
    if item and rec["output"] not in life.reserved_items(s) and None not in life.reserved_items(s):
        action(objective+":"+str(q),life.Action("place_path",q,item["slot"],item["id"],object_id=f["name"]),"Lay a learned path on a reserved crop aisle",98,"development",objective,True)
        return
    slots=homestead.inventory(s)
    inv=next((i for i in slots if i["id"]==rec["output"] and i["slot"]>=12),None)
    empty=homestead.estate(s).get("emptySlots",[])
    if inv and any(i<12 for i in empty):
        add(objective+":toolbar","estate","Move owned path to free toolbar",{"action":"toolbar","slot":inv["slot"],
            "to":min(i for i in empty if i<12),"id":inv["id"],"count":inv["count"],**common},97,"development",objective)
    elif not b[rec["output"]] and rec.get("craftable") and any(i<12 for i in empty) and rec.get("ingredients") and not any(i["id"] in life.reserved_items(s) for i in rec["ingredients"]) and None not in life.reserved_items(s):
        add(objective+":craft","estate","Craft one known path batch using actual ingredients",{"action":"craft_path",
            "recipe":rec["name"],"output":rec["output"],"quantity":rec["quantity"],"cost":rec["ingredients"],**common},96,
            "development",objective)

def begin(s,p,o):
    if not enabled(s) or not p or not o.objective.startswith("project:path:"):return
    ident=o.objective.removeprefix("project:")
    r=root(p)
    if ident not in r["goals"]:
        f=inspect(s,p).get(ident)
        if not f:return
        r["goals"][ident]={**f,"planned_on":life.date_key(s)}
    row=r["goals"][ident]
    if o.data.get("targets") and not row.get("targets"):row["targets"]=o.data["targets"]
    if o.data.get("name")=="place_path" and not row.get("targets"):
        row["targets"]=[list(q) for q in plan_targets(s,Grid.parse(s),p)] or [list(o.data["tile"])]
    p.dirty=True

def record(s,after,p,o,outcome):
    if not enabled(s) or not p or not o.objective.startswith("project:path:"):return
    ident=o.objective.removeprefix("project:")
    row=root(p)["goals"].get(ident)
    if not row:return
    if o.data.get("name")=="place_path" and outcome=="confirmed":
        row.setdefault("placed",[])
        q=list(o.data["tile"])
        if q not in row["placed"]:row["placed"].append(q)
        if row.get("targets") and set(map(tuple,row["targets"]))<=set(map(tuple,row["placed"])):
            row.update(done=True,state="completed")
        audit.emit("project_progress",after,row,action=ident,outcome="verified")
    p.dirty=True

# One owner for local target sequences. Keep exact objective across movement
# slices and UI interruption; never replace it with an unrelated sector.
def local_pick(s,p,opts):
    if not enabled(s) or not p:return None
    r=root(p)
    m=r.get("local")
    if not m:return None
    if m["date"]!=life.date_key(s):
        r["local"]=None
        p.dirty=True
        return None
    if m["location"]!=s["location"]:
        if s.get("missionVersion"):
            r["local"]=None
            p.dirty=True
            return None
        end_local(s,p,"actual location changed; re-evaluate target from new location")
        return None
    matches=[o for o in opts if o.objective==m["objective"] and o.kind in ("approach","life","estate")]
    if matches:
        m["missing"]=0
        return max(matches,key=lambda o:(o.kind!="approach",o.score))
    now=knowledge.minutes(s["time"])
    if m.get("missing_at")!=now:
        m["missing_at"]=now
        m["missing"]=m.get("missing",0)+1
        p.dirty=True
    if m.get("missing",0)>=2:
        if s.get("missionVersion"):
            import mission_runtime as mr
            mr.incident(s,p,"local_continuation_missing",m["objective"],target=m["target"])
            r["local"]=None
            p.dirty=True
        else:end_local(s,p,"no eligible continuation")
    return None

def end_local(s,p,reason,success=False):
    r=root(p)
    m=r.get("local")
    if not m:return
    audit.emit("project_local_end",s,{**m,"reason":reason},action=m["objective"],outcome="completed" if success else "deferred")
    if not success and not s.get("missionVersion"):
        import cognitive
        d=cognitive.day(s,p)
        d["failures"][m["objective"]]=max(2,d["failures"].get(m["objective"],0))
        cognitive.issue(s,p,"local mission: "+reason)
    r["local"]=None
    p.dirty=True

def local_begin(s,p,o):
    if not enabled(s) or not p or o.kind!="approach" or not o.objective.startswith(("ship:","project:path:","storage:","quest:","social:")):return
    r=root(p)
    if r.get("local"):return
    target=o.data.get("target")
    if not target:return
    r["local"]={"objective":o.objective,"date":life.date_key(s),"location":s["location"],"target":list(target),"visited":[list(tile_of(s))],"steps":0,"failures":0}
    audit.emit("project_local_start",s,r["local"],action=o.objective,outcome="started")
    p.dirty=True

def local_record(s,after,p,o,outcome):
    if not enabled(s) or not p:return
    m=root(p).get("local")
    if not m or m["objective"]!=o.objective:return
    if o.kind!="approach":
        if outcome=="confirmed":
            if s.get("missionVersion") and m["objective"].startswith("project:path:") and not root(p)["goals"].get(m["objective"].removeprefix("project:"),{}).get("done"):
                m["missing"]=0
                m["failures"]=0
                p.dirty=True
                return
            end_local(after,p,"verified target interaction",True)
            return
        if outcome in ("blocked","unconfirmed","no_work"):m["failures"]+=1
    else:
        q=list(tile_of(after))
        m["steps"]+=1
        if q in m["visited"] or outcome!="confirmed":m["failures"]+=1
        else:m["visited"].append(q)
    if m["failures"]>=2 or m["steps"]>=12:end_local(after,p,"bounded route recovery exhausted")
    p.dirty=True

def linked_quest(s,p,opts):
    if not enabled(s) or not p or s["time"]>=1600 or s["energy"]<20:return None
    # Only observed active quests can be pursued; no synthetic completion,
    # no expired quest or invented unlocking relation. Keep task on ledger.
    live=quest_rows(s)
    ids=list(root(p).get("quest_queue",{}))+[v.get("quest_to_investigate") for v in root(p)["goals"].values()]
    eligible={"quest:"+q for q in ids if q in live and not live[q].get("completed") and (not live[q].get("daily") or live[q].get("daysLeft") is None or live[q].get("daysLeft")>=0)}
    work=[o for o in opts if o.objective in eligible]
    if any(q in live and live[q].get("kind")=="SocializeQuest" and not live[q].get("completed") for q in ids):
        rel={v["id"]:v for v in life.rows(s.get("world") or {},"relationships") if v.get("id")}
        work += [o for o in opts if o.objective.startswith("social:") and (o.kind in ("travel","approach") or o.data.get("name")=="talk") and o.objective.split(":",1)[1] not in rel]
    return max(work,key=lambda o:o.score,default=None)
