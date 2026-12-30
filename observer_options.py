"""Observer subsystem: options. """
from __future__ import annotations
import portal_memory
import night_policy
from collections import Counter
from dataclasses import asdict
import homestead
import knowledge
import daily
import atlas
import gameplay_routines
import mission_runtime as mr
import mission_engine
import task_director
import crafting_policy
import release, progress_policy
import npc_commitment
import career
import design
import life
import longrun as lr
import manager as m
import journey
import worldtravel
import agency
from navigation import Grid
from navigation import tile_of
from navigation import manhattan
from farming import plots_from
from farming import adjacent_path
from farming import eligible

from observer_types import Option
import cognitive
import farmfirst
import inventory_brain
import loot
import minebrain
import minecontrol
import navengine
import production
import projects
import resource_reservation
import routine_policy
import sectors
import strategy

# All options are derived from current observations, not arbitrary LLM commands.
def farm_options(s,g,w,loc,t,energy,pos,out,tool,seed,extended,profile,farm_first,strategic,behavior,attempts,add,approach,action):
    if loc=="Farm" and t<(2030 if s.get("betaVersion") else lr.WORK_STOP) and energy>=m.energy_reserve(s)+3:
        plots=plots_from(s)
        zone=m.zones(plots,pos)
        can=gameplay_routines.watering_can_any(s) if s.get("betaVersion") else None
        # The supplied log showed a no-work crop plan while the can was
        # empty and no water source had yet been observed. Do not offer
        # watering until water is available; preserve real harvest work.
        can_water=not s.get("betaVersion") or bool(can and (can.get("water",0)>0 or m.refill_choice(s,g,plots,pos)))
        pending=sum((eligible(plots[p],"harvest") or can_water and eligible(plots[p],"water")) and bool(adjacent_path(g,pos,p)) for p in zone)
        budget=lr.expansion_budget(s,g,plots,zone,seed,pos,{})
        raw_budget=budget
        # A positive seed/water/energy budget does not mean there is a usable
        # planting spot. Check actual accessible land before exposing farming.
        if budget:
            reachable=agency.reachable_distances(s,g,pos,12)
            viable=sum(p!=pos and plots[p].get("kind") in ("diggable","tilled") and g.free(p)
                       and any((p[0]+dx,p[1]+dy) in reachable for dx,dy in agency.DIRECTIONS) for p in zone)
            budget=min(budget,viable)
        if profile:
            viable=homestead.live_bed_candidates(s,g,plots,profile)
            budget=min(budget,len(viable))
            old,aisles=homestead.plot_sets(profile)
            newbed=homestead.candidate_beds(s,g,plots,profile) if not old or (raw_budget and not budget and not pending and not any(p not in plots or plots[p].get("kind") in ("diggable",
                "tilled") for p in old)) else None
            if extended and (replacement:=daily.redesign_candidate(s,g,plots,profile)) and not profile.data["retiring"].get("redesign:"+life.date_key(s)):
                add("redesign","redesign","Improve the farm layout near the house; retire old plots only after harvest",replacement,83,"clearing","redesign")
            if newbed:
                add("plan_bed:"+str(newbed["origin"]),"plan_bed","Reserve an original aligned crop bed and permanent access aisle",newbed,92 if seed else 68,"crops","crops:plant")
            if raw_budget and not budget and not pending and old:
                distant=[p for p in old if p not in plots or (plots[p].get("kind") in ("diggable","tilled") and manhattan(pos,p)>m.ZONE_RADIUS)]
                if distant:approach(min(distant,key=lambda p:manhattan(pos,p)),"Reach the reserved crop bed before expanding",88,"crops","crops:plant")
        if pending or budget:
            add("farm:"+str(pos),"farm","Care for existing crops and invest in reachable season-safe planting",
                {"dry_or_ripe":pending,"max_new":budget},98 if pending else 80,"crops","crops:care" if pending else "crops:plant")
            if budget and not profile:
                add("layout:"+str(pos),"layout","Design a connected crop patch and walking aisle before planting",
                    {"max_new":budget},81,"crops","crops:plant")
        if raw_budget and not budget and not pending and (not profile or not old):
            # If the work radius is blocked, move to a verified diggable plot
            # just outside it instead of wandering randomly with unused seeds.
            sites=[p for p,pdata in plots.items() if p not in zone and pdata.get("kind") in ("diggable","tilled")
                and g.free(p) and adjacent_path(g,pos,p)]
            for p in sorted(sites,key=lambda q:(manhattan(pos,q),q))[:2]:
                approach(p,"Reach observed usable soil for available seeds",79,"crops","crops:plant")
        if not pending and behavior:
            for point in sorted(behavior.crop_targets(s),key=lambda p:manhattan(pos,p))[:3]:
                if manhattan(pos,point)>m.ZONE_RADIUS or not adjacent_path(g,pos,point):
                    approach(point,"Revisit a previously observed crop area and check current needs",87,"crops","crops:care")
                    break
        if strategic and energy>=18:
            sectors.populate(s,g,profile,add,action)
        if not strategic and tool and energy>=(15 if extended else 55):
            protected,aisles=homestead.plot_sets(profile)
            debris=sorted(life.rows(w,"debris"),key=lambda d:((d["x"],d["y"]) not in (protected|aisles), (not daily.clear_rank(s,
                d,profile,plots)[0],*daily.clear_rank(s,d,profile,plots)[1:]) if extended else (manhattan(pos,(d["x"],d["y"])),
                )))
            for d in debris[:(30 if farm_first and farmfirst.stage(s,profile)=="early" else 10)]:
                i=next((i for i in s.get("toolbar",[]) if i and i.get("toolType")==d.get("tool") and (i.get("upgradeLevel") or 0)>=d.get("requiredUpgrade",0)),None)
                if i:
                    targeted=profile and (d["x"],d["y"]) in (protected|aisles)
                    wood_need=bool(profile and d["tool"]=="Axe" and life.count_item(s,
                        "(O)388")<50 and not homestead.estate(s).get("chests") and not any(v.get("id")==homestead.CHEST for v in homestead.inventory(s)))
                    near_home=extended and (daily.clear_rank(s,d,profile,plots)[0] or s.get("betaVersion") and manhattan(pos,
                        (d["x"],d["y"]))<=3 or farm_first and farmfirst.stage(s,profile)=="early" and manhattan(pos,(d["x"],d["y"]))<=10)
                    if d.get("health") is not None and not (targeted or wood_need or near_home):continue
                    if d.get("health") is not None and not profile:continue
                    action("clear:"+str((d["x"],d["y"]))+(":"+d["id"] if d.get("health") is not None else ""),life.Action("clear",(d["x"],d["y"]),i["slot"],i["id"],object_id=d["id"]),
                           "Clear a verified obstruction in the planned bed or aisle" if targeted else "Gather a verified resource for future development",
                           92 if targeted else (85-daily.clear_rank(s,d,profile,plots)[1]*3) if near_home else 75 if wood_need else 27,
                               "clearing" if extended and (targeted or near_home or wood_need) else "development" if targeted or wood_need else "resources",
                                                          "clear_bed:"+str((d["x"],d["y"])) if targeted else "clear_home:"+str((d["x"],d["y"])) if near_home else "storage:wood" if wood_need else "",
                               bool(targeted or wood_need or near_home))
        if not s.get("projectVersion") and attempts["building_plan"]==0:
            projects=[p for p in career.project_rows(s,reserve=homestead.cash_reserve(s) if profile else 0) if not p["already_present"] and not p["materials_unknown"]]
            if projects:add("building_plan","building_plan","Evaluate a building blueprint only; construction itself is not supported",
                            {"projects":projects[:5]},38,"blueprint","building_plan")

def extended_options(s,g,w,loc,t,energy,gold,pos,out,tool,extended,profile,farm_first,in_mine,add,action,travel,approach):
    if extended:
        dw=daily.info(s)
        # Reorganize a real expanded bag even outside the farm; never overwrite a tool.
        estate=homestead.estate(s)
        empty=[n for n in estate.get("emptySlots",[]) if n<12]
        reserved=life.delivery_reserved(s)
        for i in homestead.inventory(s):
            if i["slot"]<12 or not empty:continue
            category="quest" if i.get("id") in reserved else "food" if energy<=35 and i.get("energyGain",0)>0 else "seed" if i.get("kind")=="seed" else "romance" if i.get("id")=="(O)458" else "sale" if s.get("repairVersion") and loc=="Farm" and gameplay_routines.sale_stock(s,
                i) else ""
            if category and None not in reserved and not i.get("tool"):
                add("toolbar:"+i["id"],"estate","Move a needed item or verified sale stock to an empty toolbar slot",
                    {"action":"toolbar","slot":i["slot"],"to":min(empty),"id":i["id"],"count":i["count"],"category":category},106,
                    "quests" if category=="quest" else "income" if category=="sale" else "storage","toolbar:"+i["id"])
                break
        if energy<=35:
            foods=daily.food_choices(s)
            # Aim at an actual empty adjacent cell, never at an NPC or service.
            busy={(x["x"],x["y"]) for rows in (life.rows(w,"npcs"),life.rows(w,"services"),dw.get("chores",[])) for x in rows}
            points=[(pos[0]+dx,pos[1]+dy) for dx,dy in agency.DIRECTIONS if g.free((pos[0]+dx,pos[1]+dy)) and (pos[0]+dx,pos[1]+dy) not in busy]
            if points:
                for i in foods:
                    add("eat:"+i["id"],"eat","Restore energy with an actual edible item, preserving quest reserves",
                        asdict(life.Action("eat",points[0],i["slot"],i["id"])),120 if energy<=18 else 85,"rest","energy")
        if tool:
            for ch in dw.get("chores",[])[:60]:
                kind=ch["kind"]
                xy=(ch["x"],ch["y"])
                if kind=="mail":
                    action("mail:"+str(xy),life.Action(kind,xy,tool["slot"],tool["id"],object_id=ch["id"]),"Read actual pending mail and collect attached items or quests",109,"quests","mail",True)
                elif kind=="quest_board" and t<1700 and not (mr.enabled(s) and profile and mr.state(s,profile).get("board_checked")):
                    action("quest_board:"+str(xy),life.Action(kind,xy,tool["slot"],tool["id"],object_id=ch["id"]),"Inspect the actual town board for an available quest",80,"quests","quest_board",True)
                elif kind=="collect_product":
                    action("animal_product:"+str(xy),life.Action(kind,xy,tool["slot"],tool["id"],object_id=ch["id"]),"Collect actual animal produce",96,"animals","animal_product",True)
                elif kind=="feed_hay":
                    hay=next((i for i in s.get("toolbar",[]) if i and i.get("id")=="(O)178"),None)
                    if hay:action("feed:"+str(xy),life.Action(kind,xy,hay["slot"],hay["id"],object_id=ch["id"]),
                        "Provide owned hay at a verified empty feeding trough",96,"animals","feed:"+str(xy),True)
            for a in dw.get("animals",[])[:16]:
                if a.get("petted") is False:
                    action("pet:"+str(a["id"]),life.Action("pet_animal",(a["x"],a["y"]),tool["slot"],tool["id"],
                        object_id=a["id"]),"Pet the actual owned animal once today",97,"animals","pet:"+str(a["id"]),True)
        if loc=="Farm" and t<1500:
            for target in journey.targets_from(s):
                if target.destination.startswith(("Barn","Coop","AnimalHouse")):
                    travel(target.destination,"Check owned animal housing and its current daily care needs",83,"animals","animal_care")
        if loc.startswith(("Barn","Coop","AnimalHouse")) and not any(o.family=="animals" for o in out):
            travel("Farm","Return outside after animal chores",80,"animals","animal_care")
        rod=next((i for i in s.get("toolbar",[]) if i and i.get("toolType")=="FishingRod"),None)
        if rod and energy>=15 and t<1600:
            water=sorted(dw.get("water",[]),key=lambda p:manhattan(pos,(p["x"],p["y"])))
            for p in water[:10]:
                xy=(p["x"],p["y"])
                if adjacent_path(g,pos,xy):
                    add("fish:"+str(xy),"fish","Fish at a verified shoreline using the owned rod; control the real minigame",
                        asdict(life.Action("fish_cast",xy,rod["slot"],rod["id"])),73,"fishing","fish:"+loc)
                    break
            else:
                if loc not in ("Beach","Mountain","Forest") and t<1400:travel("Beach","Seek a reachable fishing shore",65,"fishing","fish:Beach")
        pick=next((i for i in s.get("toolbar",[]) if i and i.get("toolType")=="Pickaxe"),None)
        if pick and (not farm_first or (farmfirst.can_start_mine(s,profile) if loc=="Mine" else farmfirst.can_visit_mine(s,
            profile))) and energy>=30 and s["health"]>=60 and t<1430 and (s["year"]>1 or s["season"]!="spring" or s["day"]>=5):
            if in_mine:
                if not any(manhattan(pos,(v["x"],v["y"]))<=5 for v in dw.get("monsters",[])):
                    for d in life.rows(w,"debris")[:8]:
                        if d.get("tool")=="Pickaxe":
                            xy=(d["x"],d["y"])
                            action("mine:"+str(xy),life.Action("clear",xy,pick["slot"],pick["id"],object_id=d["id"]),
                                "Mine an actual stone or ore node; verify each strike",80,"mining","mine:"+str(xy),True)
                    if not any(o.family=="mining" for o in out) and s["health"]>=80 and energy>=45 and t<1300:
                        for target in journey.targets_from(s):
                            if target.destination.startswith("UndergroundMine") and target.destination!=loc:
                                travel(target.destination,"Descend a verified native ladder on the initial mine floors",77,"mining","mine_trip")
                    if not any(o.family=="mining" for o in out):
                        for ch in dw.get("chores",[]):
                            if ch.get("kind")=="mine_exit" and tool:action("mine_exit",life.Action("mine_exit",
                                (ch["x"],ch["y"]),tool["slot"],tool["id"],object_id=ch["id"]),"Leave this floor",90,"rest","mine_exit",True)
            elif loc=="Mine":
                if s.get("goalVersion") and tool and dw.get("mineDepth",0)>=5:
                    for ch in dw.get("chores",[]):
                        if ch.get("kind")=="mine_elevator":
                            action("mine_elevator",life.Action("mine_elevator",(ch["x"],ch["y"]),tool["slot"],
                                tool["id"],object_id=ch["id"]),"Use unlocked native elevator",108,"mining","mine_trip",True)
                for target in journey.targets_from(s):
                    if target.destination=="UndergroundMine1":
                        travel(target.destination,"Enter the actual first mine level through its ladder",75,"mining","mine_trip")
            else:travel("Mine","Visit the mine entrance after it is normally unlocked",66,"mining","mine_trip")
        if profile and loc=="Farm" and t<1730 and energy>=12:
            plots=plots_from(s)
            bed,aisle=homestead.plot_sets(profile)
            if bed:
                # Remember every observed displaced plot, never uproot live crops.
                for p,row in plots.items():
                    if p not in bed and row.get("kind") in ("crop","tilled"):
                        k=f"{p[0]},{p[1]}"
                        if row.get("kind")=="tilled" and pick:
                            action("retire:"+k,life.Action("retire_plot",p,pick["slot"],pick["id"]),"Restore an empty old plot outside the permanent layout; never destroy a living crop",
                                88,"clearing","retire:"+k,True)
        # Do not keep performing energy-consuming work when energy is exhausted.

def options(s,seen,attempts,visits,behavior=None):
    g=Grid.parse(s)
    w=life.world(s)
    loc=s["location"]
    t=s["time"]
    energy=s["energy"]
    gold=s["money"]
    pos=tile_of(s)
    out=[]
    tool=career.tool_for_talk(s)
    graph=gameplay_routines.protect_routes(s,worldtravel.graph(s))
    seed=m.select_seed(s)
    extended=daily.active(s)
    profile=knowledge.ACTIVE if s.get("estateVersion")==1 else None
    farm_first=farmfirst.enabled(s)
    strategic=strategy.enabled(s) and profile is not None
    router=None
    if s.get("navigationVersion"):
        worldtravel.reopen_verified(s,profile)
        router=navengine.Router(s,graph,profile)
    def plan_route(goal,avoid=()):
        if router and s.get("navigationVersion",0)>=2:
            return router.route(goal,avoid,entry=worldtravel.current_entry(s,profile),blocked_entries=worldtravel.remembered_entry_blocks(s,profile))
        return router.route(goal,avoid) if router else worldtravel.route(graph,loc,goal,avoid)
    def home_route(avoid=(), *, forecast=False):
        plan=plan_route("FarmHouse",avoid)
        if plan or not router or s.get("decisionVersion")!=1:
            return plan,router
        path,alternate,_=worldtravel.home_fallback(s,router,avoid,
            entry=worldtravel.current_entry(s,profile),
            blocked_entries=worldtravel.remembered_entry_blocks(s,profile),
            forecast=forecast)
        return path,alternate
    def home_wait_reason():
        candidates=journey.targets_from(s)
        if portal_memory.home_retry_candidates(s,candidates,profile):
            return "home_portal_no_verified_route"
        if portal_memory.home_retry_candidates(s,candidates,profile,forecast=True):
            return "home_portal_retry_cooldown"
        if any(t not in portal_memory.available(s,candidates,profile) for t in candidates):
            return "home_portal_budget_exhausted_or_ineligible"
        return "no_verified_home_route"
    weights=routine_policy.weights() if s.get("reflexVersion") else {}
    def add(ident,kind,why,data=None,score=0,family="",objective=""):
        if weights:score+=routine_policy.bias(kind,family,data or {},weights)
        o=Option(ident,kind,why,data or {},score,family,objective)
        if farm_first and not farmfirst.allowed(s,profile,o):return
        cap=12 if kind=="approach" and s.get("repairVersion") else 5 if kind=="approach" else 2
        if (progress_policy.enabled(s) and kind in agency.MOVEMENT or release.enabled(s) and kind=="wait" or farm_first and kind=="mine_native" and data and data.get("verb")=="fight" or agency.essential_travel(s,
            o) or s.get("betaVersion") and kind=="sleep" or attempts[agency.candidate_key(s,o)]<cap) and not any(p.id==ident for p in out):out.append(o)
    def approach(point,why,score,family,objective):
        goal=agency.waypoint(s,g,point)
        if goal is not None:
            add("approach:"+objective+(":"+str(tuple(point)) if s.get("betaVersion") and not (release.enabled(s) and objective.startswith("social:")) else ""),
                "approach",why,{"tile":goal,"target":point},score,family,objective)
    def action(ident,a,why,score,family,objective="",directed=False):
        objective=objective or ident
        if adjacent_path(g,pos,a.tile,agency.route_edges(s)|atlas.failure_edges(s,profile) if s.get('navigationVersion',0)>=2 else ()):
            add(ident,"life",why,asdict(a),score,family,objective)
        elif directed:
            approach(a.tile,"Move toward a live target to "+why.lower(),score-11,family,objective)
    def travel(goal,why,score,family="exploration",objective=""):
        objective=objective or "discover:"+goal
        if farm_first and farmfirst.mine_location(goal) and not in_mine and not farmfirst.can_travel_mine(s,profile,goal):return
        if goal==gameplay_routines.festival_host(s):return
        if extended and goal in daily.SHOP_HOURS and not daily.shop_open(s,goal):return
        avoid=sorted((behavior.cooling_edges(s) if behavior else set())|worldtravel.remembered_blocks(s))
        plan=plan_route(goal,avoid) if loc!=goal and journey.allowed_location(goal) else None
        if not plan and router and family=="rest" and objective=="night" and goal=="FarmHouse":
            plan,_=home_route(avoid)
        if not plan and family=="rest" and goal=="FarmHouse" and not router:
            plan=plan_route(goal)
            avoid=[]
        if plan:
            # Expose actual route length and known shared route cooldowns.
            add("travel:"+goal+":"+objective,"travel",why,{"goal":goal,"route":plan,"avoid_edges":[list(e) for e in avoid]},
                score-max(0,len(plan)-2)*4,family,objective)
    def result():
        return out
    in_mine=loc.startswith("UndergroundMine")
    if extended and in_mine and farm_first:
        minecontrol.populate(s,g,profile,seen,add,action,travel)
        if not out:add("wait","wait","Observe fresh hostile positions or alternative escape geometry",score=5,family="rest")
        return out
    if extended and farm_first and loc=="Mine" and not farmfirst.can_start_mine(s,profile):
        travel("Farm","Return to farm work after mine retreat or unfinished foundation",150,"rest","mine_return")
        if not out:travel("Mountain","Leave the mine entrance using the verified exit",145,"rest","mine_return")
        if not out:add("wait","wait","Observe actual exit geometry; do not enter a floor",score=5,family="rest")
        return out
    if extended and in_mine and s.get("goalVersion"):
        minebrain.populate(s,g,tool,add,action,travel,behavior,seen)
        if not out:add("wait","wait","No verified mine action or exit; reobserve live geometry",score=5,family="rest")
        return out
    if extended and in_mine:
        monsters=daily.info(s).get("monsters",[])
        near=[v for v in monsters if manhattan(pos,(v["x"],v["y"]))<=5]
        adjacent=[v for v in near if manhattan(pos,(v["x"],v["y"]))==1]
        sword=next((i for i in s.get("toolbar",[]) if i and i.get("toolType")=="MeleeWeapon"),None)
        if adjacent and sword and s["health"]>=60 and energy>=12 and t<1500:
            for v in adjacent:
                add("fight:"+str((v["x"],v["y"])),"life","Defend against an actual adjacent mine monster",asdict(life.Action("fight",
                    (v["x"],v["y"]),sword["slot"],sword["id"],object_id=v["id"])),119,"mining","defend")
            return out
        exit_now=t>=1500 or energy<18 or s["health"]<45 or bool(near)
        if exit_now:
            for ch in daily.info(s).get("chores",[]):
                if ch.get("kind")=="mine_exit" and tool:
                    action("mine_exit",life.Action("mine_exit",(ch["x"],ch["y"]),tool["slot"],tool["id"],object_id=ch["id"]),
                        "Leave the mine through the verified ladder before health/time is exhausted",120,"rest","mine_exit",True)
            travel("Mine","Exit an observed mine passage",110,"rest","mine_exit")
            if not out:add("wait","wait","No verified exit currently actionable; observe",score=100,family="rest")
            return out
    if s.get("decisionVersion")==1:
        # One explicit policy for the current bridge; legacy mode below is
        # isolated and remains available for historical regression tests.
        locked=strategic and cognitive.enabled(s) and cognitive.night_locked(s,profile)
        mode=night_policy.mode(s,profile,locked,lambda:home_route(worldtravel.remembered_blocks(s),forecast=True))
        if mode=="sleep":
            add("sleep","sleep","Sleep and save through the normal game flow",score=125,family="rest",objective="night")
            return result()
        if mode=="wait_home":
            add("wait","wait","Home before bedtime; observe until safe sleep",{"wait_reason":"home_early_wait_for_bedtime"},100,"rest","night_wait")
            return result()
        if mode=="return":
            travel("FarmHouse","Return home and preserve the verified daily save",125,"rest","night")
            if not out:
                add("wait","wait","Home return pending; reobserve safe portal recovery",{"wait_reason":home_wait_reason()},100,"rest","night_wait")
            return result()
    else:
        if strategic and cognitive.enabled(s) and cognitive.night_locked(s,profile):
            if loc=="FarmHouse":
                if t>=cognitive.SLEEP_AT:add("sleep","sleep","Finish committed bedtime and verify actual next day",score=125,family="rest",objective="night")
            else:travel("FarmHouse","Continue committed bedtime return; no daytime detours",125,"rest","night")
            if not out:add("wait","wait","Bedtime committed; observe until safe sleep/return is possible",score=100,family="rest",objective="night_wait")
            return result()
        if (s.get("modularVersion") and loc=="FarmHouse" and t>=(2200 if s.get("goalVersion") else 2000)) or t>=(2200 if s.get("betaVersion") else 1800) or (not extended and energy<35) or (profile and loc!="FarmHouse" and knowledge.minutes(t)>=homestead.home_cutoff(s,
            plan_route("FarmHouse",worldtravel.remembered_blocks(s)) if router else plan_route("FarmHouse"),router=router)):
            if loc=="FarmHouse":
                if t>=(2200 if s.get("goalVersion") else 2000 if s.get("modularVersion") else 2200 if s.get("betaVersion") else 1800):add("sleep",
                    "sleep","Sleep and save through the normal game flow",score=100,family="rest",objective="night")
                else:add("wait","wait","Low energy; conserve until sleep is available",score=100,family="rest")
            else:
                travel("FarmHouse","Return home before late night",100,"rest","night")
                if not out:add("wait","wait","No verified route home; observe and conserve",score=100,family="rest")
            return result()
    if mr.enabled(s) and profile:
        loot.options(s,g,profile,add)
    if s.get("modularVersion"):
        import inventory_brain as ib
        for a,d,score,why in ib.choices(s):
            add("bag:"+a+":"+str(d["slot"]),"estate",why,{"action":a,**d},score,"storage","bag_space")
        if (ib.full(s) or s.get("decisionVersion")==1 and cognitive.free_slots(s)==1) and loc not in ("Farm","FarmHouse") and t<1630:
            travel("Farm","Free inventory capacity at owned storage or shipping before gathering more",93,"storage","bag_space")
    if s.get("betaVersion"):
        target=gameplay_routines.refill_target(s,profile)
        if target is not None:add("refill_water:"+str(target),"refill_water","Refill the empty watering can at a verified water source",{"tile":target},114,"crops","refill")
        for i,f in gameplay_routines.surface_options(s):
            action("surface:"+str((f["x"],f["y"])),life.Action("place_surface",(f["x"],f["y"]),i["slot"],i["id"],
                object_id=f["id"]),"Display owned decoration on a real empty table",85,"home","decorate_surface",True)
    extended_options(s,g,w,loc,t,energy,gold,pos,out,tool,extended,profile,farm_first,in_mine,add,action,travel,approach)
    if loc=="FarmHouse":
        if tool and t<1630:
            for parcel in life.rows(w,"parcels")[:2]:
                action("parcel:"+str((parcel["x"],parcel["y"])),
                    life.Action("parcel",(parcel["x"],parcel["y"]),tool["slot"],tool["id"],object_id=parcel["id"]),
                    "Open an observed native gift parcel to obtain its starting supplies",104,"home","starter_parcel",True)
            furniture=[i for i in s.get("toolbar",[]) if i and i.get("furnitureW")==1 and i.get("furnitureH")==1 and not (s.get("betaVersion") and gameplay_routines.decoration_is_surface(i))]
            if furniture:
                for tile in design.decoration_tiles(s,g)[:2]:
                    i=furniture[0]
                    action("decorate:"+str(tile),life.Action("place",tile,i["slot"],i["id"]),
                           "Place owned furniture at an accessible site",63,"home","decorate")
        travel("Farm","Go outside for work and town access",70,"crops","crops:care" if behavior and behavior.crop_targets(s) else "crops:plant" if seed else "outside")
    if extended and profile and loc=="Farm" and t<1630:
        furniture=next((i for i in s.get("toolbar",[]) if i and i.get("furnitureW")==1 and i.get("furnitureH")==1 and not (s.get("betaVersion") and gameplay_routines.decoration_is_surface(i))),None)
        if furniture:
            bed,aisle=homestead.plot_sets(profile)
            home=daily.home_anchor(s,profile)
            plots=plots_from(s)
            for tile in design.decoration_tiles(s,g):
                if tile in bed|aisle or manhattan(tile,home)>8 or plots.get(tile,{}).get("kind") in ("tilled","crop","water_source"):continue
                action("farm_decor:"+str(tile),life.Action("place",tile,furniture["slot"],furniture["id"]),"Place an owned small outdoor decoration near the house without obstructing routes or crop beds",
                    62,"home","farm_decor")
                break
    if extended and loc not in ("Town","FarmHouse") and 900<=t<1400 and (visits["Town"]<1 or mr.enabled(s) and profile and not mr.state(s,profile).get("board_checked")):
        travel("Town","Check the native posted quest board and collect items along the way",66,"quests","quest_board")
    if profile and loc in ("Farm","FarmHouse") and t<(2140 if s.get("goalVersion") else 1700) and (energy>=35 or extended):
        for d in homestead.relocation_choices(s,g,profile)[:1]:
            add("storage:relocate:"+str((d["x"],d["y"])), "estate",
                "Move the existing chest one safe tile off the reserved exit lane, preserving all contents",
                {"action":"relocate",**d},118,"storage","repair_exit_lane")
        for act,d,score,why in homestead.storage_choices(s,profile):
            obj="storage:"+act+":"+str(d.get("id",d.get("recipe")))
            if act in ("deposit","withdraw") and not adjacent_path(g,pos,(d["x"],d["y"])):
                approach((d["x"],d["y"]),why,score-8,"storage",obj)
            else:add(obj+":"+str(d.get("slot","")), "estate",why,{"action":act,**d},score,"income" if d.get("category")=="sale" else "storage",obj)
        chest=next((i for i in s.get("toolbar",[]) if i and i.get("id")==homestead.CHEST),None)
        if chest and (point:=homestead.chest_site(s,g,profile)):
            action("storage:place:"+str(point),life.Action("place_chest",point,chest["slot"],chest["id"]),"Place the owned chest without blocking paths or crop beds",96,"storage","storage:place",True)
    farm_options(s,g,w,loc,t,energy,pos,out,tool,seed,extended,profile,farm_first,strategic,behavior,attempts,add,approach,action)
    # Productive trips to farms, shops, services and real NPCs rather than
    # arbitrary adjacent exits. Hints guide destinations, live exits authorize.
    if loc!="Farm" and loc!="FarmHouse" and t<1530 and energy>=m.energy_reserve(s)+3:
        if behavior and behavior.crop_targets(s):
            travel("Farm","Return to known crop areas and check watering or harvest",86,"crops","crops:care")
        elif seed:
            travel("Farm","Return with available season-safe seed to grow produce",66,"crops","crops:plant")
    if mission_engine.enabled(s) and profile and 600<=t<2030:
        for a,obj,why,score in production.actions(s,profile,tool):
            action(obj,a,why,score,"development",obj,True)
    surplus=[i for i in s.get("toolbar",
        []) if i and i.get("gift") and i["id"] not in life.reserved_items(s) and i["count"]>=(1 if extended or profile and gold<400 else 2)] if None not in life.reserved_items(s) else []
    if s.get("repairVersion"):
        # Broaden sale priority to any sale-worthy toolbar produce, but not
        # inventory of unknown provenance/value or quest materials.
        byslot={i["slot"]:i for i in homestead.inventory(s)}
        surplus=[i for i in s.get("toolbar",[]) if i and gameplay_routines.sale_stock(s,{**i,**byslot.get(i["slot"],{})})]
    if mr.enabled(s) and profile:
        surplus=[i for i in surplus if resource_reservation.may_remove(s,profile,i)]
    if surplus and isinstance(w.get("shipping"),dict) and t<(2100 if s.get("repairVersion") else 1730):
        if loc=="Farm":
            for i in surplus[:3]:
                targets=sorted(life.rows(w,"shippingTargets"),key=lambda a:manhattan(pos,(a["x"],a["y"])))
                for a in targets[:1]:
                    action("ship:"+i["id"],life.Action("ship",(a["x"],a["y"]),i["slot"],i["id"],stack=i["count"]),
                           "Earn revenue by shipping surplus non-quest produce",108 if s.get("repairVersion") else 98 if s.get("modularVersion") and inventory_brain.full(s) else 77 if gold<500 else 64,
                               "income","ship:"+i["id"],True)
        elif t<1500 and (gold<500 or s.get("repairVersion") and inventory_brain.full(s)):
            travel("Farm","Bring surplus produce to the shipping bin",65,"income","ship:"+surplus[0]["id"])
    if loc!="FarmHouse" and not seed and behavior and behavior.parcel_known and t<1530:
        travel("FarmHouse","Return to the previously observed unopened native supply parcel; check before opening",96,"home","starter_parcel")
    if not seed and gold>0 and 900<=t<1500 and s["day"]<25 and (not extended or daily.shop_open(s,"SeedShop")) and (not strategic or strategy.seed_needed(s,profile)):
        travel("SeedShop","Compare live seed prices and remaining season to invest in crops",77,"shopping","seed_shop")
    if extended and profile and profile.data["romance"].get("target") and gold>=200 and not life.count_item(s,"(O)458") and daily.shop_open(s,"SeedShop"):
        r=life.relation(s,profile.data["romance"]["target"])
        if r.get("status")=="Friendly" and (r.get("points") or 0)>=2000:
            travel("SeedShop","Evaluate the actual bouquet price for the chosen romantic relationship",84,"shopping","bouquet_shop")
    # Real delivery quests; follow the same exact recipient across maps and
    # approach them when the directory and current scene show their location.
    directory={n["id"]:n.get("location") for n in life.rows(w,"npcDirectory") if isinstance(n.get("id"),str)}
    jobs=life.delivery_jobs(s)
    for q,i,n in jobs:
        obj="quest:"+q["id"]
        target=q["target"]
        if i and n:
            action(obj,life.Action("deliver",(n["x"],n["y"]),i["slot"],i["id"],n["id"],q["id"]),
                   "Complete the observed delivery quest using the exact required item",100,"quests",obj,True)
        elif i and t<1530:
            dest=directory.get(target)
            if dest and (not release.enabled(s) or task_director.npc_destination_ok(s,target,dest)):travel(dest,
                "Find the live recipient of the deliverable quest "+str(q.get("title","")),96,"quests",obj)
        elif not i:
            # Only plan foraging when the exact required object is observed.
            needed=life.qid(q.get("item"))
            if tool:
                for f in life.rows(w,"forage"):
                    if f["id"]==needed:
                        action("quest_gather:"+q["id"]+":"+str((f["x"],f["y"])),life.Action("forage",(f["x"],f["y"]),tool["slot"],tool["id"],object_id=f["id"]),
                               "Collect the exact observed quest item before delivery",89,"quests",obj,True)
    local=life.npc_candidates(s)
    talk_observed=set()
    if release.enabled(s) and profile:
        talk_observed=set(strategy.day_state(s,profile).get("talk_observed",[]))
        locked=strategy.mission(profile)
        if npc_commitment.active(locked):
            who=npc_commitment.name(locked)
            current=npc_commitment.live_npc(s,who)
            # Prefer fast live coordinates. If no fast NPC is present, don't
            # use a stale old world row as evidence of a target on this map.
            existing=next((n for n,_ in local if n.get("id")==who),{})
            local=[(n,r) for n,r in local if n.get("id")!=who]
            if current:local.insert(0,({**existing,**current},life.relation(s,who)))
    for npc,r in local:
        xy=(npc["x"],npc["y"])
        obj="social:"+npc["id"]
        romance=bool(extended and npc.get("datable") is True and r.get("status") not in ("Married","Divorced"))
        bouquet=next((i for i in s.get("toolbar",[]) if i and i.get("id")=="(O)458"),None)
        if romance and bouquet and profile and profile.data["romance"].get("target")==npc["id"] and r.get("status")=="Friendly" and (r.get("points") or 0)>=2000:
            action("romance:"+npc["id"],life.Action("romance",xy,bouquet["slot"],bouquet["id"],npc=npc["id"]),
                "Offer the owned bouquet to the self-selected eligible romantic partner and verify acceptance",105,"social",obj,
                True)
        if tool and r.get("talked") is not True and npc["id"] not in talk_observed:
            action("talk:"+npc["id"],life.Action("talk",xy,tool["slot"],tool["id"],npc=npc["id"]),
                   "Meet or talk with this villager and develop a relationship",85 if romance and profile and profile.data["romance"].get("target")==npc["id"] else 73 if not r else 68,
                       "social",obj,True)
        if release.enabled(s) and profile and tool and r.get("talked") is not True and npc["id"] not in talk_observed and not any(o.objective==obj for o in out):
            pending=strategy.mission(profile)
            if pending and pending.get("objective")==obj:
                wp=task_director.npc_waypoint(s,g,profile,xy,obj)
                if wp is not None:
                    add("approach:"+obj,"approach","Follow a verified frontier toward the current NPC position",{"tile":wp,"target":xy},94,"social",obj)
        if r.get("giftsToday")==0 and type(r.get("giftsWeek")) is int and r["giftsWeek"]<2:
            for taste in npc.get("gifts",[]):
                i=next((i for i in s.get("toolbar",[]) if i and i["slot"]==taste.get("slot") and i["id"]==taste.get("id")),None)
                if i and i.get("gift") and i["id"] not in life.reserved_items(s) and None not in life.reserved_items(s) and taste.get("taste") in (0,2):
                    action("gift:"+npc["id"]+":"+i["id"],life.Action("gift",xy,i["slot"],i["id"],npc=npc["id"]),
                           "Offer one known liked or loved non-quest gift, considering its opportunity cost",82 if romance and profile and profile.data["romance"].get("target")==npc["id"] else 67 if taste["taste"]==0 else 62,
                               "social",obj,True)
    if tool and 800<=t<1500:
        relations={r["id"]:r for r in life.rows(w,"relationships") if isinstance(r.get("id"),str)}
        possible=[(name,dest) for name,dest in directory.items() if dest!=loc and journey.allowed_location(dest) and relations.get(name,{}).get("talked") is not True and name not in talk_observed]
        if extended and profile and profile.data["romance"].get("target") and profile.data["romance"]["target"] in directory:
            possible.sort(key=lambda p:p[0]!=profile.data["romance"]["target"])
        if behavior:
            # Favor not-yet-met, unvisited, then currently unfinished intent.
            possible.sort(key=lambda p:(behavior.failures["social:"+p[0]]>0,relations.get(p[0],{}).get("points",0) or 0,behavior.destinations[p[1]],p[0]))
            active=(strategy.mission(profile) or {}).get("objective") if release.enabled(s) and profile else (behavior.goal or {}).get("objective")
            possible.sort(key=lambda p:("social:"+p[0]!=active, p[0]!=(profile.data["romance"].get("target") if extended and profile else None)))
        else:possible.sort()
        destinations=set()
        for name,dest in possible:
            if release.enabled(s) and not task_director.npc_destination_ok(s,name,dest):continue
            if dest in destinations:continue
            destinations.add(dest)
            travel(dest,"Visit the actual location of "+name+" for a conversation",62,"social","social:"+name)
            if len(destinations)>=4:break
    if tool:
        for f in sorted(life.rows(w,"forage"),key=lambda f:manhattan(pos,(f["x"],f["y"])))[:8]:
            action("forage:"+str((f["x"],f["y"])),life.Action("forage",(f["x"],f["y"]),tool["slot"],tool["id"],object_id=f["id"]),
                   "Gather an observed forage item for gifts, quests or income",64,"income","forage:"+loc+":"+str((f["x"],f["y"])),True)
        wood=life.count_item(s,"(O)388")
        repair=(w.get("repairs") or {}).get("beachBridge") is False and wood>=300
        house=gold>=10000 and w.get("houseLevel") in (0,1,2) and not (type(w.get("houseUpgradeDays")) is int and w["houseUpgradeDays"]>0)
        if t<1500:
            if repair:travel("Beach","Inspect available bridge repair with sufficient observed material",81,"development","bridge_repair")
            if house and (not extended or daily.shop_open(s,"ScienceHouse")):travel("ScienceHouse","Compare the live house upgrade quote with available funds",74,"development","carpenter")
        for v in life.rows(w,"services"):
            k=v["kind"]
            obj=k
            if extended and daily.service_blocked(s,profile,k):continue
            if k=="seed_shop":
                if gold<=0 or t>=1600 or extended and not daily.shop_open(s,"SeedShop") or sum(i["count"] for i in s.get("toolbar",
                    []) if i and i.get("kind")=="seed")>=12 and not (extended and profile and profile.data["romance"].get("target")):continue
                if strategic:
                    pending=strategy.mission(profile)
                    if pending and pending["id"]=="bouquet_shop":obj="bouquet_shop"
                    elif not (pending and pending["id"]=="seed_shop") and not strategy.seed_needed(s,profile):continue
                f="shopping"
            elif k=="bridge_repair" and repair:f="development"
            elif k=="carpenter" and house and (not extended or daily.shop_open(s,"ScienceHouse")):f="development"
            else:continue
            action("service:"+k,life.Action("service",(v["x"],v["y"]),tool["slot"],tool["id"],object_id=v["key"]),
                   "Open a live native service and decide using the actual offer, costs and benefits",84,f,obj,True)
    if loc!="FarmHouse" and t>=(2130 if cognitive.enabled(s) else 2030 if s.get("betaVersion") else 1530):
        travel("FarmHouse","Start returning early to preserve time",83,"rest","night")
    # Discovery has a bounded budget and only uses reachable new tiles or live
    # exits. It is useful when the bridge cannot yet see a real task.
    if t<1500 and loc!="FarmHouse" and (not extended or energy>=12):
        for target in journey.targets_from(s):
            if target.kind!="bed" and target.destination!="FarmHouse" and visits[target.destination]<2:
                travel(target.destination,"Discover currently unknown work through a live exit",17,"exploration")
    if t<1750 and loc!="FarmHouse" and (not extended or energy>=12):
        candidates=[]
        for p,length in agency.reachable_distances(s,g,pos,11).items():
            if 4<=manhattan(pos,p)<=9 and (loc,p) not in seen:
                count=behavior.areas[(loc,p[0]//5,p[1]//5)] if behavior else 0
                candidates.append((count,-manhattan(pos,p),length,p))
        for _,_,_,p in sorted(candidates)[:3]:
            add("explore:"+str(p),"explore","Discover new visible territory for a future concrete task",
                {"tile":p},18,"exploration","discover:"+loc)
    if progress_policy.enabled(s) and loc=="Farm" and 1750<=t<2130 and energy>18:
        # Existing exploration stops at 17:50. If productive work really is
        # absent, late-day local sensing can reveal another reachable target.
        # This uses observed collision data, not a blind home reset.
        frontier=[]
        for point,length in agency.reachable_distances(s,g,pos,11).items():
            if 4<=length<=9 and (loc,point) not in seen:
                count=behavior.areas[(loc,point[0]//5,point[1]//5)] if behavior else 0
                frontier.append((count,-length,point))
        for _,_,point in sorted(frontier)[:3]:
            add("recover:survey:"+str(point),"explore",
                "Survey an unvisited reachable farm area for real work",
                {"tile":point},25,"recovery","recover:survey")
    if progress_policy.enabled(s) and loc not in ("Farm","FarmHouse") and t<2030 and energy>18:
        travel("Farm","Recover at the verified farm work zone if no local work remains",35,"recovery","recover:farm")
    if s.get("navigationVersion",0)>=2 and not s.get("goalVersion") and t<2200 and energy>=15:
        # Recovery is not exploration. A north entrance may be far from all
        # productive local observations despite the map being the player's farm.
        if loc=="Farm":
            doors=[q for q in journey.targets_from(s) if q.kind=="door" and q.destination=="FarmHouse"]
            stands=[p for q in doors for p in journey.approach_stands(s,q)]
            if stands and min(manhattan(pos,p) for p in stands)>10:
                add("recovery:homestead","recover","Return to the verified farmhouse work zone, clearing only real route obstructions when needed",
                    {"goal":"FarmHouse"},40,"recovery","recover:homestead")
        elif loc!="FarmHouse" and journey.allowed_location(loc):
            travel("Farm","Resume work on the owned farm instead of waiting in a failed exploration area",25,"recovery","recover:farm")
    if not strategic and farm_first and farmfirst.stage(s,profile)=="early" and loc=="Farm" and 600<=t<1830 and energy>=30 and not any(o.family in ("crops",
        "clearing") and o.kind!="wait" for o in out):
        scouts=sum(v for k,v in attempts.items() if isinstance(k,str) and "farm_scout:" in k)
        if scouts<5:
            reachable=agency.reachable_distances(s,g,pos,10)
            candidates=[q for q,length in reachable.items() if 5<=length<=10 and (loc,q) not in seen and
                        any(g.cell((q[0]+dx,q[1]+dy))=="?" for dx,dy in agency.DIRECTIONS)]
            for q in sorted(candidates,key=lambda q:((behavior.areas[(loc,q[0]//5,q[1]//5)] if behavior else 0),-reachable[q],q))[:2]:
                add("farm_scout:"+str(q),"explore","Survey a new reachable farm sector for actual clearable obstacles or usable soil",{"tile":q},55,"clearing","farm_survey:"+str(q))
    if farm_first and farmfirst.stage(s,profile)=="early" and loc not in ("Farm","FarmHouse") and t<2030:
        travel("Farm","Return to the main farm-development objective",75,"clearing","farm_foundation")
    if strategic:
        crafting_policy.inject(s,g,profile,add,action)
        strategy.inject(s,g,profile,add,action,travel,out)
        if cognitive.enabled(s):cognitive.inject(s,g,profile,add,travel,out)
        projects.path_work(s,g,profile,add,action)
    add("wait","wait","Conserve resources until new opportunities or bedtime",score=5,family="rest")
    return result()

def shortlist(opts):
    # Limit by semantic activity, not generic 'life' (which used to hide NPCs,
    # shipping, repair and shopping behind many nearly identical debris rows).
    result=[]
    counts=Counter()
    ranked=sorted(opts,key=lambda o:(-o.score,o.id))
    for o in ranked:
        f=agency.family(o)
        cap=3 if f in ("resources","exploration") else 5
        if counts[f]>=cap:continue
        result.append(o)
        counts[f]+=1
        if len(result)>=22:break
    # Preserve at least one candidate from each available family when possible.
    for o in ranked:
        f=agency.family(o)
        if counts[f]:continue
        if len(result)>=22:
            replace=next((i for i in range(len(result)-1,-1,-1) if counts[agency.family(result[i])]>1),None)
            if replace is None:break
            counts[agency.family(result[replace])]-=1
            result[replace]=o
        else:result.append(o)
        counts[f]+=1
    return sorted(result,key=lambda o:(-o.score,o.id))

