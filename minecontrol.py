"""Fast, bounded normal-mine state machine. Commands use live game actions only."""
import time,uuid,math
from dataclasses import asdict
import agent,life,daily,journey,atlas,agency,knowledge,navengine,farmfirst,audit,autonomy_context as ac
from navigation import Grid,tile_of,manhattan,DIRECTIONS,NavigationStop,ObservationInterrupted,wait_for_arm,astar
import career
import minebrain

PATH=agent.DATA_DIR/"mine_action.json"

def live(s):
    m=s.get("mineLive")
    return m if isinstance(m,dict) and m.get("location")==s.get("location") and isinstance(m.get("monsters"),list) else {}
def fresh(s):
    m=live(s)
    return bool(m and -500<=agent.unix_ms()-m.get("sampledAt",0)<=550)
def monsters(s):
    return [m for m in live(s).get("monsters",[]) if isinstance(m,dict) and m.get("health",0)>0 and isinstance(m.get("id"),str)]
def distance(s,m):
    if all(type(v) in (int,float) for v in (s.get("feetX"),s.get("feetY"),m.get("px"),m.get("py"))):
        return math.hypot(s["feetX"]-m["px"],s["feetY"]-m["py"])
    return 64*manhattan(tile_of(s),(m["x"],m["y"]))
def near(s,r=256):
    return sorted((m for m in monsters(s) if distance(s,m)<=r),key=lambda m:distance(s,m))
def sword(s):
    return next((i for i in s.get("toolbar",[]) if i and i.get("toolType")=="MeleeWeapon"),None)
def risk(s,p):
    row=farmfirst.session(s,p,create=False)
    hp=s["health"]/farmfirst.max_health(s)
    enemies=near(s,210)
    if not fresh(s):return "Fresh threat observation unavailable"
    if farmfirst.stage(s,p)=="early":return "Farm foundation is unfinished"
    if row.get("status") in ("retreat","closed"):return row.get("reason","Retreat already committed")
    if not sword(s):return "No combat weapon"
    if hp<=.45 or s["health"]<=25:return "Health reserve reached"
    if s["energy"]<=25:return "Energy reserve reached"
    if len(enemies)>=3 or len(enemies)>=2 and hp<.75:return "Outnumbered"
    if row.get("misses",0)>=3:return "Repeated swings without observed damage"
    if s["time"]>=1600:return "Return home before evening"
    if row.get("rocks",0)>=18 or row.get("descents",0)>=3:return "Today's mine objective budget reached"
    started=row.get("started",s["time"])
    if knowledge.minutes(s["time"])-knowledge.minutes(started)>=180:return "Mining expedition time budget reached"
    return ""

def exit_tiles(s):
    return list(dict.fromkeys((r["x"],r["y"]) for r in live(s).get("exits",[]) if isinstance(r,dict) and type(r.get("x")) is int and type(r.get("y")) is int))
def hazard_edges(s,g):
    """Avoid stepping into a live occupied monster tile. Don't freeze a
    character already overlapping a monster; edges out remain available."""
    start=tile_of(s)
    cells={(m["x"],m["y"]) for m in monsters(s)}-{start}
    return {( (x-dx,y-dy),(x,y)) for x,y in cells for dx,dy in DIRECTIONS}
def step_to_exit(s,g,p,seen):
    start=tile_of(s)
    exits=exit_tiles(s)
    bad=agency.route_edges(s)|atlas.failure_edges(s,p)|hazard_edges(s,g)
    goals={(x+dx,y+dy) for x,y in exits for dx,dy in DIRECTIONS}
    reached,parents=atlas.reachable(g,start,bad,limit=len(g.rows)*len(g.rows[0]))
    # Pick a verified stand based on full local reachable set; not just
    # Manhattan distance (corridors may go in the opposite direction first).
    close=[pt for pt in goals if pt in reached and pt!=start]
    def prefix(target):
        path=[target]
        while path[-1]!=start:path.append(parents[path[-1]])
        path.reverse()
        return path[min(4,len(path)-1)]
    if close:return prefix(min(close,key=lambda v:(reached[v],-min((manhattan(v,(m["x"],m["y"])) for m in near(s)),default=20),v)))
    if goals:
        view=navengine.view_from(s,p)
        search=navengine.Search()
        plan=search.choose(view,g,start,goals,bad)
        if plan and plan[0]!=start:
            end=plan[0]
            if end in reached:return prefix(end)
    # Unknown / stale floor: explore verifiably reachable frontier once, with
    # priority toward an actual observed ladder. Never click a guessed exit.
    v=navengine.view_from(s,p)
    fronts=[q for q in reached if q!=start and (s["location"],q) not in seen and any(
        g.cell((q[0]+dx,q[1]+dy))=="?" and v is not None and v.cell((q[0]+dx,q[1]+dy))=="?" for dx,dy in DIRECTIONS)]
    if fronts:
        return prefix(min(fronts,key=lambda q:(min((manhattan(q,t) for t in goals),default=0)+reached[q]*.3,-min((manhattan(q,(m["x"],m["y"])) for m in near(s)),default=20),q)))
    # Blocked and under threat: take an actually reachable short distancing
    # step (once per observed position), then reassess escape from there.
    foes=near(s)
    if foes:
        old=min(manhattan(start,(m["x"],m["y"])) for m in foes)
        safe=[q for q in reached if 0<reached[q]<=4 and (s["location"],q) not in seen and min(manhattan(q,(m["x"],m["y"])) for m in foes)>old]
        if safe:return prefix(max(safe,key=lambda q:(min(manhattan(q,(m["x"],m["y"])) for m in foes),-reached[q],q)))
    return None

def escape_blocker(s,g,p):
    """Only consider actual breakable rocks that, if removed, would connect
    the player to a verified ladder stand or nearer reachable ground."""
    if near(s) or s["energy"]<18 or not exit_tiles(s):return None
    if farmfirst.session(s,p,create=False).get("escape_clears",0)>=4:return None
    pick=next((i for i in s.get("toolbar",[]) if i and i.get("toolType")=="Pickaxe"),None)
    if not pick:return None
    start=tile_of(s)
    bad=agency.route_edges(s)|atlas.failure_edges(s,p)|hazard_edges(s,g)
    goals={(x+dx,y+dy) for x,y in exit_tiles(s) for dx,dy in DIRECTIONS}
    limit=len(g.rows)*len(g.rows[0])
    old,_=atlas.reachable(g,start,bad,limit=limit)
    olddist=min(manhattan(q,t) for q in old for t in goals)
    choices=[]
    for d in life.rows(life.world(s),"debris"):
        q=(d["x"],d["y"])
        if (d.get("tool")!="Pickaxe" or (pick.get("upgradeLevel") or 0)<d.get("requiredUpgrade",0)
            or g.cell(q)!="#" or not any((q[0]+dx,q[1]+dy) in old for dx,dy in DIRECTIONS)):continue
        x,y=q[0]-g.x,q[1]-g.y
        rows=list(g.rows)
        rows[y]=rows[y][:x]+"."+rows[y][x+1:]
        reached,_=atlas.reachable(Grid(g.x,g.y,tuple(rows)),start,bad,limit=limit)
        newdist=min(manhattan(v,t) for v in reached for t in goals)
        if newdist<olddist and len(reached)>len(old)+1:
            choices.append((newdist,manhattan(start,q),q,d))
    if not choices:return None
    _,_,q,d=min(choices,key=lambda c:c[:3])
    return life.Action("clear",q,pick["slot"],pick["id"],object_id=d["id"])

def populate(s,g,p,seen,add,action,travel):
    if not fresh(s):return
    pos=tile_of(s)
    why=risk(s,p)
    enemies=near(s)
    weapon=sword(s)
    immediate=next((m for m in enemies if distance(s,m)<=96),None)
    if why:farmfirst.retreat(s,p,why)
    # Escape is always a real alternative. It doesn't depend on toolbar
    # selection, a screenshot calibration or the mining task quota.
    for x,y in exit_tiles(s):
        if manhattan(pos,(x,y))==1:
            add("mine_exit_native:"+str((x,y)),"mine_native","Use actual up-ladder native interaction",{"verb":"exit","tile":(x,y)},220 if why else 60,"rest","mine_exit")
            # A separate standard interaction is available if the native
            # call is unsupported. The ordinary bridge still verifies the ladder.
            tool=career.tool_for_talk(s)
            if tool and any(c.get("kind")=="mine_exit" and (c.get("x"),c.get("y"))==(x,y) for c in (s.get("daily") or {}).get("chores",[])):
                action("mine_exit_key:"+str((x,y)),life.Action("mine_exit",(x,y),tool["slot"],tool["id"],object_id="mine_exit"),
                    "Use the verified ladder with the normal interaction key",210 if why else 55,"rest","mine_exit",False)
    step=step_to_exit(s,g,p,seen)
    if step:
        add("mine_escape:"+str(pos)+":"+str(step)+":"+str(s["time"]//30),"mine_move","Replan toward verified escape ladder from current position",{"tile":step},180 if why else 45,"rest","mine_exit")
    if why:
        if not step and not enemies and not any(manhattan(pos,t)==1 for t in exit_tiles(s)):
            blocker=escape_blocker(s,g,p)
            if blocker:
                action("mine_escape_clear:"+str(blocker.tile),blocker,"Remove only a verified rock that opens a route toward the exit",145,"rest","mine_exit",True)
        # Only eat outside nearby monster reach. Avoid stopping for food
        # instead of leaving while under attack.
        if not enemies and (s["energy"]<=35 or s["health"]<.45*farmfirst.max_health(s)):
            for food in daily.food_choices(s)[:1]:
                for dx,dy in DIRECTIONS:
                    q=pos[0]+dx,pos[1]+dy
                    if g.free(q):
                        add("mine_food:"+food["id"],"eat","Recover only in safe space",asdict(life.Action("eat",q,food["slot"],food["id"])),195,"rest","energy")
                        break
        # Last-resort defense if exit route is not available and a monster
        # is actually in range. Never chase a monster when retreating.
        if not step and not any(manhattan(pos,t)==1 for t in exit_tiles(s)) and immediate and weapon:
            add("mine_defend:"+immediate["id"],"mine_native","Defend only because escape is blocked",{"verb":"fight",
                "monster":immediate["id"],"slot":weapon["slot"],"item":weapon["id"]},120,"combat","mine_defend")
        return
    if enemies:
        if immediate and weapon:
            add("mine_fight:"+immediate["id"],"mine_native","Face current nearby monster and use actual native weapon swing",
                {"verb":"fight","monster":immediate["id"],"slot":weapon["slot"],"item":weapon["id"]},200,"combat","mine_defend")
        else:
            # Do not walk toward moving mobs. Move safely away/toward the
            # exit or observe as they approach. All mining paused.
            q=max((q for q in ((pos[0]+dx,pos[1]+dy) for dx,dy in DIRECTIONS) if g.free(q) and (pos,q) not in hazard_edges(s,g)|agency.route_edges(s)),
                  key=lambda q:min(manhattan(q,(m["x"],m["y"])) for m in enemies),default=None)
            if q and min(manhattan(q,(m["x"],m["y"])) for m in enemies)>min(manhattan(pos,(m["x"],m["y"])) for m in enemies):
                add("mine_spacing:"+str(pos)+":"+str(q),"mine_move","Keep distance from a moving threat; reevaluate immediately",{"tile":q},155,"combat","mine_spacing")
        return
    level=minebrain.floor(s)
    if level<120 and s["health"]>=.75*farmfirst.max_health(s):
        for target in journey.targets_from(s):
            if target.destination=="UndergroundMine"+str(level+1):
                travel(target.destination,"Use verified downward ladder within expedition budget",115,"mining","mine_descent:"+str(level))
    pick=next((i for i in s.get("toolbar",[]) if i and i.get("toolType")=="Pickaxe"),None)
    if pick:
        for d in sorted(life.rows(life.world(s),"debris"),key=lambda d:manhattan(pos,(d["x"],d["y"])))[:14]:
            if d.get("tool")!="Pickaxe" or (pick.get("upgradeLevel") or 0)<d.get("requiredUpgrade",0):continue
            q=d["x"],d["y"]
            action("mine_rock:"+str(q)+":"+d["id"],life.Action("clear",q,pick["slot"],pick["id"],object_id=d["id"]),"Break verified mining resource",90,"mining","mine_rock:"+str(q),True)

def choose(s,opts,p):
    why=risk(s,p)
    if why:
        rescue=[o for o in opts if o.kind!="wait" and o.family=="rest"]
        defense=[o for o in opts if o.family=="combat"]
        return max(rescue or defense or opts,key=lambda o:o.score) if opts else None
    combat=[o for o in opts if o.family=="combat"]
    work=[o for o in opts if o.family=="mining"]
    return max(combat or work or opts,key=lambda o:o.score) if opts else None

def observe_native_combat(lease,s,d):
    target=next((m for m in monsters(s) if m["id"]==d["monster"]),None)
    if target is None:return "target_changed"
    end=time.monotonic()+1.5
    while time.monotonic()<end:
        after=lease.state()
        if after.get("location")!=s.get("location"):return "target_changed"
        if fresh(after):
            actual=next((m for m in monsters(after) if m["id"]==d["monster"]),None)
            if actual is None or actual["health"]<target["health"]:
                audit.emit("mine_native_after",after,{"controller":"tick","target":d["monster"]},
                           action="fight",outcome="confirmed")
                return "confirmed"
        time.sleep(.1)
    return "observed"

def perform(lease,s,d):
    if s.get("realtimeVersion")==1 and d["verb"]=="fight":
        return observe_native_combat(lease,s,d)
    armed=wait_for_arm(s,lease.driver)
    if not fresh(armed):return "unconfirmed"
    verb=d["verb"]
    ident=uuid.uuid4().hex
    req={"id":ident,"run":lease.run,"session":lease.session,"source":armed["location"],"date":life.date_key(armed),
         "arm":armed["armedSince"],"expiresAt":agent.unix_ms()+1200,"verb":verb}
    if verb=="fight":
        target=next((m for m in monsters(armed) if m["id"]==d["monster"] and distance(armed,m)<=96),None)
        item=life.item_at(armed,d["slot"])
        if not target or not item or item["id"]!=d["item"]:return "target_changed"
        req.update(monster=d["monster"],slot=d["slot"],itemId=d["item"])
    elif verb=="exit":
        q=tuple(d["tile"])
        if q not in exit_tiles(armed) or manhattan(tile_of(armed),q)!=1:return "target_changed"
        req.update(x=q[0],y=q[1])
    else:return "unconfirmed"
    audit.emit("mine_native_before",armed,req,action=verb)
    try:
        ac.atomic(PATH,req)
        until=time.monotonic()+2.2
        accepted=False
        while time.monotonic()<until:
            after=lease.state()
            if after["location"]!=armed["location"]:
                return "confirmed" if verb=="exit" else "unconfirmed"
            ack=after.get("mineActionStatus") or {}
            if ack.get("id")==ident:
                if ack.get("phase")=="rejected":
                    audit.emit("mine_native_after",after,ack,action=verb,outcome="rejected")
                    if verb=="fight" and ack.get("code")=="native_unavailable":
                        PATH.unlink(missing_ok=True)
                        return key_swing(lease,armed,d)
                    return "target_changed" if ack.get("code")=="target_changed" else "unconfirmed"
                if ack.get("phase")=="authorized":accepted=True
            if accepted and verb=="exit" and after.get("menu"):return "dialogue_pending"
            if accepted and verb=="fight" and fresh(after):
                actual=next((m for m in monsters(after) if m["id"]==d["monster"]),None)
                if actual is None or actual["health"]<target["health"]:
                    audit.emit("mine_native_after",after,{"target":d["monster"],"before":target["health"],"after":actual["health"] if actual else 0},action=verb,outcome="confirmed")
                    return "confirmed"
            time.sleep(.065)
        audit.emit("mine_native_after",lease.last,{"accepted":accepted,"reason":"No observed native result"},action=verb,outcome="unconfirmed")
        return "unconfirmed"
    finally:PATH.unlink(missing_ok=True)

def key_swing(lease,s,d):
    """Compatibility fallback: normal C/use-tool key, bridge verifies unique
    monster and facing in the exact input event. No cursor calibration."""
    from farming import HOTKEYS
    current=lease.state(require_ready=True)
    if current.get("location")!=s["location"] or current.get("session")!=s.get("session"):return "target_changed"
    slot=d["slot"]
    item=life.item_at(current,slot)
    if not item or item.get("id")!=d["item"]:return "target_changed"
    if current.get("selectedSlot")!=slot:
        scan=HOTKEYS[slot]
        try:
            lease.driver.send(scan)
            time.sleep(.055)
        finally:lease.driver.send(scan,release=True)
        until=time.monotonic()+.6
        while time.monotonic()<until:
            current=lease.state()
            if current.get("selectedSlot")==slot:break
            time.sleep(.045)
    current=lease.state(require_ready=True)
    target=next((m for m in monsters(current) if m["id"]==d["monster"] and distance(current,m)<=96),None)
    if not fresh(current) or not target or current.get("selectedSlot")!=slot:return "target_changed"
    if not agent.is_armed(current,lease.session,0,location=current["location"]):return "target_changed"
    ident=uuid.uuid4().hex
    request={"id":ident,"run":lease.run,"session":lease.session,"source":current["location"],"date":life.date_key(current),
             "arm":current["armedSince"],"expiresAt":agent.unix_ms()+1200,"action":"fight","liveMine":True,
             "x":target["x"],"y":target["y"],"slot":slot,"itemId":d["item"],"objectId":d["monster"],"npc":"","questId":"","stack":0}
    try:
        life.send_request(request)
        lease.state(require_ready=True)
        try:
            lease.driver.send(0x2E)
            time.sleep(.05)
        finally:lease.driver.send(0x2E,release=True)
        until=time.monotonic()+2.0
        while time.monotonic()<until:
            after=lease.state()
            ack=after.get("lifeStatus") or {}
            if after.get("location")!=current["location"]:return "target_changed"
            if ack.get("id")==ident:
                if ack.get("phase")=="rejected":return "unconfirmed"
                if ack.get("phase")=="authorized" and fresh(after):
                    actual=next((m for m in monsters(after) if m["id"]==d["monster"]),None)
                    if actual is None or actual["health"]<target["health"]:return "confirmed"
            time.sleep(.065)
        return "unconfirmed"
    finally:life.REQUEST.unlink(missing_ok=True)

def move(lease,s,d):
    armed=wait_for_arm(s,lease.driver)
    ctl=journey.TravelController(lease.driver,armed)
    ctl.home_only=True
    g=Grid.parse(armed)
    q=tuple(d["tile"])
    bad=hazard_edges(armed,g)|agency.route_edges(armed)|atlas.failure_edges(armed,knowledge.ACTIVE)
    path=astar(g,tile_of(armed),q,bad)
    if not path or len(path)>5:return "target_changed"
    result=ctl.follow_verified_prefix(path,bad) if len(path)>1 else "arrived"
    if result.startswith("arrived"):return "confirmed"
    return "target_changed" if tile_of(lease.state())!=tile_of(armed) else "blocked"
