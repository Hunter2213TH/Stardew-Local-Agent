"""Integrated V1.0 career director. Decisions are bounded choices, not raw commands."""
from __future__ import annotations
import argparse
from contextlib import closing
import json
import sqlite3
import urllib.request
import time
import agent
import life
import design
import worldtravel
import journey
import longrun as lr
import manager as m
from farming import plots_from, adjacent_path
from navigation import Grid, NavigationStop, tile_of, manhattan
from memory import Memory,save_key,DB_PATH

def inv_counts(s):
    out={}
    for i in s.get("inventory",[]):
        if isinstance(i,dict) and i.get("id"):
            out[i["id"]]=out.get(i["id"],0)+int(i.get("count",0))
    return out

def project_rows(s,reserve=100):
    w=life.world(s)
    inv=inv_counts(s)
    out=[]
    existing={b.get("type") for b in life.rows(w,"buildings")}
    for b in life.rows(w,"catalog"):
        if b.get("id") not in ("Coop","Big Coop","Deluxe Coop","Barn","Big Barn","Deluxe Barn","Silo","Well","Stable","Fish Pond","Shed","Big Shed","Mill","Shipping Bin"):continue
        cost=b.get("cost")
        if type(cost) is not int or cost<0:continue
        if b.get("from") and b["from"] not in existing:continue
        missing=[]
        unknown=b.get("materialsKnown") is False
        for mat in b.get("materials") or []:
            ident=life.qid(mat.get("id"))
            n=mat.get("count")
            if not ident or type(n) is not int:
                unknown=True
                continue
            if inv.get(ident,0)<n: missing.append({"id":ident,"name":mat.get("name",ident),"need":n-inv.get(ident,0)})
        out.append({"name":b["id"],"gold":cost,"gold_missing":max(0,cost+reserve-s["money"]),
            "materials_missing":missing,"materials_unknown":unknown,"size":[b.get("w"),b.get("h")],
            "build_days":b.get("days"),"upgrade_from":b.get("from"),"already_present":b["id"] in existing})
    return sorted(out,key=lambda p:(p["already_present"],p["gold_missing"]>0,bool(p["materials_missing"]),p["gold"]))

def prefs(s,path=DB_PATH):
    path.parent.mkdir(parents=True,exist_ok=True)
    with closing(sqlite3.connect(path,timeout=2)) as db,db:
        db.execute("CREATE TABLE IF NOT EXISTS life_goals_v1(save_key TEXT PRIMARY KEY, focus TEXT, npc TEXT, project TEXT)")
        p=db.execute("SELECT focus,npc,project FROM life_goals_v1 WHERE save_key=?",(save_key(s),)).fetchone()
    return dict(zip(("focus","npc","project"),p)) if p else {"focus":"balanced","npc":"","project":""}

def set_prefs(s,p,path=DB_PATH):
    prefs(s,path)
    with closing(sqlite3.connect(path,timeout=2)) as db,db:
        db.execute("INSERT OR REPLACE INTO life_goals_v1 VALUES(?,?,?,?)",(save_key(s),p["focus"],p["npc"],p["project"]))

def plan_options(s,p):
    w=life.world(s)
    options=[]
    if s.get("location")=="Farm" and s["time"]<lr.WORK_STOP and s["energy"]>=m.ENERGY_RESERVE+3:
        options.append({"id":"farm","why":"Care for crops and make bounded season-safe expansion."})
    if s["location"]=="FarmHouse" and s["time"]<1700 and s["energy"]>=15:
        options.append({"id":"outside","why":"Leave farmhouse and plan the next activity."})
    if s["time"]>=1800 and s["location"]!="FarmHouse" and s["energy"]>=15:
        options.append({"id":"home","why":"Return home before late-night cutoff; no sleep without explicit approval."})
    if s["time"]>=1800 and s["location"]=="FarmHouse":
        options.append({"id":"sleep_review","why":"Ask user to approve one night using P."})
    for n,r in life.npc_candidates(s):
        if r.get("talked") is True:continue
        if s["energy"]<15 or s["time"]>=2350:continue
        if manhattan(tile_of(s),(n["x"],n["y"]))>10:continue
        if not any(i and (i.get("tool") is True or i.get("kind")=="hoe") for i in s.get("toolbar",[])):continue
        if not adjacent_path(Grid.parse(s),tile_of(s),(n["x"],n["y"])):continue
        options.append({"id":"talk:"+n["id"],"why":"Talk once to nearby villager; no gift or relationship commitment.",
            "points":r.get("points"),"preferred":n["id"]==p["npc"]})
    for q,item,npc in life.delivery_jobs(s):
        if item and npc:
            options.append({"id":"review_delivery","why":"Exact delivery item and NPC are visible; use S for approval."})
            break
    if s["location"]=="Farm" and 800<=s["time"]<1400 and s["energy"]>=50:
        options.append({"id":"town","why":"Explore toward town to find villagers and stores."})
    options.append({"id":"review_projects","why":"Review building materials, upgrades, repairs and layout; no irreversible change."})
    return options[:16]

def fallback(options,p):
    ids=[o["id"] for o in options]
    if "home" in ids:return "home","Time to return home."
    if "sleep_review" in ids:return "sleep_review","Day is ready to finish with approval."
    if "review_delivery" in ids:return "review_delivery","A live delivery quest can be reviewed."
    preferred="talk:"+p.get("npc","")
    if preferred in ids and p["focus"]=="social":return preferred,"Preferred NPC is nearby."
    if p["focus"]=="social":
        for key in ids:
            if key.startswith("talk:"):return key,"Build a friendship through conversation."
    if p["focus"] in ("home","development") and "review_projects" in ids:
        return "review_projects","Review the preferred home/development project."
    if "farm" in ids:return "farm","Maintain productive farm."
    if "outside" in ids:return "outside","Start outside."
    for key in ids:
        if key.startswith("talk:"):return key,"Nearby conversation."
    return (ids[0] if ids else "review_projects"),"Review progress or choose the next permitted activity."

def decide(s,p,options,model=agent.MODEL):
    ids=[o["id"] for o in options]
    data={"date":life.date_key(s),"time":s["time"],"money":s["money"],"energy":s["energy"],
          "location":s["location"],"goals":p,
          "quests":[{k:q.get(k) for k in ("title","objective","daysLeft","completed")} for q in life.rows(life.world(s),"quests")[:12]],
          "allowed":options}
    schema={"type":"object","properties":{"choice":{"type":"string","enum":ids},"reason":{"type":"string","maxLength":200}},
            "required":["choice","reason"],"additionalProperties":False}
    payload={"model":model,"stream":False,"format":schema,"keep_alive":"15m",
        "options":{"temperature":.1,"num_ctx":4096,"num_predict":150},
        "messages":[{"role":"system","content":"Choose one allowed Stardew Valley activity. Prioritize existing crops, quest deadlines, the player's preferences, energy and bedtime. No arbitrary coordinates, purchases, gifts, relationship commitments or new actions. Return JSON."},
                        {"role":"user","content":json.dumps(data,ensure_ascii=False)}]}
    try:
        start=time.monotonic()
        req=urllib.request.Request("http://127.0.0.1:11434/api/chat",data=json.dumps(payload).encode(),headers={"Content-Type":"application/json"})
        with urllib.request.build_opener(urllib.request.ProxyHandler({})).open(req,timeout=30) as r: ans=json.loads(json.load(r)["message"]["content"])
        if not isinstance(ans,dict) or set(ans)!={"choice","reason"} or ans["choice"] not in ids or not isinstance(ans["reason"],str) or len(ans["reason"])>200:
            raise ValueError("Invalid model plan")
        print(f"Local planner latency: {time.monotonic()-start:.2f}s")
        return ans["choice"],ans["reason"]
    except (OSError,ValueError,KeyError,TypeError):
        return fallback(options,p)

def dashboard(s):
    w=life.world(s)
    p=prefs(s)
    print("CAREER DIRECTOR V1.0",life.date_key(s),s["time"],s["location"],"Energy",s["energy"],"Gold",s["money"])
    print("Your goals:",p)
    print("\nLIVE QUESTS")
    if w.get("quests") is None:print("Quest data unavailable; open your in-game journal.")
    for q in life.rows(w,"quests"):
        print(q.get("id"),q.get("title"),"|",q.get("objective"),"| days left",q.get("daysLeft"),"| completed",q.get("completed"))
    print("\nRELATIONSHIPS (actual points, no invented preferences)")
    for r in sorted(life.rows(w,"relationships"),key=lambda r:-(r.get("points") or 0))[:15]:
        print(r.get("id"),r.get("points"),r.get("status"),"gifts this week:",r.get("giftsWeek"))
    print("\nBUILDINGS / HOUSE",w.get("houseLevel"),"Upgrade days:",w.get("houseUpgradeDays"))
    for b in life.rows(w,"buildings"):print(b)
    print("\nPROJECTS (live base building data; final shop quote must be checked)")
    for b in project_rows(s)[:8]:print(b)
    print("\nCurrent location NPCs:",[n["id"] for n,r in life.npc_candidates(s)])
    opts=plan_options(s,p)
    choice,reason=decide(s,p,opts)
    print("AI RECOMMENDATION:",choice,"|",reason)
    return choice

def goals():
    s=life.get_state()
    p=prefs(s)
    dashboard(s)
    if input("Change persistent goals? Type YES or Enter to finish: ").strip()!="YES":return
    focus=input("Focus [balanced/farm/quests/social/home/development]: ").strip()
    if focus not in ("balanced","farm","quests","social","home","development"):focus="balanced"
    npc=input("Preferred NPC internal name (blank for automatic): ").strip()[:80]
    project=input("Target project/repair (blank for automatic): ").strip()[:150]
    set_prefs(s,{"focus":focus,"npc":npc,"project":project})
    print("Goals saved for this save. Plans use goals as guidance, not permission.")

def tool_for_talk(s):
    return next((i for i in s.get("toolbar",[]) if i and (i.get("kind")=="hoe" or i.get("tool") is True)),None)

def talk(s,n,approved=True):
    i=tool_for_talk(s)
    if not i:raise NavigationStop("Place a normal tool in the toolbar.")
    return life.perform(s,life.Action("talk",(n["x"],n["y"]),i["slot"],i["id"],npc=n["id"]),approved)

def autopilot():
    print("Director can replan up to THREE bounded tasks. Each action phase requires a fresh F9/F8 approval.")
    phases=int(input("How many decisions (1–3, Enter = 1): ").strip() or "1")
    if not 1<=phases<=3:raise NavigationStop("Director cap is 3 decisions.")
    used=set()
    for k in range(phases):
        s=life.get_state()
        p=prefs(s)
        options=[o for o in plan_options(s,p) if o["id"] not in used]
        if not options:break
        choice,why=decide(s,p,options)
        print(f"AI NEXT TASK {k+1}/{phases}:",choice,why)
        used.add(choice)
        if choice=="farm":
            g=Grid.parse(s)
            plots=plots_from(s)
            with Memory(s) as mem:
                mem.observe(s,plots)
                hint=mem.summary(s)
                plan=lr.build_plan(s,g,plots,hint)
                result=lr.run(s,g,plots,plan,mem,hint,"v1_director")
            if not result or result.get("status") not in ("complete","no_work"):
                print("Farm phase stopped or return incomplete; director ends.")
                break
        elif choice.startswith("talk:"):
            ident=choice.split(":",1)[1]
            n=next(n for n,r in life.npc_candidates(s) if n["id"]==ident)
            talk(s,n)
            print("Conversation phase ends here; no automatic dialogue dismissal.")
            break
        elif choice in ("home","outside","town"):
            worldtravel.travel(s,{"home":"FarmHouse","outside":"Farm","town":"Town"}[choice])
        else:
            print("Approval/review needed. Use S for quests, P for bedtime or W for projects. No automatic input.")
            break
        if k+1<phases:
            print("Replan from live state. F9/F8 required for next control phase.")
    print("Director session ended. F9 stops.")

def quest_hub():
    s=life.get_state()
    w=life.world(s)
    print("Active quest journal:")
    for q in life.rows(w,"quests"):
        print(q.get("id"),q.get("title"),q.get("objective"),"deadline days",q.get("daysLeft"),"complete",q.get("completed"))
    jobs=life.delivery_jobs(s)
    for i,(q,item,npc) in enumerate(jobs,1):
        print(i,q["title"],"target",q["target"],"item",q["item"],"quantity",q["count"],"toolbar ready",bool(item),"NPC here",bool(npc))
    ready=[(q,item,npc) for q,item,npc in jobs if item and npc]
    if not ready:
        print("No exact live item-delivery action is available. Follow journal objective or use X to travel, then return.")
        return
    for i,(q,item,npc) in enumerate(ready,1):print("Available delivery",i,q["title"],item["name"],"to",npc["name"])
    n=int(input("Choose available delivery number (0 cancels): "))
    if not 1<=n<=len(ready):return
    q,item,npc=ready[n-1]
    print("The game may consume",q["count"],"of",item["name"],"to complete",q["title"])
    if input("Type DELIVER to approve: ").strip()!="DELIVER":return
    life.perform(s,life.Action("deliver",(npc["x"],npc["y"]),item["slot"],item["id"],npc["id"],q["id"]),True)

def social():
    s=life.get_state()
    pairs=life.npc_candidates(s)
    if not pairs:
        print("No verified villager in this map. Use X to travel.")
        return
    for i,(n,r) in enumerate(pairs,1):print(i,n["name"],n["id"],n["x"],n["y"],"points",r.get("points"),"talked",r.get("talked"),"weekly gifts",r.get("giftsWeek"))
    n=int(input("Choose nearby NPC number (0 cancels): "))
    if not 1<=n<=len(pairs):return
    npc,r=pairs[n-1]
    act=input("Talk, Gift or cancel [T/G/Enter]: ").strip().upper()
    if act=="T":
        talk(s,npc)
        return
    if act!="G":return
    if r.get("giftsToday")!=0 or not isinstance(r.get("giftsWeek"),int) or r["giftsWeek"]>=2:
        print("Gift limit or relationship unknown; talk first.")
        return
    tastes={(t.get("slot"),t.get("id")):t.get("taste") for t in npc.get("gifts",[]) if isinstance(t,dict)}
    candidates=[i for i in s.get("toolbar",[]) if i and i.get("gift") is True and i["id"] not in life.reserved_items(s) and None not in life.reserved_items(s) and tastes.get((i["slot"],
        i["id"])) in (0,2)]
    candidates.sort(key=lambda i:tastes[(i["slot"],i["id"])])
    for i in candidates:print(i["slot"]+1,i["name"],i["count"],"loved" if tastes[(i["slot"],i["id"])]==0 else "liked")
    if not candidates:
        print("No ordinary non-quest gift in toolbar.")
        return
    slot=int(input("Gift toolbar number (0 cancels): "))-1
    i=next((i for i in candidates if i["slot"]==slot),None)
    if not i:return
    print("Give ONE",i["name"],"to",npc["name"],". Preference verified using the current game gift taste API.")
    if input("Type GIFT to approve: ").strip()!="GIFT":return
    life.perform(s,life.Action("gift",(npc["x"],npc["y"]),slot,i["id"],npc["id"]),True)

def projects():
    s=life.get_state(ready=False)
    w=life.world(s)
    if s.get("projectPrompt"):
        life.project_confirmation(s)
        return
    if not s.get("ready"):
        print("No verified supported project prompt; close the current menu and retry.")
        return
    print("Actual farmhouse level:",w.get("houseLevel"),"upgrade days:",w.get("houseUpgradeDays"))
    print("Existing structures / construction timers:",w.get("buildings"))
    print("Observed repair/unlock status (None = unknown):",w.get("repairs"))
    print("Base catalog costs and missing materials (inventory only; chests not included):")
    for b in project_rows(s):print(json.dumps(b,ensure_ascii=False))
    print("Repairs / unlocks: check actual quest objectives, then approach the relevant location/NPC.")
    for q in life.rows(w,"quests"):
        if q.get("completed") is not True:print(q.get("title"),":",q.get("objective"))
    print(('Set project goal in Q; X can travel to a verified carpenter route. For upgrades and bridge repair, open t'
        'he actual Yes/No quote and run W again for one physical F7 confirmation if the prompt is verified. Constr'
        'uction placement and other repairs use normal game UI manually. No invented prices or forced changes.'))
    if s["location"]!="Farm":return
    act=input("Preview a building footprint [B], clear one verified stone/twig [C], or Enter: ").strip().upper()
    if act=="B":
        choices=project_rows(s)
        for i,b in enumerate(choices,1):print(i,b["name"],b["size"])
        n=int(input("Project number (0 cancels): "))
        if not 1<=n<=len(choices):return
        b=choices[n-1]
        site=design.building_site(s,b)
        p=prefs(s)
        p["project"]=b["name"]
        set_prefs(s,p)
        if site:
            origin,tiles,aisle=site
            print("Proposed building top-left:",origin,"footprint",b["size"])
            design.print_layout(s,Grid.parse(s),plots_from(s),patch=tiles,aisle=aisle)
            print("Preview only — check Carpenter's actual building placement overlay and quote.")
        else:print("No safe, fully observed empty footprint here. Move to an open area and try.")
    elif act=="C":
        g=Grid.parse(s)
        d=[]
        for debris in life.rows(w,"debris"):
            t=(debris["x"],debris["y"])
            item=next((i for i in s.get("toolbar",[]) if i and i.get("toolType")==debris.get("tool")),None)
            if item and adjacent_path(g,tile_of(s),t):d.append((debris,item))
        for i,(d1,item) in enumerate(d,1):print(i,d1,"using",item["name"])
        if not d:return
        n=int(input("Choose one stone/twig to clear (0 cancels): "))
        if not 1<=n<=len(d):return
        d1,item=d[n-1]
        if input("Type CLEAR to approve one tool swing: ").strip()!="CLEAR":return
        life.perform(s,life.Action("clear",(d1["x"],d1["y"]),item["slot"],item["id"],object_id=d1["id"]),True)

def travel_menu():
    s=life.get_state()
    destinations=sorted(journey.LOCATIONS)
    for i,n in enumerate(destinations,1):print(i,n)
    i=int(input("Destination (0 cancels): "))
    if 1<=i<=len(destinations):worldtravel.travel(s,destinations[i-1])

def ship_menu():
    s=life.get_state()
    w=life.world(s)
    if s["location"]!="Farm":
        print("Stand outdoors on your farm near the shipping bin.")
        return
    if not isinstance(w.get("shipping"),dict) or not life.rows(w,"shippingTargets"):
        print("Live shipping bin API not verified; ship selected crops manually using normal game UI.")
        return
    items=[i for i in s.get("toolbar",[]) if i and i.get("gift") is True
        and i["id"] not in life.reserved_items(s) and None not in life.reserved_items(s)]
    for i in items:print(i["slot"]+1,i["name"],"stack",i["count"])
    if not items:
        print("No verified surplus produce in toolbar; do not sell quest materials.")
        return
    slot=int(input("Toolbar stack to ship (0 cancels): "))-1
    i=next((v for v in items if v["slot"]==slot),None)
    if not i:return
    g=Grid.parse(s)
    targets=[(t["x"],t["y"]) for t in life.rows(w,"shippingTargets")]
    targets=[t for t in targets if adjacent_path(g,tile_of(s),t)]
    if not targets:raise NavigationStop("No verified reachable shipping bin. Stand closer.")
    t=min(targets,key=lambda p:manhattan(tile_of(s),p))
    print("Approve shipping up to the entire stack:",i["name"],i["count"],"at",t)
    if input("Type SHIP to approve: ").strip()!="SHIP":return
    life.perform(s,life.Action("ship",t,slot,i["id"],stack=i["count"]),True)

def main():
    p=argparse.ArgumentParser()
    p.add_argument("mode",choices=["goals","auto","quests","social","layout","decor","projects","travel","shop","ship"])
    args=p.parse_args()
    modes={"goals":goals,"auto":autopilot,"quests":quest_hub,"social":social,"layout":design.farm_layout,
           "decor":design.home_decor,"projects":projects,"travel":travel_menu,"shop":life.shop,"ship":ship_menu}
    try:
        modes[args.mode]()
        return 0
    except (NavigationStop,ValueError,TypeError,KeyError,OSError,RuntimeError,sqlite3.Error) as e:
        print("V1.0 STOPPED:",e)
        print("F9 stops. No automatic retry.")
        return 1
    except KeyboardInterrupt:
        print("Cancelled. F9 stops.")
        return 130
    finally:
        try:life.REQUEST.unlink(missing_ok=True)
        except OSError:pass

if __name__=="__main__":raise SystemExit(main())
