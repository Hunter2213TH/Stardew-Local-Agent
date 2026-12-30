"""V1.0 life actions: read current state, approve one bounded action, verify result."""
from __future__ import annotations
from contextlib import closing
from dataclasses import dataclass
import json
import os
import sqlite3
import time
import uuid
import agent
import audit
from farming import FarmController, FarmDriver, adjacent_path, item_at
from navigation import Grid, NavigationStop, tile_of, manhattan, wait_for_arm
from journey import TravelController, date_key, LOCATIONS
from memory import save_key, DB_PATH

REQUEST=agent.DATA_DIR/"life_action.json"

def world(s,fresh=True):
    w=s.get("world")
    if s.get("bridgeVersion")!=10 or not isinstance(w,dict) or w.get("location")!=s.get("location"):
        raise NavigationStop("Install bridge v1.0. Live world data unavailable: "+str(s.get("worldError") or ""))
    if fresh and not -500<=agent.unix_ms()-w.get("sampledAt",0)<=2000:
        raise NavigationStop("World data stale")
    return w

def rows(w,key):
    v=w.get(key)
    if not isinstance(v,list):
        return []
    return [i for i in v if isinstance(i,dict)]

def get_state(ready=True):
    until=time.monotonic()+60
    print("Waiting for bridge v1.0 and loaded single-player save...",flush=True)
    while time.monotonic()<until:
        s=agent.read_state()
        if s and s.get("bridgeVersion")==10 and s.get("location") and (s.get("ready") or not ready):
            try:
                world(s)
                save_key(s)
            except (NavigationStop,ValueError):
                time.sleep(.15)
                continue
            return s
        time.sleep(.15)
    raise NavigationStop("No v1.0 live state. Check SMAPI bridge, save and menus.")

def qid(value):
    if isinstance(value,(str,int)) and str(value):
        v=str(value)
        return v if v.startswith("(") else "(O)"+v
    return None

def delivery_jobs(s):
    w=world(s)
    jobs=[]
    for q in rows(w,"quests"):
        item=qid(q.get("item"))
        n=q.get("count")
        if (q.get("kind")!="ItemDeliveryQuest" or q.get("completed") is not False
            or not q.get("id") or not q.get("target") or not item or type(n) is not int or n<1):
            continue
        candidates=[i for i in s.get("toolbar",[]) if i and i.get("id")==item and i.get("count",0)>=n]
        npc=next((p for p in rows(w,"npcs") if p.get("id")==q["target"]),None)
        jobs.append((q,candidates[0] if candidates else None,npc))
    return jobs

def delivery_reserved(s):
    w=world(s)
    if not isinstance(w.get("quests"),list):return {None}
    return {qid(q.get("item")) for q in rows(w,"quests")
             if q.get("kind")=="ItemDeliveryQuest" and q.get("completed") is not True}

def bundle_reserved(s):
    data=s.get("bundleReserve") or {}
    if data.get("complete") is True:return set()
    if s.get("realtimeVersion")==1 and (not data or data.get("source")=="unavailable"):
        import game_data
        # Conservative fallback only; these are standard rather than remixed bundles.
        return {i["id"] for row in game_data.rows(game_data.WIKI,"bundles")
                for i in row["facts"].get("items",[]) if isinstance(i.get("id"),str)}
    return {i["id"] for i in data.get("items",[]) if isinstance(i,dict) and isinstance(i.get("id"),str)}

def reserved_items(s):
    return delivery_reserved(s)|bundle_reserved(s)

def count_item(s,ident):
    return sum(i.get("count",0) for i in s.get("inventory",[]) if isinstance(i,dict) and i.get("id")==ident)

def relation(s,npc):
    return next((i for i in rows(world(s,fresh=False),"relationships") if i.get("id")==npc),{})

def npc_candidates(s):
    w=world(s)
    result=[]
    for n in rows(w,"npcs"):
        if not isinstance(n.get("id"),str) or type(n.get("x")) is not int or type(n.get("y")) is not int:continue
        result.append((n,relation(s,n["id"])))
    return result

def record(s,action,target,outcome,detail="",path=DB_PATH):
    path=audit.memory_db(path)
    path.parent.mkdir(parents=True,exist_ok=True)
    with closing(sqlite3.connect(path,timeout=2)) as db, db:
        db.execute("""CREATE TABLE IF NOT EXISTS life_events_v1(save_key TEXT,date TEXT,location TEXT,
          action TEXT,target TEXT,outcome TEXT,detail TEXT,at INTEGER)""")
        db.execute("INSERT INTO life_events_v1 VALUES(?,?,?,?,?,?,?,?)",
            (save_key(s),date_key(s),s["location"],action,str(target)[:120],outcome,str(detail)[:300],agent.unix_ms()))

@dataclass(frozen=True)
class Action:
    name:str
    tile:tuple[int,int]
    slot:int
    item_id:str
    npc:str=""
    quest_id:str=""
    stack:int=0
    object_id:str=""

def matches(s,a):
    # Scoped import: avoids an existing dependency cycle.
    import production
    w=world(s)
    i=item_at(s,a.slot)
    if not i or i.get("id")!=a.item_id or i.get("count",0)<1:return False
    if a.name in ("machine_load","machine_collect"):
        return production.matches(s,a)
    if a.name in ("talk","gift","deliver","romance"):
        if not any(n["id"]==a.npc and (n["x"],n["y"])==a.tile for n in rows(w,"npcs")):return False
        if a.name=="talk":return i.get("tool") is True or i.get("kind") in ("hoe","watering_can")
        if a.name=="romance":
            r=relation(s,a.npc)
            return i.get("id")=="(O)458" and r.get("status")=="Friendly" and (r.get("points") or 0)>=2000 and any(n["id"]==a.npc and n.get("datable") is True for n in rows(w,
                "npcs")) and a.item_id not in reserved_items(s) and None not in reserved_items(s)
        if a.name=="gift":
            r=relation(s,a.npc)
            taste=next((t.get("taste") for n in rows(w,"npcs") if n.get("id")==a.npc for t in n.get("gifts",[]) if t.get("slot")==a.slot and t.get("id")==a.item_id),None)
            return (i.get("gift") is True and taste in (0,2) and r.get("giftsToday")==0 and type(r.get("giftsWeek")) is int
                and r["giftsWeek"]<2 and a.item_id not in reserved_items(s) and None not in reserved_items(s))
        return any(q.get("id")==a.quest_id and item and item["slot"]==a.slot and npc and npc["id"]==a.npc
                   for q,item,npc in delivery_jobs(s))
    if a.name=="parcel":
        return (s["location"]=="FarmHouse" and i.get("tool") is True and
                any((d.get("x"),d.get("y"))==a.tile and d.get("id")==a.object_id for d in rows(w,"parcels")))
    if a.name in ("service","forage"):
        return bool(i.get("tool") is True and any(
            (d.get("x"),d.get("y"))==a.tile and d.get("key" if a.name=="service" else "id")==a.object_id
            for d in rows(w,"services" if a.name=="service" else "forage")))
    if a.name=="place_useful":
        import crafting_policy,knowledge
        return crafting_policy.matches(s,knowledge.ACTIVE,a)
    if a.name=="place_path":
        import projects,knowledge
        rec=projects.recipes(s).get(a.object_id)
        return bool(projects.enabled(s) and knowledge.ACTIVE and rec and a.object_id in projects.PATH_RECIPES and rec["output"]==a.item_id and a.item_id not in reserved_items(s) and None not in reserved_items(s) and projects.safe_tile(s,
            Grid.parse(s),knowledge.ACTIVE,a.tile))
    if a.name=="place_surface":
        import gameplay_routines
        return any(i["slot"]==a.slot and i["id"]==a.item_id and (f["x"],f["y"])==a.tile and f["id"]==a.object_id for i,f in gameplay_routines.surface_options(s))
    if a.name=="place":
        if s.get("betaVersion"):
            import gameplay_routines
            if gameplay_routines.decoration_is_surface(i):return False
        if not isinstance(w.get("furniture"),list):return False
        if (s["location"]!="FarmHouse" and not (s.get("dailyVersion")==1 and s["location"]=="Farm")) or i.get("furnitureW")!=1 or i.get("furnitureH")!=1:return False
        if s["location"]=="Farm":
            from farming import plots_from
            import knowledge,homestead
            bed,aisle=homestead.plot_sets(knowledge.ACTIVE)
            if a.tile in bed|aisle or plots_from(s).get(a.tile,{}).get("kind") in ("crop","tilled","water_source"):return False
        return Grid.parse(s).free(a.tile) and not any((f.get("x"),f.get("y"))==a.tile for f in rows(w,"furniture"))
    if a.name=="eat":
        import daily
        return any(v["slot"]==a.slot and v["id"]==a.item_id for v in daily.food_choices(s)) and (s["energy"]<=35 or s.get("farmFirstVersion") and s["location"].startswith("UndergroundMine") and s["health"]<.45*s.get("maxHealth",
            100)) and Grid.parse(s).free(a.tile)
    if a.name=="fight":
        return s["location"].startswith("UndergroundMine") and i.get("toolType")=="MeleeWeapon" and s["health"]>=45 and any((v["x"],
            v["y"])==a.tile and v["id"]==a.object_id for v in (s.get("daily") or {}).get("monsters",[]))
    if a.name=="fish_cast":
        return s.get("dailyVersion")==1 and i.get("toolType")=="FishingRod" and s["energy"]>=12 and s["time"]<1740 and any((p["x"],p["y"])==a.tile for p in (s.get("daily") or {}).get("water",[]))
    if a.name=="retire_plot":
        from farming import plots_from
        return s["location"]=="Farm" and i.get("toolType")=="Pickaxe" and plots_from(s).get(a.tile,{}).get("kind")=="tilled" and s["energy"]>=12
    if a.name in ("mail","quest_board","mine_exit","mine_elevator","collect_product","feed_hay","pet_animal"):
        d=s.get("daily") or {}
        if a.name=="pet_animal":
            return i.get("tool") is True and any((p["x"],p["y"])==a.tile and p.get("id")==a.object_id and p.get("petted") is False for p in d.get("animals",[]))
        return (i.get("id")=="(O)178" if a.name=="feed_hay" else i.get("tool") is True) and any((p["x"],p["y"])==a.tile and p.get("kind")==a.name and p.get("id")==a.object_id for p in d.get("chores",
            []))
    if a.name=="place_chest":
        return (s.get("estateVersion")==1 and s["location"] in ("Farm","FarmHouse") and a.item_id=="(BC)130"
            and Grid.parse(s).free(a.tile) and not any((c.get("x"),c.get("y"))==a.tile for c in (s.get("estate") or {}).get("chests",[])))
    if a.name=="clear":
        return ((s["location"]=="Farm" or s.get("dailyVersion")==1 and (s["location"]=="Mine" or s["location"].startswith("UndergroundMine"))) and s["energy"]>=(12 if s.get("dailyVersion")==1 else 50) and s["time"]<(2450 if s.get("betaVersion") else 1740)
            and any((d.get("x"),d.get("y"))==a.tile and d.get("id")==a.object_id and d.get("tool")==i.get("toolType") and (i.get("upgradeLevel") or 0)>=d.get("requiredUpgrade",
                0) for d in rows(w,"debris")))
    if a.name=="ship":
        return (s["location"]=="Farm" and i.get("gift") is True and i["count"]==a.stack
                and a.item_id not in reserved_items(s) and None not in reserved_items(s)
                and isinstance(w.get("shipping"),dict)
                and any((t.get("x"),t.get("y"))==a.tile for t in rows(w,"shippingTargets")))
    return False

def verified(before,after,a):
    # A matching native authorization by itself is never proof of the outcome.
    # Scoped import: avoids an existing dependency cycle.
    import production
    w=world(after,fresh=False)
    delta=count_item(before,a.item_id)-count_item(after,a.item_id)
    if a.name in ("machine_load","machine_collect"):return production.verified(before,after,a)
    if a.name=="talk":
        return relation(after,a.npc).get("talked") is True and relation(before,a.npc).get("talked") is not True
    if a.name=="romance":
        return delta==1 and relation(before,a.npc).get("status")=="Friendly" and relation(after,a.npc).get("status")=="Dating"
    if a.name=="gift":
        b,r=relation(before,a.npc),relation(after,a.npc)
        return delta==1 and type(b.get("giftsToday")) is int and type(r.get("giftsToday")) is int and r["giftsToday"]>b["giftsToday"]
    if a.name=="deliver":
        qs=rows(w,"quests")
        return isinstance(w.get("quests"),list) and delta>0 and not any(q.get("id")==a.quest_id and q.get("completed") is not True for q in qs)
    if a.name=="parcel":
        return (isinstance(w.get("parcels"),list) and
                not any((d.get("x"),d.get("y"))==a.tile and d.get("id")==a.object_id for d in rows(w,"parcels")) and
                any(count_item(after,i["id"])>count_item(before,i["id"]) for i in after.get("inventory",[]) if i.get("id")))
    if a.name=="service":
        return after.get("menu") is not None
    if a.name=="forage":
        return count_item(after,a.object_id)>count_item(before,a.object_id) and not any(
            (d.get("x"),d.get("y"))==a.tile and d.get("id")==a.object_id for d in rows(w,"forage"))
    if a.name=="place_useful":
        return delta==1 and any((v.get("x"),v.get("y"))==a.tile and v.get("id")==a.item_id for v in rows(w,"objects"))
    if a.name=="place_path":
        import projects
        old,new=projects.floor_tiles(before),projects.floor_tiles(after)
        return delta==1 and old is not None and new is not None and a.tile not in old and a.tile in new
    if a.name=="place_surface":
        return delta==1 and any((f.get("x"),f.get("y"))==a.tile and f.get("id")==a.object_id and f.get("heldId")==a.item_id for f in rows(w,"furniture"))
    if a.name=="place":
        return delta==1 and any(f.get("id")==a.item_id and (f.get("x"),f.get("y"))==a.tile for f in rows(w,"furniture"))
    if a.name=="eat":
        return delta==1 and (after["energy"]>before["energy"] or before.get("farmFirstVersion") and after["health"]>before["health"])
    if a.name=="fight":
        old=[v for v in (before.get("daily") or {}).get("monsters",[]) if v.get("id")==a.object_id]
        new=[v for v in (after.get("daily") or {}).get("monsters",[]) if v.get("id")==a.object_id]
        return bool(old and (len(new)<len(old) or sum(v.get("health",0) for v in new)<sum(v.get("health",0) for v in old)))
    if a.name=="fish_cast":
        return (after.get("fishing") or {}).get("active") is True or (after.get("autoMenu") or {}).get("kind")=="fishing"
    if a.name=="retire_plot":
        f=after.get("farm") or {}
        return any((p["x"],p["y"])==a.tile and p.get("kind")=="diggable" for p in f.get("plots",[]))
    if a.name in ("mail","quest_board","mine_exit","mine_elevator"):return after.get("menu") is not None
    if a.name=="pet_animal":
        return any(p.get("id")==a.object_id and p.get("petted") is True for p in (after.get("daily") or {}).get("animals",[]))
    if a.name=="collect_product":
        return count_item(after,a.object_id)>count_item(before,a.object_id)
    if a.name=="feed_hay":
        return delta==1 and not any((p["x"],p["y"])==a.tile and p.get("kind")=="feed_hay" for p in (after.get("daily") or {}).get("chores",[]))
    if a.name=="place_chest":
        return delta==1 and any((c.get("x"),c.get("y"))==a.tile and c.get("regular") for c in (after.get("estate") or {}).get("chests",[]))
    if a.name=="clear":
        if not isinstance(w.get("debris"),list):return False
        left=next((d for d in rows(w,"debris") if (d.get("x"),d.get("y"))==a.tile),None)
        if left is None:return Grid.parse(after).free(a.tile)
        if (a.object_id.startswith("clump:") and left.get("id","").split(":")[:2]==a.object_id.split(":")[:2]) or (a.object_id.startswith("tree:") and left.get("id",
            "").startswith("tree:")) or (before.get("betaVersion") and a.object_id.startswith("grass:") and left.get("id",
            "").startswith("grass:")) or (before.get("dailyVersion")==1 and left.get("tool")=="Pickaxe" and left.get("id",
            "").split(":")[0]==a.object_id.split(":")[0]):
            old=next((d for d in rows(world(before,fresh=False),"debris") if (d.get("x"),d.get("y"))==a.tile and d.get("id")==a.object_id),None)
            if old and isinstance(old.get("health"),(float,int)) and isinstance(left.get("health"),(float,int)):
                return left["health"]<old["health"] or (old.get("stump") is False and left.get("stump") is True)
        return False
    if a.name=="ship":
        old=world(before,fresh=False).get("shipping")
        new=w.get("shipping")
        return isinstance(old,dict) and isinstance(new,dict) and delta>0 and new.get(a.item_id,0)-old.get(a.item_id,0)==delta
    return False

def send_request(payload):
    agent.write_request(REQUEST,payload)

def perform(s,a,approved=False):
    if not approved or not matches(s,a): raise NavigationStop("Action not approved or live precondition failed")
    print("Selected action:",a,flush=True)
    audit.emit("action_before",s,{"target":a.tile,"npc":a.npc,"item":a.item_id,"quest":a.quest_id,"object":a.object_id,"stack":a.stack},action=a.name,full=True)
    import autonomy_context as ac
    driver=ac.ACTIVE.driver if ac.ACTIVE is not None else FarmDriver()
    armed=wait_for_arm(s,driver)
    ctl=TravelController(driver,armed)
    ctl.home_only=s.get("dailyVersion")==1
    live=ctl.current()
    if not matches(live,a):raise NavigationStop("Action changed while awaiting approval")
    route=adjacent_path(Grid.parse(live),tile_of(live),a.tile)
    if live.get("navigationVersion",0)>=2:
        result=ctl.go_adjacent(a.tile)
        if not result.startswith("arrived"):raise NavigationStop(result)
    elif not route:raise NavigationStop("No reachable adjacent target. Stand closer.")
    elif len(route)>1:
        result=ctl.go(route[-1],{(n,a.tile) for n in [(a.tile[0]+1,a.tile[1]),(a.tile[0]-1,a.tile[1]),(a.tile[0],a.tile[1]+1),(a.tile[0],a.tile[1]-1)]})
        if not result.startswith("arrived"):raise NavigationStop(result)
    live=ctl.current()
    if not matches(live,a) or manhattan(tile_of(live),a.tile)!=1:raise NavigationStop("Target moved; no action")
    if not ctl.step(tile_of(live),tile_of(live)):raise NavigationStop("Player not centered")
    FarmController.select(ctl,item_at(live,a.slot))
    FarmController.aim(ctl,a.tile)
    before=ctl.current()
    if not matches(before,a):raise NavigationStop("Target/item changed")
    ident=uuid.uuid4().hex
    audit.emit("native_input_before",before,{"request_id":ident,"action":a.name,"target":a.tile,"item":a.item_id,"npc":a.npc,"quest":a.quest_id},full=True,action=a.name)
    send_request({"id":ident,"action":a.name,"source":before["location"],"session":ctl.session,
        "run":ac.ACTIVE.run if ac.ACTIVE is not None else None,
        "arm":ctl.arm,"date":date_key(before),"x":a.tile[0],"y":a.tile[1],"slot":a.slot,
        "itemId":a.item_id,"npc":a.npc,"questId":a.quest_id,"stack":a.stack,"objectId":a.object_id,"expiresAt":agent.unix_ms()+1800})
    scan=0x2E if a.name in ("place","place_path","place_useful","ship","clear","place_chest","fish_cast","retire_plot","feed_hay","fight") else 0x2D
    outcome="unconfirmed"
    detail="No matching game result"
    try:
        ctl.current()
        try:
            driver.send(scan)
            time.sleep(.4 if a.name=="fish_cast" else .05)
        finally:driver.send(scan,release=True)
        end=time.monotonic()+(10 if a.name=="clear" else 5)
        while time.monotonic()<end:
            after=agent.read_state()
            import autonomy_context as ac
            if ac.ACTIVE:ac.current(after,driver)
            if after and after.get("session")==ctl.session and after.get("location")==before["location"] and date_key(after)==date_key(before) and save_key(after)==ctl.key:
                ack=after.get("lifeStatus") or {}
                if ack.get("id")==ident:
                    if ack.get("phase")=="rejected":
                        detail=str(ack.get("reason"))
                        break
                    if ack.get("phase")=="authorized":
                        try:
                            if verified(before,after,a):
                                outcome="fish_pending" if a.name=="fish_cast" else "confirmed"
                                detail="Observed actual game result"
                                break
                        except NavigationStop:pass
                        if after.get("menu") and a.name in ("talk","gift","deliver","romance","eat","mail","quest_board","mine_exit","mine_elevator"):
                            detail="Dialogue opened; native interaction result still pending"
                            if audit.ACTIVE:
                                outcome="dialogue_pending"
                                break
            time.sleep(.12)
    finally:
        REQUEST.unlink(missing_ok=True)
    record(before,a.name,a.npc or a.tile,outcome,detail)
    audit.emit("action_after",agent.read_state() or before,{"target":a.tile,"npc":a.npc,"item":a.item_id,"quest":a.quest_id,"detail":detail},action=a.name,outcome=outcome,full=True)
    print(outcome.upper(),a.name,detail,flush=True)
    print("Observer will evaluate the next live menu or activity." if audit.ACTIVE else "F9 disarms. If any menu or dialogue opened, handle it manually. No blind retries.")
    return outcome

def safe_offer(s,row,max_spend,reserve=100):
    if s.get("bridgeVersion")!=10 or s.get("menu")!="ShopMenu":return None
    for o in s.get("shop") or []:
        if (isinstance(o,dict) and o.get("row")==row and isinstance(o.get("id"),str)
            and type(o.get("price")) is int and 0<o["price"]<=max_spend
            and type(o.get("stock")) is int and o["stock"]>0 and s.get("money",0)-o["price"]>=max(100,reserve)):
            return o
    return None

def shop():
    s=get_state(ready=False)
    if s.get("menu")!="ShopMenu":
        print("Open the normal seed shop menu yourself, then run this option again. No control.")
        return
    print("Visible supported gold-priced seed offers:",json.dumps(s.get("shop"),ensure_ascii=False,indent=2))
    print("Money:",s["money"],"Minimum balance 100g. This buys exactly one seed via the live menu.")
    row=int(input("Visible row number (as shown above): "))
    cap=int(input("Maximum gold to spend: "))
    if cap<=0:raise NavigationStop("No spending approved")
    offer=safe_offer(s,row,cap)
    if not offer:raise NavigationStop("No supported matching offer within the budget")
    print("One",offer["name"],"at",offer["price"],"g; balance after:",s["money"]-offer["price"])
    if input("Type BUY to approve: ").strip()!="BUY":return
    ident=uuid.uuid4().hex
    send_request({"id":ident,"action":"buy_seed","session":s["session"],"source":s["location"],
        "date":date_key(s),"row":row,"itemId":offer["id"],"price":offer["price"],
        "maxSpend":cap,"money":s["money"],"reserve":100,"expiresAt":agent.unix_ms()+40000})
    print("Return to the unchanged shop menu and physically press F7 within 40 seconds. No Shift/Ctrl. F9 cancels.",flush=True)
    try:
        end=time.monotonic()+42
        while time.monotonic()<end:
            a=agent.read_state()
            if a and a.get("session")==s["session"] and save_key(a)==save_key(s) and a.get("location")==s["location"]:
                ack=a.get("lifeStatus") or {}
                if ack.get("id")==ident:
                    if ack.get("phase")=="rejected":
                        print("Rejected:",ack.get("reason"))
                        return
                    if (s["money"]-a.get("money",s["money"])==offer["price"]
                        and count_item(a,offer["id"])-count_item(s,offer["id"])==1):
                        record(s,"buy_seed",offer["id"],"confirmed",str(offer["price"]))
                        print("CONFIRMED purchase: 1",offer["name"])
                        return
            time.sleep(.12)
        print("Purchase not verified; inspect game. No retry.")
    finally:REQUEST.unlink(missing_ok=True)

def project_confirmation(s):
    """Explicitly approve the game's quoted upgrade/repair; no guessed cost."""
    prompt=s.get("projectPrompt")
    if not isinstance(prompt,dict) or prompt.get("kind") not in ("house_upgrade","bridge_repair"):
        print("No supported exact Yes/No project prompt. Use the game's own menu.")
        return
    if s.get("menu")!="DialogueBox" or type(prompt.get("token")) is not int:
        raise NavigationStop("Project dialogue unavailable")
    print("Live project:",prompt["kind"],"Question:",prompt["key"],"Current gold:",s["money"])
    print("Read the quote and material costs on the ACTUAL game screen. This may consume items/gold and change the farm.")
    print("Only continue if you explicitly accept the full displayed quote; it is not independently priced by the agent.")
    if input("Type PROJECT to approve that exact displayed quote: ").strip()!="PROJECT":return
    ident=uuid.uuid4().hex
    send_request({"id":ident,"action":prompt["kind"],"session":s["session"],"source":s["location"],
        "date":date_key(s),"questionKey":prompt["key"],"token":prompt["token"],"money":s["money"],
        "expiresAt":agent.unix_ms()+40000})
    print("Return to unchanged project question; physically press F7 within 40 seconds. F9 cancels.",flush=True)
    before=world(s,fresh=False)
    until=time.monotonic()+45
    try:
        while time.monotonic()<until:
            a=agent.read_state()
            if a and a.get("session")==s["session"] and save_key(a)==save_key(s) and a.get("location")==s["location"]:
                ack=a.get("lifeStatus") or {}
                if ack.get("id")==ident:
                    if ack.get("phase")=="rejected":
                        print("Rejected:",ack.get("reason"))
                        return
                    w=world(a,fresh=False)
                    if prompt["kind"]=="house_upgrade":
                        done=(type(w.get("houseUpgradeDays")) is int and w["houseUpgradeDays"]>0
                            and w["houseUpgradeDays"]!=before.get("houseUpgradeDays")) or (
                            type(w.get("houseLevel")) is int and type(before.get("houseLevel")) is int and w["houseLevel"]>before["houseLevel"])
                    else:
                        done=(w.get("repairs") or {}).get("beachBridge") is True and (before.get("repairs") or {}).get("beachBridge") is False
                    if done:
                        record(s,prompt["kind"],prompt["key"],"confirmed")
                        print("CONFIRMED project state changed:",prompt["kind"])
                        return
            time.sleep(.15)
        print("Project result not verified. Check real game; no further input.")
    finally:REQUEST.unlink(missing_ok=True)
