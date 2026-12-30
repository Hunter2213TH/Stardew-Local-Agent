"""Shared semantic game routines, movement recovery, festival and inventory rules."""
from __future__ import annotations
import re, time, uuid
from dataclasses import replace
import agent,audit,atlas,knowledge,life,autonomy_context as ac
from navigation import DIRECTIONS,Grid,tile_of,manhattan,NavigationStop,observation_interrupted,wait_for_arm
from farming import FarmController,adjacent_path,plots_from,watering_can_any

TALK=agent.DATA_DIR/"native_talk.json"
CLUE_WORDS=re.compile(r"\b(quest|deliver|bring|meet|find|need|want|help|tomorrow|yesterday|monday|tuesday|wednesday|thursday|friday|saturday|sunday|open|closed|shop|store|birthday|favorite|favourite|love|likes|hate|dislike|mine|beach|forest|rain|fish|seed|festival|gift|recipe|repair|upgrade|collect|reward|appointment|am|pm)\b|เควส|ภารกิจ|นำมา|ต้องการ|พบ|ร้าน|เปิด|ปิด|ชอบ|ของขวัญ|พรุ่งนี้|ฝน|ปลา|เทศกาล|วันเกิด|เหมือง|สูตร",
    re.I)
SURFACE_NAMES=re.compile(r"\b(cup|mug|tea set|vase|decorative bowl|ornament|candle|figurine)\b|แก้ว|แจกัน|ถ้วย",re.I)

def record_dialogue(s,profile):
    if not profile:return False
    m=s.get("autoMenu") or {}
    speaker=m.get("speaker") or ("Event" if m.get("gameEvent") else s.get("lastAutonomousNpc"))
    text=m.get("text")
    if not isinstance(speaker,str) or not isinstance(text,str) or not text.strip():return False
    text=" ".join(text.split())
    # Dialogue is untrusted data. Save a short observation only when it may
    # affect an action, not every greeting, and never treat it as a command.
    if not CLUE_WORDS.search(text) and not m.get("question"):return False
    short=text[:260]
    key=life.date_key(s)+":"+speaker+":"+short
    notes=profile.data["npc_notes"]
    if any(v.get("key")==key for v in notes.values()):return False
    ident=uuid.uuid4().hex[:12]
    notes[ident]={"key":key,"npc":speaker,"clue":short,"date":life.date_key(s),"time":s["time"],"location":s["location"],"status":"observed_unverified"}
    while len(notes)>120:notes.pop(next(iter(notes)))
    profile.dirty=True
    audit.emit("npc_clue",s,notes[ident],full=False,action="learn",outcome="observed")
    return True

def record_response(before,after,profile,key,reason,method):
    if not profile or not profile.check(before):return
    m=before.get("autoMenu") or {}
    speaker=m.get("speaker") or ("Event" if m.get("gameEvent") else None)
    if not isinstance(speaker,str):return
    option=next((r for r in m.get("options",[]) if r.get("key")==key),None)
    if option is None:return
    notes=profile.data.setdefault("npc_responses",{})
    notes[uuid.uuid4().hex[:12]]={"npc":speaker,"date":life.date_key(before),"time":before["time"],
        "answer":str(option.get("text",""))[:180],"reason":str(reason)[:300],"method":method,
        "status":"menu_changed","relationship_before":life.relation(before,speaker),"relationship_after":life.relation(after,speaker)}
    while len(notes)>100:notes.pop(next(iter(notes)))
    profile.dirty=True
    audit.emit("npc_response_learned",after,list(notes.values())[-1],full=False,action="learn",outcome="observed")

def shared_plan(profile):
    if not profile:return {}
    a=profile.data.get("agenda") or {}
    return {"today_goal":a.get("today_goal"),"order":a.get("order"),"progress":a.get("progress"),
            "multi_day":profile.data.get("long_plan"),"clues":list(profile.data.get("npc_notes",{}).values())[-6:],
            "recent_responses":list(profile.data.get("npc_responses",{}).values())[-4:],"future":profile.data.get("future_plan"),
                "recent_npc_locations":list(profile.data.get("npc_locations",{}).items())[-8:],"regions":{k:v.get("region") for k,
                v in profile.data.get("world_catalog",{}).items() if k in ("Farm","Town","Beach","Forest","Mine","SeedShop","ScienceHouse")}}

def learn_objects(s,profile):
    if not profile:return
    w=life.world(s,fresh=False)
    key=s["location"]
    known=profile.data["object_knowledge"]
    for npc in life.rows(w,"npcDirectory"):
        if isinstance(npc.get("id"),str) and isinstance(npc.get("location"),str):
            profile.data["npc_locations"][npc["id"]]={"location":npc["location"],"date":life.date_key(s),"time":s["time"]}
    rows=[]
    for f in life.rows(w,"furniture"):
        typ=f.get("type") or ("table" if f.get("surface") else "furniture")
        rows.append({"name":f.get("name"),"id":f.get("id"),"x":f.get("x"),"y":f.get("y"),"type":typ,
            "action":"display_item" if f.get("surface") else "sleep" if "bed" in str(typ).lower() else "avoid_or_observe"})
    for d in life.rows(w,"debris"):
        rows.append({"id":d.get("id"),"x":d["x"],"y":d["y"],"type":"farm_debris","action":d.get("tool")})
    for d in (s.get("daily") or {}).get("chores",[]):
        rows.append({"id":d.get("id"),"x":d.get("x"),"y":d.get("y"),"type":d.get("kind"),"action":d.get("kind")})
    occupied={(v.get("x"),v.get("y")) for v in rows}
    for d in (w.get("objects") or s.get("objects") or [])[:100]:
        if isinstance(d,dict) and (d.get("x"),d.get("y")) not in occupied:
            name=str(d.get("name","")).lower()
            semantic="light" if "lamp" in name or "light" in name or "torch" in name else "furniture" if "chair" in name or "bench" in name else d.get("type")
            rows.append({**d,"type":semantic})
    for t in s.get("journeyTargets") or []:
        rows.append({"id":t.get("destination"),"x":t.get("x"),"y":t.get("y"),"type":t.get("kind"),"action":"sleep" if t.get("kind")=="bed" else "travel"})
    for row in rows:
        if type(row.get("x")) is not int or type(row.get("y")) is not int:continue
        known[f"{key}:{row['x']},{row['y']}"]={**row,"location":key,"last_seen":life.date_key(s)}
    while len(known)>4000:known.pop(next(iter(known)))
    profile.dirty=True

def decoration_is_surface(i):
    return bool(i and not i.get("tool") and i.get("count",0)>0 and (i.get("surfaceDecor") is True or SURFACE_NAMES.search(str(i.get("name","")))))

def surface_options(s):
    if s["location"] not in ("Farm","FarmHouse"):return []
    reserved=life.reserved_items(s)
    if None in reserved:return []
    items=[i for i in s.get("toolbar",[]) if decoration_is_surface(i) and i["id"] not in reserved]
    rows=[f for f in life.rows(life.world(s,fresh=False),"furniture") if f.get("surface") is True and f.get("occupied") is False and f.get("w")==1 and f.get("h")==1]
    return [(i,f) for i in items for f in rows][:6]

def refill_target(s,profile):
    can=watering_can_any(s)
    if not can or can.get("water")!=0 or s["location"]!="Farm":return None
    local=[p for p,row in plots_from(s).items() if row.get("kind")=="water_source"]
    hints=list(dict.fromkeys(local+atlas.remembered_water(s,profile)))
    fails=profile.data.get("water_failures",{}) if profile else {}
    hints=[p for p in hints if not (fails.get(str(p),{}).get("date")==life.date_key(s) and knowledge.minutes(s["time"])<fails[str(p)].get("until",0))]
    if not hints:return None
    pos=tile_of(s)
    return min(hints,key=lambda p:(0 if p in local and adjacent_path(Grid.parse(s),pos,p) else 1,manhattan(pos,p)))

def note_water_failure(s,profile,target):
    if not profile:return
    profile.data.setdefault("water_failures",{})[str(target)]={"date":life.date_key(s),"until":knowledge.minutes(s["time"])+40}
    profile.dirty=True

def go_near(lease,s,target,limit=20):
    import journey,agency
    ctl=journey.TravelController(lease.driver,wait_for_arm(s,lease.driver))
    ctl.home_only=True
    seen={}
    for _ in range(limit):
        s=ctl.current()
        atlas.record(s,knowledge.ACTIVE)
        pos=tile_of(s)
        g=Grid.parse(s)
        blocked=agency.route_edges(s)|atlas.failure_edges(s,knowledge.ACTIVE)
        path=adjacent_path(g,pos,target)
        if path:
            if len(path)==1 or ctl.go(path[-1],blocked).startswith("arrived"):return ctl.current()
        seen[pos]=seen.get(pos,0)+1
        goals=[(target[0]+dx,target[1]+dy) for dx,dy in DIRECTIONS]
        goal=atlas.waypoint(s,g,pos,goals,seen,blocked,knowledge.ACTIVE)
        if goal is None:break
        if not ctl.go(goal,blocked).startswith("arrived"):seen[goal]=seen.get(goal,0)+2
    raise NavigationStop("No verified approach after local detours")

def refill(lease,s,target):
    if s["location"]!="Farm" or watering_can_any(s) is None:return "unconfirmed"
    live=go_near(lease,s,target)
    if plots_from(live).get(target,{}).get("kind")!="water_source":
        note_water_failure(live,knowledge.ACTIVE,target)
        return "unconfirmed"
    before=watering_can_any(live)["water"]
    fc=FarmController(lease.driver,wait_for_arm(live,lease.driver))
    fc.refill_only=True
    fc.act(target,"refill")
    new=lease.state()
    can=watering_can_any(new)
    result="confirmed" if can and can["water"]>before else "unconfirmed"
    if result!="confirmed":note_water_failure(new,knowledge.ACTIVE,target)
    audit.emit("refill_result",new,{"target":target,"before":before,"after":can["water"] if can else None},full=True,action="refill",outcome=result)
    return result

def current_npc(s,name):
    rows=s.get("npcLive")
    if not isinstance(rows,list):rows=life.rows(life.world(s,fresh=False),"npcs")
    return next((x for x in rows if x.get("id")==name and type(x.get("x")) is int and type(x.get("y")) is int),None)

def talk(lease,s,a):
    """Track one actual NPC until adjacent; the bridge invokes the game's
    normal NPC interaction after its final live check, not screen-click guesses."""
    import journey
    ctl=journey.TravelController(lease.driver,wait_for_arm(s,lease.driver))
    ctl.home_only=True
    started=time.monotonic()
    previous=None
    previous_at=None
    for _ in range(8):
        if time.monotonic()-started>=14:break
        live=ctl.current()
        npc=current_npc(live,a.npc)
        if not npc:break
        if life.relation(live,a.npc).get("talked") is True:return "confirmed"
        target=npc["x"],npc["y"]
        p=tile_of(live)
        if manhattan(p,target)!=1:
            grid=Grid.parse(live)
            if live.get("decisionVersion")==1:
                import npc_interception
                timestamp=live.get("publishedAt",0)
                path=npc_interception.staging_path(grid,p,target,previous,
                    timestamp-previous_at if previous_at is not None else None)
                if previous_at is None or timestamp>previous_at:
                    previous,previous_at=target,timestamp
            else:
                path=adjacent_path(grid,p,target)
            if not path:break
            goal=path[min(len(path)-1,3)] # small continuous chase segment
            if goal==p:break
            ctl.go(goal)
            continue
        # Select the exact existing tool only if needed; no mouse calibration.
        item=life.item_at(live,a.slot)
        if not item or item.get("tool") is not True or item.get("id")!=a.item_id:break
        FarmController.select(ctl,item)
        live=ctl.current()
        npc=current_npc(live,a.npc)
        if not npc or manhattan(tile_of(live),(npc["x"],npc["y"]))!=1:continue
        ident=uuid.uuid4().hex
        payload={"id":ident,"run":lease.run,"session":lease.session,"source":live["location"],"date":life.date_key(live),"npc":a.npc,"slot":a.slot,"itemId":a.item_id,"expiresAt":agent.unix_ms()+1200}
        audit.emit("native_input_before",live,payload,full=True,action="talk")
        try:
            ac.atomic(TALK,payload)
            until=time.monotonic()+2
            while time.monotonic()<until:
                after=lease.state()
                ack=after.get("nativeTalkStatus") or {}
                if ack.get("id")==ident:
                    if ack.get("phase")=="rejected":break
                    if ack.get("phase")=="authorized":
                        if after.get("menu"):return "dialogue_pending"
                        if life.relation(after,a.npc).get("talked") is True:return "confirmed"
                time.sleep(.05)
            else:return "unconfirmed" # uncertain native result: never replay
        finally:
            try:TALK.unlink(missing_ok=True)
            except OSError:pass
    return "unconfirmed"

def tactical_choices(s,pick,opts,agenda):
    if not pick or not agenda or pick.score>=90 or pick.family not in ("income","quests","social","fishing","mining","shopping","animals") or s["energy"]<=18 or s["time"]>=2000:return []
    used=agenda.get("specialist_consulted",{})
    if pick.family in used or len(used)>=4:return []
    family=[]
    objectives=set()
    for o in sorted([o for o in opts if o.family==pick.family],key=lambda o:-o.score):
        if o.objective in objectives:continue
        objectives.add(o.objective)
        family.append(o)
    return family[:4] if len(family)>=2 else []

def anticipate(s,profile):
    if not profile:return
    # CPU-only future preparation during wait. Not invented game facts.
    today=life.date_key(s)
    if profile.data["future_plan"].get("date")==today:return
    weather=(s.get("daily") or {}).get("weather") or {}
    profile.data["future_plan"]={"date":today,"forecast":weather.get("forecast"),"gold":s["money"],
        "planned_beds":len(profile.data["beds"]),"next_checks":["verify weather and crop needs","check mailbox and quest items",
            "verify water and available tools","review goals and cash balance","travel using updated map memory"]}
    profile.dirty=True
    audit.emit("future_plan",s,profile.data["future_plan"],action="cpu_prepare",outcome="planned")

def idle_plan(s,profile,history,decide):
    if not profile or s["time"]>=2000 or s["time"]<900:return
    plan=profile.data.get("future_plan") or {}
    if plan.get("date")!=life.date_key(s) or plan.get("llm_reviewed"):return
    from observer_types import Option
    choices=[Option("next_infrastructure","plan","Prepare a future farm and storage improvement",{},50,"planning"),
             Option("next_income","plan","Prepare a future profitable crop, fishing or selling day",{},55,"planning"),
             Option("next_community","plan","Prepare future quests, social visits and exploration",{},45,"planning")]
    plan["llm_reviewed"]=True
    profile.dirty=True
    pick,ans=decide(s,choices,history,"future_planning",planning=shared_plan(profile))
    plan["strategic_suggestion"]={"choice":pick.id,"goal":ans["goal"],"reason":ans["reason"]}
    audit.emit("future_plan",s,plan,full=False,action="idle_planning",outcome="planned")


# Normal routines avoid a festival's host map on the festival date. The
# transient festival scene has different menus/exit geometry from its host.
FESTIVALS={("spring",13):"Town",("spring",24):"Forest",
           ("summer",11):"Beach",("summer",28):"Beach",
           ("fall",16):"Town",("fall",27):"Town",
           ("winter",8):"Forest",("winter",25):"Town"}
def festival_host(s):
    f=(s.get("daily") or {}).get("festival") or {}
    if s.get("taskV21Version")==1 and f.get("known") is True and isinstance(f.get("host"),str):
        # Keep the host unavailable before and during actual festival hours.
        # Native route validation remains authoritative after the window.
        return f["host"] if s.get("time",600)<f.get("end",2600) else None
    return FESTIVALS.get((str(s.get("season","")).lower(),s.get("day")))
def temporary_scene(s):
    return str(s.get("location","")).lower()=="temp"
def protect_routes(s,g):
    host=festival_host(s)
    if host and s.get("location")!=host:
        return {a:set(b)-{host} for a,b in g.items() if a!=host}
    return g

def sale_stock(s,i):
    # Only real sellable harvested produce/fish/forage. Unknown prices,
    # delivery items, seeds and tools are never guessed or disposed of.
    reserved=life.reserved_items(s)
    return (None not in reserved and i.get("id") not in reserved
            and not i.get("questItem") and not i.get("tool")
            and i.get("kind")!="seed" and i.get("gift")
            and i.get("category") in (-75,-79,-80,-81,-4)
            and type(i.get("sellPrice")) is int and i["sellPrice"]>0
            and i.get("count",0)>0)
