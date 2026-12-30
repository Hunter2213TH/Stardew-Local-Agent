"""Original, observed farm layout; inventory plans; local budget.
No copied layouts. World observations and native preflight always win."""
from __future__ import annotations
import gameplay_routines
import agent,life,knowledge
from navigation import manhattan,astar,tile_of,DIRECTIONS
from farming import adjacent_path,plots_from,eligible
import manager as m
import longrun as lr
import atlas

CHEST="(BC)130"
MATERIALS={"(O)388","(O)390","(O)92","(O)330","(O)382","(O)378","(O)380","(O)384","(O)386","(O)709"}
def estate(s):
    v=s.get("estate")
    return v if isinstance(v,dict) else {}

def inventory(s):
    return [i for i in estate(s).get("slots",[]) if isinstance(i,dict) and type(i.get("slot")) is int]

def category(i):
    if i.get("kind")=="seed":return "seeds"
    if i.get("id") in MATERIALS or i.get("category") in (-15,-16):return "materials"
    if i.get("category")==-75:return "crops"
    if i.get("category") in (-79,-80,-81):return "forage"
    if i.get("category")==-4:return "fish"
    return "other"

def home_cutoff(s,route,router=None):
    if router is not None:
        import travel_timing
        eta=travel_timing.home_eta(route,router,getattr(router,"profile",None)) if s.get("decisionVersion")==1 else router.eta(route)
        margin=35
        if s.get("decisionVersion")==1 and route:
            # Allow extra time to verify each map exit rather than using the
            # same reserve for one doorway and a multi-map trip.
            margin+=min(35,8*max(0,len(route)-2))
            recovery=getattr(router,"home_retry_margin",0)
            if type(recovery) is int:
                margin+=min(20,max(0,recovery))
        return min(22*60,24*60-eta-margin)
    eta=knowledge.ACTIVE.eta(route) if knowledge.ACTIVE else (max(0,len(route)-1)*30 if route else 120)
    return min(22*60,23*60+30-eta-45) if s.get("betaVersion") else min(18*60,21*60-eta-90)

def cash_reserve(s,offer=None):
    # Reserve at most 20% of present cash, capped at 150g; if this would
    # prevent buying the first profitable seed, permit spending down to zero.
    money=s["money"]
    reserve=min(150,money//5)
    if offer and life.count_item(s,offer.get("id"))==0 and money>=offer.get("price",money+1) and money-offer["price"]<reserve:
        info=offer.get("seedInfo") or {}
        if type(info.get("baseSalePrice")) is int and info["baseSalePrice"]>offer["price"]:return 0
    return reserve

def plot_sets(profile):
    beds=profile.data["beds"] if profile else []
    return ({tuple(p) for b in beds for p in b.get("tiles",[])},
            {tuple(p) for b in beds for p in b.get("aisle",[])})

def candidate_beds(s,g,plots,profile):
    """Pick a rectangle with actual diggable cells, or explicitly clearable
    obstacles. Keep one-tile access aisles. Future blocks align to the first."""
    start=tile_of(s)
    old,aisles=plot_sets(profile)
    w=life.world(s)
    debris={(d["x"],d["y"]) for d in life.rows(w,"debris") if d.get("diggable") is True and (not s.get("goalVersion") or any(i and i.get("toolType")==d.get("tool") and (i.get("upgradeLevel") or 0)>=d.get("requiredUpgrade",
        0) for i in s.get("toolbar",[])))}
    warps={(r["x"],r["y"]) for r in (s.get("journeyTargets") or []) if r.get("kind") in ("warp","door")}
    forbidden=warps|{(x+dx,y+dy) for x,y in warps for dx,dy in DIRECTIONS}
    forbidden|={(c["x"],c["y"]) for c in estate(s).get("chests",[])}
    first=profile.data["beds"][0] if profile and profile.data["beds"] else None
    origin=first.get("origin") if first else None
    template=None
    if s.get("goalVersion") and profile:
        import blueprints
        template=blueprints.select(s,profile)
    aisle_width=first.get("aisle_width",1) if first else (template or {}).get("aisle",1)
    sizes=[tuple(first.get("size",[3,4]))] if first else [tuple(z) for z in (template or {}).get("beds",[(3,4),(3,3),(2,3),(2,2)])]
    import design
    reachable=design.reachable(g,start)
    result=[]
    for width,height in sizes:
        for x,y in sorted(set(plots)|debris):
            if origin and (x-origin[0])%(width+aisle_width)!=0:continue
            if origin and (y-origin[1])%(height+aisle_width)!=0:continue
            patch={(x+dx,y+dy) for dy in range(height) for dx in range(width)}
            aisle={(x+dx,y+height+k) for dx in range(width) for k in range(aisle_width)}|{(x+width+k,y+dy) for dy in range(height+aisle_width) for k in range(aisle_width)}
            if start in patch or (patch|aisle)&forbidden or patch&(old|aisles) or aisle&old:continue
            if any(manhattan(start,p)>m.ZONE_RADIUS for p in patch):continue
            if any(plots.get(p,{}).get("kind") not in ("diggable","tilled","crop") and p not in debris for p in patch):continue
            if any(not g.free(p) and p not in debris for p in patch):continue
            if any(not g.free(p) or plots.get(p,{}).get("kind")=="crop" for p in aisle):continue
            if not aisle<=reachable:continue
            clear=len(patch&debris)
            crops=sum(plots.get(p,{}).get("kind")=="crop" for p in patch)
            if clear>min(5,len(patch)//2):continue
            result.append((clear,-crops,min(manhattan(start,p) for p in patch),x,y,patch,aisle))
        if result:
            _,_,_,x,y,patch,aisle=min(result,key=lambda r:r[:5])
            return {"origin":[x,y],"size":[width,height],"tiles":[list(p) for p in sorted(patch)],"aisle":[list(p) for p in sorted(aisle)],
                    "aisle_width":aisle_width,"blueprint":(template or {}).get("id","existing"),"style":f"original module: {width}x{height} beds, connected access aisles"}
    return None

def live_bed_candidates(s,g,plots,profile):
    old,aisles=plot_sets(profile)
    pos=tile_of(s)
    zone=m.zones(plots,pos)
    available=[p for p in old&zone if p!=pos and plots.get(p,{}).get("kind") in ("diggable","tilled") and g.free(p) and adjacent_path(g,pos,p)]
    return sorted(available,key=lambda p:(p[1],p[0]))

def farm_plan(s,g,plots,hint,profile):
    # Scoped import: avoids an existing dependency cycle.
    import cognitive
    pos=tile_of(s)
    zone=m.zones(plots,pos)
    seed=m.select_seed(s)
    cap=lr.expansion_budget(s,g,plots,zone,seed,pos,hint)
    if s.get("cognitiveVersion")==1 and profile:cap=min(cap,cognitive.day(s,profile).get("plan",{}).get("plant_target",8))
    available=live_bed_candidates(s,g,plots,profile)
    selected=available[:cap]
    care={p for p in zone if plots[p]["kind"]=="crop"}|set(selected)
    return m.Plan(pos,frozenset(zone),tuple(selected),frozenset(care),seed,m.date_of(s),
            "Maintain known crops; expand only inside persistent aligned beds, never reserved aisles.")

def storage_choices(s,profile):
    """Return evidence-based deposit/retrieve/toolbar/craft suggestions.
    Keep tools, quest items and seeds. No unknown containers or disposal."""
    w=estate(s)
    slots=inventory(s)
    loc=s["location"]
    if loc not in ("Farm","FarmHouse") or s["time"]>=(2140 if s.get("goalVersion") else 1700) or s["energy"]<35 and s.get("dailyVersion")!=1:return []
    if not w.get("available"):return []
    result=[]
    reserved=life.delivery_reserved(s)
    bundle_stock=life.bundle_reserved(s)
    bundle_stored=set((s.get("bundleReserve") or {}).get("allIds",[])) if not (s.get("bundleReserve") or {}).get("complete") else set()
    if None in reserved:reserved={i.get("id") for i in slots}
    empty=set(w.get("emptySlots",[]))
    has_chest=any(i.get("id")==CHEST for i in slots)
    chests=[c for c in w.get("chests",[]) if c.get("regular") and type(c.get("x")) is int and type(c.get("y")) is int]
    labels=profile.data["chests"] if profile else {}
    # Make collected seeds and a crafted chest usable without touching tools.
    for i in slots:
        if i["slot"]>=12 and (i.get("kind")=="seed" or i.get("id")==CHEST) and any(v<12 for v in empty):
            result.append(("toolbar",{"slot":i["slot"],"to":min(v for v in empty if v<12),"id":i["id"],"count":i["count"]},91,"Make useful seeds or chest accessible in empty toolbar slot"))
            break
    # Craft a chest only if learned, ingredient cost known, and a container is useful.
    recipe=next((r for r in w.get("recipes",[]) if r.get("name")=="Chest" and r.get("craftable") is True),None)
    categories={category(i) for i in slots if not i.get("tool") and i.get("kind")!="seed" and i.get("id") not in reserved}
    needed=min(3,max(1,len(categories-{"other"})))
    if recipe and "(O)388" not in reserved and None not in reserved and not has_chest and len(chests)<needed and empty:
        result.append(("craft",{"recipe":"Chest","cost":recipe.get("ingredients",[])},91 if not chests else 73,
            "Craft an observed learned chest for organized storage; evaluate the real material cost"))
    # Prefer typed chests; if only one container, permit mixed storage.
    for c in chests:
        if s.get("repairVersion") and (c["x"],c["y"]) in exit_reserved(s):continue
        key=f"{loc}:{c['x']},{c['y']}"
        label=labels.get(key)
        existing={category(i) for i in c.get("items",[]) if i.get("count",0)>0}
        if not label and len(existing)==1:label=next(iter(existing))
        for i in slots:
            cat=category(i)
            if s.get("missionVersion") and profile:
                import resource_reservation
                if not resource_reservation.may_remove(s,profile,i):continue
            if s.get("projectVersion") and not s.get("missionVersion") and profile and len(empty)>1:
                import projects
                planned=[r for r in projects.root(profile)["goals"].values() if r.get("kind")=="path" and not r.get("done")]
                rr=[projects.recipes(s).get(r.get("name"),{}) for r in planned]
                if any(rec.get("output")==i.get("id") or any(m["id"]==i.get("id") and i.get("count",0)>=m["count"] for m in rec.get("ingredients",[])) for rec in rr):continue
            if s.get("repairVersion") and gameplay_routines.sale_stock(s,i) and loc=="Farm" and i["slot"]<12 and life.rows(life.world(s),"shippingTargets"):continue
            if s.get("goalVersion") and i.get("energyGain",0)>0 and sum(bool(q.get("energyGain",0)>0 and not q.get("tool") and q.get("id") not in reserved) for q in slots)<=1 and not gameplay_routines.sale_stock(s,
                i):continue
            if i.get("tool") or i.get("kind")=="seed" or i.get("id") in reserved or i.get("id")==CHEST or cat=="other" and (not s.get("modularVersion") or len(empty)>2):continue
            # Never put away the entire source of seed investment or quest materials blindly.
            if cat=="materials" and i.get("id")=="(O)388" and len(chests)<needed and life.count_item(s,"(O)388")<=50:continue
            if i.get("id") not in bundle_stock and cat in ("crops","forage") and i.get("gift") and (s["money"]<400 or len(empty)>2) and not (s.get("modularVersion") and len(empty)<=1):continue
            if len(chests)>1 and ((label and label!=cat) or (existing and cat not in existing)):continue
            if not c.get("freeSlots",0) and not any(x.get("id")==i.get("id") and x.get("count",0)+i["count"]<=x.get("maxStack",0) for x in c.get("items",[])):continue
            result.append(("deposit",{"x":c["x"],"y":c["y"],"slot":i["slot"],"id":i["id"],"count":i["count"],"category":cat,
                "chestKey":key},88 if len(empty)<=3 else 68,"Store a verified non-quest stack in an appropriate actual chest"))
        # Retrieve sale stock from existing storage when a bin can be reached;
        # prefer actual available toolbar slot, never overwrite an item.
        for i in c.get("items",[]):
            if i.get("id") not in bundle_stored and s.get("reflexVersion") and loc=="Farm" and any(v<12 for v in empty) and gameplay_routines.sale_stock(s,
                i) and life.rows(life.world(s),"shippingTargets"):
                result.append(("withdraw",{"x":c["x"],"y":c["y"],"slot":i["slot"],"id":i["id"],"count":i["count"],
                    "category":"sale"},99,"Withdraw stored sale stock when the bin is visible and a toolbar slot is free"))
                continue
            if i.get("id") not in bundle_stored and (s.get("dailyVersion")==1 and i.get("id") in reserved and None not in reserved and empty or i.get("id") not in reserved and (i.get("kind")=="seed" and not m.select_seed(s) or i.get("gift") and s["money"]<400 or i.get("id")=="(O)388" and not has_chest and len(chests)<needed and life.count_item(s,
                "(O)388")<50 or s.get("dailyVersion")==1 and s["energy"]<=35 and i.get("energyGain",0)>0) and empty):
                result.append(("withdraw",{"x":c["x"],"y":c["y"],"slot":i["slot"],"id":i["id"],"count":i["count"]},83,"Retrieve useful stored supplies for current farming or chest crafting"))
    return sorted(result,key=lambda r:-r[2])[:10]

def exit_reserved(s):
    """Include two-tile inward lanes, not merely the actual warp coordinate."""
    out=set()
    for t in s.get("journeyTargets") or []:
        if t.get("kind")=="bed":continue
        x,y=t["x"],t["y"]
        out.update((x+dx,y+dy) for dx in range(-2,3) for dy in range(-2,3) if abs(dx)+abs(dy)<=2)
    for lane in s.get("exitLanes") or []:
        for k in ("stand","via"):
            if type(lane.get(k+"X")) is int and type(lane.get(k+"Y")) is int:out.add((lane[k+"X"],lane[k+"Y"]))
    return out

def relocation_stand(g,pos,source,dest):
    # The common nearest approach is the intended new chest tile. Stop on
    # another adjacent tile instead, and never walk through the chest.
    routes=[]
    for dx,dy in DIRECTIONS:
        stand=(source[0]+dx,source[1]+dy)
        if stand==dest or not (stand==pos or g.free(stand)):continue
        path=astar(g,pos,stand,{((source[0]+a,source[1]+b),source) for a,b in DIRECTIONS})
        if path and len(path)<=13:routes.append(path)
    return min(routes,key=len) if routes else None

def relocation_choices(s,g,profile):
    # Only a single adjacent tile, ordinary own chest, no replacement object.
    # Source is a real reserved exit lane; destination must preserve local
    # connectivity, contain no crop/tilled soil, and be verifiably reachable.
    import design
    if not s.get("repairVersion") or s["location"] not in ("Farm","FarmHouse") or s["time"]>=1700:return []
    pos=tile_of(s)
    reserved=exit_reserved(s)
    old,aisles=plot_sets(profile)
    plots=plots_from(s) if s["location"]=="Farm" else {}
    base=design.reachable(g,pos)
    rows=[]
    for c in estate(s).get("chests",[]):
        p=(c["x"],c["y"])
        if not c.get("regular") or p not in reserved or not adjacent_path(g,pos,p):continue
        for dx,dy in DIRECTIONS:
            dest=(p[0]+dx,p[1]+dy)
            if dest==pos or dest in reserved|old|aisles or dest not in base or plots.get(dest,{}).get("kind") not in (None,"diggable"):continue
            if design.reachable(g,pos,dest)!=base-{dest} or not relocation_stand(g,pos,p,dest):continue
            rows.append({"x":p[0],"y":p[1],"toX":dest[0],"toY":dest[1]})
    return sorted(rows,key=lambda d:(manhattan(pos,(d["x"],d["y"])),d["x"],d["y"],d["toX"],d["toY"]))

def chest_signature(c):
    return sorted((i["slot"],i["id"],i["count"],str(i.get("quality"))) for i in c.get("items",[]))

def relocated(before,after,d):
    def at(s,x,y):
        return next((c for c in estate(s).get("chests",[]) if c.get("regular") and (c["x"],c["y"])==(x,y)),None)
    a=at(before,d["x"],d["y"])
    b=at(after,d["toX"],d["toY"])
    return bool(a and b and not at(before,d["toX"],d["toY"]) and not at(after,d["x"],d["y"]) and a.get("capacity")==b.get("capacity") and chest_signature(a)==chest_signature(b))

def chest_site(s,g,profile):
    import design
    pos=tile_of(s)
    old,aisles=plot_sets(profile)
    forbidden=old|aisles if s["location"]=="Farm" else set()
    forbidden|={(c["x"],c["y"]) for c in estate(s).get("chests",[])}
    forbidden |= exit_reserved(s)
    plots=plots_from(s) if s["location"]=="Farm" else {}
    base=design.reachable(g,pos)
    roads=atlas.local_roads(s,profile)
    candidates=[]
    for p in base:
        if p==pos or p in forbidden or p in roads or manhattan(pos,p)>5 or plots.get(p,{}).get("kind") not in (None,"diggable"):continue
        if not adjacent_path(g,pos,p) or design.reachable(g,pos,p)!=base-{p}:continue
        walls=sum(not g.free((p[0]+dx,p[1]+dy)) for dx,dy in DIRECTIONS)
        near=min((manhattan(p,q) for q in old),default=manhattan(pos,p))
        candidates.append((-walls,near,manhattan(pos,p),p))
    return min(candidates)[-1] if candidates else None

def estate_count(s,ident):
    return sum(i["count"] for i in inventory(s) if i.get("id")==ident)

def chest_count(s,d):
    c=next((c for c in estate(s).get("chests",[]) if (c["x"],c["y"])==(d["x"],d["y"]) and c.get("regular")),None)
    return None if c is None else sum(i["count"] for i in c.get("items",[]) if i["id"]==d["id"])

def verified_transfer(before,after,d):
    if not estate(before).get("available") or not estate(after).get("available"):return False
    a="withdraw" if d["action"]=="project_withdraw" else d["action"]
    if a=="relocate":return relocated(before,after,d)
    if a in ("craft_path","craft_useful"):return estate_count(after,d["output"])-estate_count(before,d["output"])==d["quantity"] and all(estate_count(before,
        i["id"])-estate_count(after,i["id"])==i["count"] for i in d["cost"])
    if a=="craft":return estate_count(before,"(O)388")-estate_count(after,"(O)388")==50 and estate_count(after,CHEST)-estate_count(before,CHEST)==1
    ident=d["id"]
    n=d["count"]
    delta=estate_count(after,ident)-estate_count(before,ident)
    if a=="toolbar":
        return delta==0 and not any(i["slot"]==d["slot"] for i in inventory(after)) and any(i["slot"]==d["to"] and i["id"]==ident and i["count"]==n for i in inventory(after))
    b,c=chest_count(before,d),chest_count(after,d)
    if b is None or c is None:return False
    return (delta,c-b)==((-n,n) if a=="deposit" else (n,-n))
