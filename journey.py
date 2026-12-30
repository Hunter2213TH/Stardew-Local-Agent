"""V0.6: guarded, ordinary-input home journeys, bedtime and local travel memory."""
from __future__ import annotations
import argparse
from dataclasses import dataclass
import json
import os
import sqlite3
from contextlib import closing
import time
import uuid
import re

import agent
import audit
from navigation import (Controller, Grid, NavigationStop, astar, tile_of, manhattan,
                        DIRECTIONS, SCANS, MAX_PATH, STATE_MAX_AGE, wait_for_arm)
from farming import FarmDriver, FarmController
from memory import save_key, DB_PATH
import atlas,knowledge
from collections import Counter
import navigation
import reflex

REQUEST=agent.DATA_DIR/"journey_action.json"
LOCATIONS={"Farm","FarmHouse","BusStop","Town","Forest","Mountain","Backwoods","Beach","SeedShop","ScienceHouse",
    "AnimalShop","Saloon","JoshHouse","HaleyHouse","SamHouse","HarveyRoom","Hospital","ManorHouse","Trailer","Trailer_Big",
    "Blacksmith","ArchaeologyHouse","FishShop","ElliottHouse","LeahHouse","Tent","CommunityCenter","AdventureGuild",
    "Mine","JojaMart","BathHouse_Entry","WitchSwamp","Railroad","Sewer"}
CATALOG_ALLOWED=set()
def set_catalog(s):
    rows=s.get("locationCatalog") if s and s.get("betaVersion") else None
    if isinstance(rows,list):
        CATALOG_ALLOWED.clear()
        CATALOG_ALLOWED.update(r["name"] for r in rows if isinstance(r,dict) and r.get("navigable") is True and isinstance(r.get("name"),str))
def allowed_location(name):
    return isinstance(name,str) and (name in LOCATIONS or name in CATALOG_ALLOWED or bool(re.fullmatch(r"UndergroundMine(?:[1-9]|[1-9][0-9]|1[01][0-9]|120)",
        name)) or bool(re.fullmatch(r"(?:Coop|Barn|AnimalHouse)[A-Za-z0-9_\-]*",name)))
MAX_SECONDS=150
MAX_STEPS=80
SLEEP_EARLIEST=1800
STOP_CLOCK=2550

@dataclass(frozen=True)
class Target:
    kind: str
    tile: tuple[int,int]
    destination: str

def date_key(s):
    return f"{s['year']}:{s['season']}:{s['day']}"

def targets_from(s):
    set_catalog(s)
    if s.get("bridgeVersion") not in (6,10) or not allowed_location(s.get("location")) or (s.get("bridgeVersion")==6 and s.get("location") not in {"Farm","FarmHouse"}):
        raise NavigationStop("Journey needs bridge v0.6 on Farm or FarmHouse.")
    raw=s.get("journeyTargets")
    if not isinstance(raw,list):
        raise NavigationStop("Journey targets unavailable: "+str(s.get("journeyError") or "not ready"))
    result=[]
    valid={("Farm","door","FarmHouse"),("Farm","warp","FarmHouse"),
           ("FarmHouse","warp","Farm"),("FarmHouse","bed","FarmHouse")}
    for r in raw:
        if not isinstance(r,dict): continue
        kind,dest=r.get("kind"),r.get("destination")
        x,y=r.get("x"),r.get("y")
        allowed=(s["location"],kind,dest) in valid or (s.get("bridgeVersion")==10
            and kind in ("door","warp") and allowed_location(dest) and dest!=s["location"])
        if s.get("dailyVersion")==1 and kind=="door":
            from daily import door_allowed
            allowed=allowed and door_allowed(s,dest,(x,y))
        if (allowed and type(x) is int and type(y) is int
            and -1<=x<=5000 and -1<=y<=5000):
            result.append(Target(kind,(x,y),dest))
    return list(dict.fromkeys(result))

class PortalRefused(NavigationStop):
    """Bridge explicitly refused authorization; no native input was sent."""

BED_FAILURES={}
def stands(target):
    x,y=target.tile
    if target.kind=="door":
        if target.destination!="FarmHouse" and not target.destination.startswith(("Barn","Coop","AnimalHouse")):return [(x+dx,y+dy) for dx,dy in DIRECTIONS]
        return [(x,y+1)] # verified building human door approached from front
    return [(x+dx,y+dy) for dx,dy in DIRECTIONS]

def exit_lane(s,target,stand=None):
    """Read a bridge-declared straight corridor for this exact live warp.
    Legacy snapshots cannot authorize a two-tile approach."""
    if s.get("journeyVersion")!=2 or target.kind!="warp":return None
    rows=s.get("exitLanes")
    if not isinstance(rows,list):return None
    for r in rows:
        if not isinstance(r,dict) or r.get("destination")!=target.destination:continue
        fields=("targetX","targetY","standX","standY","viaX","viaY")
        if any(type(r.get(k)) is not int for k in fields):continue
        tx,ty=r["targetX"],r["targetY"]
        st=r["standX"],r["standY"]
        via=r["viaX"],r["viaY"]
        if (tx,ty)!=target.tile or (stand is not None and st!=stand):continue
        delta=(via[0]-st[0],via[1]-st[1])
        if delta not in SCANS or (tx-via[0],ty-via[1])!=delta:continue
        # Validate actual map dimensions from the collision snapshot.
        nav=s.get("nav") or {}
        w,h=nav.get("mapWidth"),nav.get("mapHeight")
        if type(w) is not int or type(h) is not int:continue
        if not (0<st[0]<w-1 and 0<st[1]<h-1 and 0<=via[0]<w and 0<=via[1]<h):continue
        if not ((tx in (-1,w) and 0<ty<h-1) or (ty in (-1,h) and 0<tx<w-1)):continue
        return st,via
    return None

def approach_stands(s,target):
    lane=exit_lane(s,target)
    return list(dict.fromkeys(stands(target)+([lane[0]] if lane else [])))

def best_stand(grid,start,target,blocked_edges=(),extra_stands=(),exclude=()):
    options=[]
    for candidate in list(dict.fromkeys(stands(target)+list(extra_stands))):
        if candidate in exclude or candidate!=start and not grid.free(candidate): continue
        forbidden=set(blocked_edges) | {(n,target.tile) for n in stands(target)}
        path=astar(grid,start,candidate,forbidden)
        if path and len(path)-1<=MAX_PATH:
            options.append((len(path),candidate))
    return min(options)[1] if options else None

def frontier(grid,start,target,seen,blocked_edges=(),extra_stands=()):
    """Advance on current collision data only; no unseen tile execution."""
    objectives=stands(target)+list(extra_stands)
    distance=lambda t:min(manhattan(t,o) for o in objectives)
    before=distance(start)
    if before<=0: return None
    choices=[]
    for y,row in enumerate(grid.rows,grid.y):
        for x,cell in enumerate(row,grid.x):
            t=(x,y)
            if cell!="." or t==start or t in seen or t==target.tile or distance(t)>=before:
                continue
            path=astar(grid,start,t,set(blocked_edges) | {(n,target.tile) for n in stands(target)})
            if path and 2<=len(path)<=min(MAX_PATH,11):
                choices.append((distance(t),len(path),t))
    return min(choices)[2] if choices else None

def learned_targets(state,path=DB_PATH):
    path=audit.memory_db(path)
    if not path.exists(): return set()
    try:
        with closing(sqlite3.connect(path,timeout=.25)) as db:
            rows=db.execute("""SELECT kind,x,y,destination FROM journey_events_v6
                WHERE save_key=? AND source=? AND result='confirmed'
                ORDER BY at DESC LIMIT 24""",(save_key(state),state["location"]))
            return {Target(k,(x,y),d) for k,x,y,d in rows}
    except sqlite3.Error:
        return set()

def choose_target(s,kind,dest,exclude=()):
    choices=[t for t in targets_from(s) if t.destination==dest and t.kind in kind and t not in exclude]
    if not choices:
        raise NavigationStop("No live verified "+"/".join(kind)+" target to "+dest)
    if s.get("nativeTaskVersion")==1 and "bed" in kind:
        import bed_entry
        bed_entry.prepare(s,choices,BED_FAILURES,date_key(s))
        ranked=bed_entry.pairs(s,choices,BED_FAILURES,date_key(s))
        if not ranked:raise NavigationStop("No untried live bed entry pair")
        return ranked[0][0]
    start=tile_of(s)
    grid=Grid.parse(s)
    learned=learned_targets(s)
    if s.get("betaVersion") and "bed" in kind:
        all_bed=[t for t in targets_from(s) if t.kind=="bed" and t.destination==dest]
        center_y=(min(t.tile[1] for t in all_bed)+max(t.tile[1] for t in all_bed))/2
        blocked={(n,t.tile) for t in targets_from(s) for n in stands(t)}
        ranked=[]
        for t in choices:
            failed=BED_FAILURES.get((save_key(s),date_key(s),t.tile),set())
            valid=[p for p in approach_stands(s,t) if p not in failed and (p==start or grid.free(p))]
            stand=best_stand(grid,start,t,blocked,valid,failed)
            if stand is None:continue
            # Bed furniture footprint identifies the real middle, not a hardcoded map.
            # The foot of a bed may be collision even when adjacent floor is free.
            path=astar(grid,start,stand,blocked)
            ranked.append((abs(t.tile[1]-center_y),len(path or [None]*999),t not in learned,t.tile,t))
        if not ranked:raise NavigationStop("No untried live bed approach; inspect geometry again")
        return min(ranked)[-1]
    return min(choices,key=lambda t:(best_stand(grid,start,t,extra_stands=approach_stands(s,t)) is None,
        min(manhattan(start,a) for a in approach_stands(s,t)),t not in learned,t.kind!="door",t.tile))

def wait_ready():
    until=time.monotonic()+60
    print("Waiting for ready single-player Farm or FarmHouse, bridge v0.6...",flush=True)
    while time.monotonic()<until:
        s=agent.read_state()
        if s and s.get("ready") and s.get("location") in LOCATIONS:
            targets_from(s)
            Grid.parse(s)
            save_key(s)
            return s
        time.sleep(.15)
    raise NavigationStop("No ready Farm/FarmHouse snapshot.")

def record(state,target,result,arrival=None,path=DB_PATH):
    path=audit.memory_db(path)
    """No stale route is ever authorized by this history."""
    path.parent.mkdir(parents=True,exist_ok=True)
    with closing(sqlite3.connect(path,timeout=2)) as db, db:
        db.execute("""CREATE TABLE IF NOT EXISTS journey_events_v6(
            save_key TEXT, date TEXT, source TEXT, kind TEXT, x INTEGER,y INTEGER,
            destination TEXT, result TEXT, arrival_x INTEGER,arrival_y INTEGER,at INTEGER)""")
        db.execute("INSERT INTO journey_events_v6 VALUES(?,?,?,?,?,?,?,?,?,?,?)",
            (save_key(state),date_key(state),state["location"],target.kind,*target.tile,
             target.destination,result,*(tile_of(arrival) if arrival else (None,None)),agent.unix_ms()))
def report_memory(state,path=DB_PATH):
    if not path.exists(): return
    with closing(sqlite3.connect(path)) as db:
        exists=db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='journey_events_v6'").fetchone()
        if not exists: return
        rows=db.execute("""SELECT date,source,kind,x,y,destination,result,arrival_x,arrival_y
            FROM journey_events_v6 WHERE save_key=? ORDER BY at DESC LIMIT 10""",(save_key(state),))
        print("Recent journey observations (this save only; live map always wins):")
        for row in rows: print(" ",row)

class TravelController(Controller):
    def __init__(self,driver,armed):
        super().__init__(driver,armed)
        self.key=save_key(armed)
        self.date=date_key(armed)
        self.deadline=time.monotonic()+MAX_SECONDS
        self.steps=0
        self.beta=bool(armed.get("betaVersion"))
        self.step_budget=360 if armed.get("modularVersion") else 280 if self.beta else MAX_STEPS
        self.home_only=False
    def current(self):
        s=super().current()
        if save_key(s)!=self.key or date_key(s)!=self.date or not allowed_location(s["location"]):
            raise NavigationStop("Unexpected save/date/location change")
        if (s["energy"]<15 and not self.home_only) or s["time"]>=STOP_CLOCK:
            raise NavigationStop("Journey time/energy reserve reached")
        return s
    def observe(self,allow_busy=False):
        return self.current()
    def step(self,start,target):
        if self.steps>=getattr(self,"step_budget",MAX_STEPS):
            raise NavigationStop("Journey step cap reached")
        self.steps+=1
        return super().step(start,target)
    def segment(self,path):
        count=len(path)-1
        if self.steps+count>getattr(self,"step_budget",MAX_STEPS):raise NavigationStop("Journey step cap reached")
        self.steps+=count
        return super().segment(path)
    def approach(self,target):
        if getattr(self,"beta",False):
            return self.approach_beta(target)
        seen=set()
        chosen_key=(self.key,self.date,target.tile)
        excluded=BED_FAILURES.get(chosen_key,set()) if target.kind=="bed" else set()
        for _ in range(16):
            s=self.current()
            if target not in targets_from(s):
                raise NavigationStop("Live journey target changed")
            start=tile_of(s)
            grid=Grid.parse(s)
            blocked={(n,t.tile) for t in targets_from(s) for n in stands(t)}
            extra=approach_stands(s,target)
            if excluded:blocked|={(n,p) for p in excluded for n in [(p[0]+dx,p[1]+dy) for dx,dy in DIRECTIONS]}
            stand=best_stand(grid,start,target,blocked,extra,excluded)
            goal=stand if stand is not None else frontier(grid,start,target,seen,blocked,extra)
            if goal is None:
                raise NavigationStop(f"No safe live route to {target.kind} {target.tile}; player={start}, verified stands={extra}")
            if goal!=start:
                seen.add(start)
                out=self.go(goal,blocked)
                if not out.startswith("arrived"): raise NavigationStop(out)
            if stand is not None:
                live=self.current()
                position=tile_of(live)
                if position not in approach_stands(live,target) or not self.step(position,position):
                    raise NavigationStop("Could not center at verified journey stand")
                lane=exit_lane(live,target,position)
                if lane:print(f"Boundary lane: stand {lane[0]} -> edge {lane[1]} -> warp {target.tile}",flush=True)
                return
        raise NavigationStop("Journey route chunk cap reached")
    def approach_beta(self,target,group=None):
        initial=self.current()
        modern=bool(initial.get("navigationVersion"))
        if modern:
            import navengine
            search=navengine.Search()
            scan_waited=False
        seen=Counter({p:min(n,1) for p,n in atlas.approach_visits(initial,knowledge.ACTIVE,target.tile).items()}) if not modern else Counter()
        failed=set()
        cleared=0
        clear_failed=set()
        key=(self.key,self.date,target.tile)
        excluded=BED_FAILURES.get(key,set()) if target.kind=="bed" else set()
        for _ in range(60 if modern else 44):
            s=self.current()
            active=targets_from(s)
            choices=[t for t in (group or [target]) if t in active]
            if not choices:raise NavigationStop("Live journey target changed")
            atlas.record(s,knowledge.ACTIVE)
            start=tile_of(s)
            grid=Grid.parse(s)
            seen[start]+=1
            extra=list(dict.fromkeys(p for t in choices for p in approach_stands(s,t) if p not in excluded))
            if not extra:raise NavigationStop("All actual bed approaches attempted")
            blocked={((t.tile[0]+dx,t.tile[1]+dy),t.tile) for t in active for dx,dy in DIRECTIONS} | atlas.failure_edges(s,knowledge.ACTIVE) | failed
            if modern:
                search.observe(start)
                stand=start if start in extra else None
                if stand is not None:
                    target=next(t for t in choices if stand in approach_stands(s,t))
                    goal=stand
                else:
                    result=search.choose(navengine.view_from(s,knowledge.ACTIVE),grid,start,extra,blocked) if search.no_progress<3 else None
                    goal=result[0] if result else None
                    if goal is None and not scan_waited and (s.get("atlas") or {}).get("scanComplete") is False:
                        scan_waited=True
                        deadline=time.monotonic()+(5 if s.get('navigationVersion',0)>=2 else 3)
                        while time.monotonic()<deadline:
                            fresh=self.current()
                            if (fresh.get("atlas") or {}).get("scanComplete") is True:break
                            time.sleep(.10)
                        search.no_progress=0
                        continue
                    if result:
                        target=min(choices,key=lambda t:min(manhattan(goal,p) for p in approach_stands(s,t)))
                        audit.emit("navigation_waypoint",s,{"destination":target.destination,"waypoint":goal,**result[1]},action="travel",outcome="planned")
            else:
                stand=best_stand(grid,start,target,blocked,extra,excluded)
                if stand is not None:
                    goal=stand
                elif seen[start]>=4:
                    audit.emit("navigation_recovery",s,{"target":target.tile,"repeated":start},action="travel",outcome="loop_aborted")
                    goal=None
                else:
                    goal=atlas.waypoint(s,grid,start,extra,seen,blocked,knowledge.ACTIVE)
            # If current-local routes run out on the owned farm, clear an
            # actually observed obstruction with the correct tool, not a wall.
            if (goal is None or not modern and seen[start]>=2) and s["location"]=="Farm" and s["energy"]>=15 and cleared<3 and s["time"]<2450:
                import life,daily,autonomy_context as ac
                candidates=[]
                reachable,_=atlas.reachable(grid,start,blocked,limit=24 if s.get("navigationVersion",0)>=2 else 10)
                for d in life.rows(life.world(s,fresh=False),"debris"):
                    p=d["x"],d["y"]
                    if p in clear_failed:continue
                    item=next((i for i in s.get("toolbar",[]) if i and i.get("toolType")==d.get("tool") and (i.get("upgradeLevel") or 0)>=d.get("requiredUpgrade",0)),None)
                    stand_options=[q for q in ((p[0]+dx,p[1]+dy) for dx,dy in DIRECTIONS) if q in reachable]
                    # Only clear observed farm debris along a reachable
                    # approach toward the planned destination.
                    if item and stand_options and grid.cell(p)=="#" and min(manhattan(p,e) for e in extra)<min(manhattan(start,e) for e in extra)+(2 if s.get("navigationVersion",0)>=2 else 0):
                        stand_point=min(stand_options,key=lambda q:reachable[q])
                        candidates.append((min(manhattan(p,e) for e in extra)+reachable[stand_point],p,d,item,stand_point))
                if candidates and ac.ACTIVE is not None:
                    _,p,d,item,stand_point=min(candidates,key=lambda v:v[0])
                    route_result=(self.go_adjacent(p) if s.get("navigationVersion",0)>=2 else self.go(stand_point,blocked)) if stand_point!=start else "arrived"
                    if not route_result.startswith("arrived"):
                        cleared+=1
                        clear_failed.add(p)
                        continue
                    live=self.current()
                    a=life.Action("clear",p,item["slot"],item["id"],object_id=d["id"])
                    audit.emit("navigation_recovery",live,{"clear":p,"target":target.tile},full=True,action="clear")
                    try:result=daily.clear_continuously(ac.ACTIVE,live,a,limit=18)
                    except NavigationStop as exc:
                        if isinstance(exc,reflex.Preempted) or observation_interrupted(exc):raise
                        cleared+=1
                        clear_failed.add(p)
                        audit.emit("navigation_recovery",live,{"clear":p,"error":str(exc)},action="clear",outcome="try_other_obstruction")
                        continue
                    cleared+=1
                    if result not in ("confirmed","partial"):
                        clear_failed.add(p)
                        continue
                    if result in ("confirmed","partial"):
                        fresh=ac.ACTIVE.state(passive=True)
                        armed=wait_for_arm(fresh,self.driver)
                        if save_key(armed)!=self.key or date_key(armed)!=self.date or armed["location"]!=self.location:
                            raise NavigationStop("Farm route changed during verified clearing")
                        self.arm=armed["armedSince"]
                        seen[start]=0
                        if modern:search=navengine.Search()
                        continue
            if goal is None:
                if s.get("navigationVersion",0)>=2:
                    view=navengine.view_from(s,None)
                    raw=s.get("atlas") or {}
                    reach,_=atlas.reachable(grid,start,blocked,limit=len(grid.rows)*len(grid.rows[0]))
                    audit.emit("navigation_block_diagnosis",s,{"start":start,"target":target.tile,"destination":target.destination,
                        "stands":extra,"reachable_local_tiles":len(reach),"scan_complete":raw.get("scanComplete"),
                        "scan_progress":raw.get("scanProgress"),"view_complete":bool(view and view.complete),
                        "local_rows":grid.rows,"local_origin":[grid.x,grid.y],"collision_reasons":(s.get("nav") or {}).get("reasons"),
                        "touch_actions":(s.get("nav") or {}).get("touchActions"),"failed_edges":list(blocked)[:40]},action="travel",outcome="no_verified_route")
                raise NavigationStop(f"No verified waypoint after detours {start} -> {target.tile}")
            if goal!=start:
                out=self.follow_verified_prefix(result[1]["prefix"],blocked|search.last_blocks) if modern else self.go(goal,blocked)
                live=self.current()
                actual=tile_of(live)
                if modern:search.result(start,goal,actual,out.startswith(("arrived","Partial")))
                else:atlas.note_approach(s,knowledge.ACTIVE,target.tile,actual,out.startswith("arrived"),goal)
                if not out.startswith("arrived"):
                    if actual==start:seen[goal]+=2
                    audit.emit("navigation_recovery",live,{"from":start,"goal":goal,"result":out},action="travel",outcome="replan")
                    continue
            if stand is not None:
                live=self.current()
                position=tile_of(live)
                if position in extra and self.step(position,position):return target if modern else None
                excluded.add(position)
        raise NavigationStop("Verified detour budget exhausted; replan from live position")

    def approach_group(self,targets):
        if not targets:raise NavigationStop("No live portal group")
        target=self.approach_beta(targets[0],group=targets)
        self.prepared_portal=target
        return target

    def transitional(self,expected,*,passive=False,ident=None):
        """During intentional transitions permit observation but no new input
        except the one approved step or the verified sleep response."""
        if time.monotonic()>=self.deadline:
            raise NavigationStop("Journey deadline reached")
        s=agent.read_state()
        if not self.driver.foreground():raise navigation.ObservationInterrupted("Game lost foreground during transition; input released")
        if not s or agent.unix_ms()-s.get("publishedAt",0)>STATE_MAX_AGE*1000:
            raise navigation.ObservationInterrupted("Journey state stale during transition")
        if s.get("session")!=self.session or save_key(s)!=self.key:
            raise navigation.ObservationInterrupted("Journey save or session changed")
        if s.get("health",0)<=0 or date_key(s)!=self.date or s.get("location") not in (self.location,expected.destination):
            raise NavigationStop("Journey reached unexpected destination/date/health")
        import autonomy_context as ac
        ac.current(s,self.driver)
        if s.get("bridgeVersion") not in (6,10):
            raise NavigationStop("Journey bridge version changed")
        if s.get("armedSince")!=self.arm or s.get("armedUntil",0)<=agent.unix_ms():
            ack=s.get("journeyStatus") or {}
            # Passive observation only after an expected, acknowledged warp.
            # Never accept this exception when sending a key or after F9.
            if not (passive and expected.kind!="bed" and ac.ACTIVE is not None and
                    ident and ack.get("id")==ident and ack.get("phase") in ("authorized","warped") and
                    s.get("location") in (self.location,expected.destination)):
                raise navigation.ObservationInterrupted("Journey lease changed or expired")
        return s
    def authorize(self,target,confirm=False):
        s=self.current()
        start=tile_of(s)
        lane=exit_lane(s,target,start)
        if target not in targets_from(s) or (manhattan(start,target.tile)!=1 and not lane):
            raise NavigationStop("Target/standing tile or verified boundary lane changed")
        if target.kind=="bed" and (not confirm or not SLEEP_EARLIEST<=s["time"]<STOP_CLOCK):
            raise NavigationStop("Sleep requires explicit approval after 18:00.")
        ident=uuid.uuid4().hex
        payload={"id":ident,"session":self.session,"arm":self.arm,"source":self.location,
                 "kind":target.kind,"destination":target.destination,"x":target.tile[0],"y":target.tile[1],
                 "standX":start[0],"standY":start[1],"date":self.date,
                 "expiresAt":agent.unix_ms()+1800,"confirmSleep":bool(confirm)}
        if lane:payload.update(edgeLane=True,viaX=lane[1][0],viaY=lane[1][1])
        audit.emit("native_input_before",s,payload,full=True,action="sleep" if target.kind=="bed" else "travel")
        agent.write_request(REQUEST,payload)
        until=time.monotonic()+1.5
        try:
            while time.monotonic()<until:
                live=self.transitional(target)
                ack=live.get("journeyStatus") or {}
                if ack.get("id")==ident:
                    if ack.get("phase")!="authorized":
                        raise PortalRefused("Journey refused: "+str(ack.get("reason")))
                    return ident
                time.sleep(.04)
            raise NavigationStop("No matching SMAPI journey authorization")
        finally:
            REQUEST.unlink(missing_ok=True)
    def single_step(self,target,ident):
        s=self.transitional(target)
        start=tile_of(s)
        lane=exit_lane(s,target,start)
        if lane:
            delta=(lane[1][0]-start[0],lane[1][1]-start[1])
            allowed={start,lane[1],target.tile}
            duration=1.45
        else:
            delta=(target.tile[0]-start[0],target.tile[1]-start[1])
            allowed={start,target.tile}
            duration=.8 if target.kind=="warp" else 2.1
        if delta not in SCANS: raise NavigationStop("Not beside target or verified boundary lane")
        ack=s.get("journeyStatus") or {}
        if ack.get("id")!=ident or ack.get("phase")!="authorized":
            raise NavigationStop("Journey authorization is not active")
        scan=SCANS[delta]
        try:
            self.driver.send(scan)
            until=time.monotonic()+duration
            while time.monotonic()<until:
                try:live=self.transitional(target)
                except navigation.ObservationInterrupted as exc:
                    if target.kind!="bed" and "Journey lease changed or expired" in str(exc):
                        # The finally releases the held scan before any wait.
                        break
                    raise
                ack=live.get("journeyStatus") or {}
                if ((ack.get("id")==ident and ack.get("phase")=="warped")
                    or live.get("sleepPrompt") or live["location"]!=self.location
                    or not live.get("ready")):
                    break
                if ack.get("id")!=ident or ack.get("phase")!="authorized":
                    raise NavigationStop("Journey permit changed while walking")
                tile=tile_of(live)
                if tile not in allowed:
                    raise NavigationStop("Unexpected movement in transition lane")
                if tile==target.tile:
                    tx,ty=target.tile[0]*64+32,target.tile[1]*64+32
                    if target.kind!="bed" and abs(live["feetX"]-tx)<=12 and abs(live["feetY"]-ty)<=12: break
                time.sleep(.012)
        finally:
            self.driver.send(scan,release=True)
    def cross(self,target):
        initial=self.current()
        audit.emit("action_before",initial,{"kind":target.kind,"target":target.tile,"destination":target.destination},full=True,action="sleep" if target.kind=="bed" else "travel")
        if getattr(self,"prepared_portal",None)==target and target in targets_from(initial) and tile_of(initial) in approach_stands(initial,target):
            self.prepared_portal=None
        else:self.approach(target)
        if target.kind=="door":
            print("Aim at live farmhouse door",target.tile,flush=True)
            FarmController.aim(self,target.tile)
        ident=self.authorize(target)
        print("Authorized",target.kind,target.tile,"->",target.destination,flush=True)
        try:
            if target.kind=="door":
                live=self.transitional(target)
                c=live["cursor"]
                if (c["tileX"],c["tileY"])!=target.tile or (c["grabX"],c["grabY"])!=target.tile:
                    raise NavigationStop("Door cursor no longer matches")
                try:
                    self.driver.send(0x2D) # X, normal action
                    time.sleep(.05)
                finally:
                    self.driver.send(0x2D,release=True)
            else:
                self.single_step(target,ident)
        except navigation.ObservationInterrupted as e:
            if not initial.get("modularVersion") or "Journey lease changed or expired" not in str(e):raise
            # A matching transition may already have happened. Observe only;
            # never send extra input against a stale arm.
            self.transitional(target,passive=True,ident=ident)
        until=time.monotonic()+8
        while time.monotonic()<until:
            s=self.transitional(target,passive=True,ident=ident)
            ack=s.get("journeyStatus") or {}
            if (ack.get("id")==ident and ack.get("phase") in ("warped","authorized")
                and s["location"]==target.destination and s.get("ready") and
                s.get("armedSince",0)>0 and s.get("armedUntil",0)>agent.unix_ms()):
                try:
                    Grid.parse(s)
                    targets_from(s)
                except NavigationStop:
                    time.sleep(.12)
                    continue
                self.location=target.destination
                self.arm=s["armedSince"]
                record(initial,target,"confirmed",s)
                audit.emit("action_after",s,{"target":target.tile,"destination":target.destination,"native_warp_ack":ack.get("phase"),
                    "confirmed_by":"actual destination + fresh arm"},full=True,action="travel",outcome="confirmed")
                print("CONFIRMED WARP:",initial["location"],"->",s["location"],"arrival",tile_of(s),flush=True)
                return s
            if initial.get("strategyVersion")==1 and ack.get("id")==ident and ack.get("phase") in ("warped","authorized") and s["location"]==target.destination and not s.get("ready"):
                raise navigation.ObservationInterrupted("Game not ready (menu/animation) after observed arrival")
            time.sleep(.08)
        if initial.get("strategyVersion")==1 and (not s.get("ready") or s["location"]==target.destination):
            raise navigation.ObservationInterrupted("Game not ready (menu/animation) during expected transition")
        raise NavigationStop("Expected warp not confirmed; no blind retry. F9 to disarm.")
    def cancel_bed(self,ident):
        import autonomy_context as ac
        a=ac.ACTIVE
        if a is None:return
        try:
            agent.write_request(REQUEST,{"id":uuid.uuid4().hex,"cancelBed":ident,"run":a.run,
                "session":self.session,"date":self.date,"expiresAt":agent.unix_ms()+1200})
            until=time.monotonic()+.8
            while time.monotonic()<until:
                live=agent.read_state() or {}
                if (live.get("journeyStatus") or {}).get("phase")=="cancelled" or live.get("autonomyRun")!=a.run:break
                time.sleep(.04)
        except OSError:pass

    def sleep(self,target,menu_handler=None,sleep_handler=None):
        initial=self.current()
        audit.emit("action_before",initial,{"kind":target.kind,"target":target.tile,"destination":target.destination},full=True,action="sleep" if target.kind=="bed" else "travel")
        modern=initial.get("nativeTaskVersion")==1
        bed_tiles=[]
        if modern:
            import bed_entry
            options=bed_entry.pairs(initial,targets_from(initial),BED_FAILURES,self.date)
            if not options:raise NavigationStop("No untried live bed entry pair")
            target,stand=options[0]
            bed_tiles=bed_entry.geometry(targets_from(initial))
            bad={((x+dx,y+dy),(x,y)) for x,y in bed_tiles for dx,dy in DIRECTIONS}
            audit.emit("bed_plan",initial,{"target":target.tile,"stand":stand,"geometry":bed_tiles,"verified_prior":(target.tile,
                stand) in bed_entry.prior(initial,bed_tiles)},action="sleep",outcome="planned")
            if not self.go_targets({stand},bad,limit=24).startswith("arrived") or not self.step(stand,stand):
                BED_FAILURES.setdefault((self.key,self.date,target.tile),set()).add(stand)
                raise NavigationStop("Unable to reach exact bed stand; reobserve")
        else:
            try:self.approach(target)
            except NavigationStop as e:
                if not navigation.observation_interrupted(e):
                    BED_FAILURES.setdefault((self.key,self.date,target.tile),set()).update(approach_stands(initial,target))
                raise
        stand=tile_of(self.current())
        ident=self.authorize(target,True)
        try:self.single_step(target,ident)
        except NavigationStop as e:
            if modern:self.cancel_bed(ident)
            if initial.get("dailyVersion")==1 and not navigation.observation_interrupted(e):BED_FAILURES.setdefault((self.key,self.date,target.tile),set()).add(stand)
            raise
        until=time.monotonic()+7
        while time.monotonic()<until:
            s=self.transitional(target)
            if s.get("sleepPrompt") is True: break
            time.sleep(.06)
        else:
            if modern:self.cancel_bed(ident)
            if initial.get("dailyVersion")==1:BED_FAILURES.setdefault((self.key,self.date,target.tile),set()).add(stand)
            raise NavigationStop("Verified sleep prompt not detected; try another actual bed approach after reobservation.")
        # Give the normal dialogue animation time to finish before its hotkey.
        print("Verified Sleep Yes/No question; confirming once.",flush=True)
        time.sleep(.55)
        s=self.transitional(target)
        if s.get("sleepPrompt") is not True or (s.get("journeyStatus") or {}).get("id")!=ident:
            raise NavigationStop("Sleep prompt changed")
        if modern:
            bed_entry.remember(initial,bed_tiles,target.tile,stand)
            audit.emit("bed_entry_verified",s,{"target":target.tile,"stand":stand},action="sleep",outcome="prompt_seen")
        if sleep_handler is not None:
            sleep_handler(s)
            if initial.get("decisionVersion")==1:
                # The observer owns the pending save and handles UI once.
                return "pending_save"
        else:
            try:
                self.driver.send(0x15) # Y, normal Yes hotkey
                time.sleep(.06)
            finally:
                self.driver.send(0x15,release=True)
        # No additional keyboard or mouse input after this point.
        acked=False
        until=time.monotonic()+10
        while time.monotonic()<until:
            s=agent.read_state()
            if s and s.get("session")==self.session and save_key(s)==self.key:
                ack=s.get("journeyStatus") or {}
                if ack.get("id")==ident and ack.get("phase")=="sleep_yes":
                    acked=True
                    break
            time.sleep(.10)
        if not acked:
            raise NavigationStop("Sleep key not acknowledged; do not repeat. Check game manually.")
        print("Sleep Yes authorized. Waiting for new date and actual save event.",flush=True)
        print("Observer will evaluate the verified shipping screen." if menu_handler else "If shipping earnings screen appears, click its OK manually; agent will not click other menus.",flush=True)
        # A shipping screen, network-free save, or new-day animation can take
        # time. We only observe. A new date alone is not proof of a save.
        until=time.monotonic()+90
        advanced=None
        while time.monotonic()<until:
            s=agent.read_state()
            if s and s.get("session")==self.session and save_key(s)==self.key:
                if menu_handler is not None and s.get("menu") in ("ShippingMenu","LevelUpMenu"):
                    menu_handler(s)
                if date_key(s)!=self.date:
                    advanced=s
                    saved=s.get("lastSaved") or {}
                    if modern and (saved.get("date")!=date_key(s) or not s.get("ready")):
                        audit.emit("sleep_save_pending",s,{"previous_date":self.date,"menu":s.get("menu")},full=True,action="sleep",outcome="pending")
                        return "pending_save"
                    if saved.get("date")==date_key(s) and saved.get("at",0)>=initial["publishedAt"] and s.get("ready"):
                        record(initial,target,"next_day_saved",s)
                        audit.emit("action_after",s,{"previous_date":date_key(initial)},full=True,action="sleep",outcome="confirmed")
                        print("NEXT DAY SAVED:",date_key(s),"time",s["time"],"energy",s["energy"],flush=True)
                        return
            time.sleep(.2)
        record(initial,target,"date_advanced_save_unconfirmed" if advanced else "sleep_unconfirmed",advanced)
        audit.emit("action_after",advanced or initial,{"previous_date":self.date},full=True,action="sleep",outcome="unconfirmed")
        print("Date advanced but save event not confirmed." if advanced else "Next day not confirmed; inspect game manually.")
        print("No further inputs were sent.")

def main():
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument("mode",choices=["inspect","home","outside","sleep"])
    args=p.parse_args()
    try:
        s=wait_ready()
        print("Location:",s["location"],"tile",tile_of(s),"date",date_key(s),"time",s["time"])
        print("Live journey targets:",targets_from(s))
        if args.mode=="inspect":
            report_memory(s)
            print("Read only; no movement.")
            return 0
        if s["location"] not in {"Farm","FarmHouse"}:
            raise NavigationStop("For other locations use V1.0 world travel menu X.")
        if args.mode=="home" and s["location"]=="FarmHouse":
            print("Already home.")
            return 0
        if args.mode=="outside" and s["location"]=="Farm":
            print("Already outside.")
            return 0
        if args.mode=="sleep":
            if not SLEEP_EARLIEST<=s["time"]<STOP_CLOCK:
                print("Sleep mode is limited to 18:00–25:40 game time.")
                return 0
            print("This mode WILL end the current game day and may save your progress.")
            if input("Type SLEEP to approve exactly one night: ").strip()!="SLEEP":
                print("Cancelled.")
                return 0
        else:
            print("One verified transition only. No bedtime or other interactions.")
        # Select the first intended target before arming.
        if args.mode=="outside":
            target=choose_target(s,("warp",),"Farm")
        elif s["location"]=="Farm":
            target=choose_target(s,("door","warp"),"FarmHouse")
        else:
            target=choose_target(s,("bed",),"FarmHouse")
        print("Approved first target:",target)
        driver=FarmDriver()
        armed=wait_for_arm(s,driver)
        if save_key(armed)!=save_key(s) or date_key(armed)!=date_key(s):
            raise NavigationStop("Save/date changed while awaiting approval")
        ctl=TravelController(driver,armed)
        if target.kind in ("door","warp"):
            ctl.cross(target)
        if args.mode=="sleep":
            live=ctl.current()
            if live["location"]!="FarmHouse": raise NavigationStop("Not inside farmhouse.")
            bed=choose_target(live,("bed",),"FarmHouse")
            print("Verified player bed:",bed)
            ctl.sleep(bed)
        print("Journey finished. Press F9 in game to disarm.")
        return 0
    except (NavigationStop,ValueError,KeyError,TypeError,OSError,RuntimeError,sqlite3.Error) as e:
        print("JOURNEY STOPPED:",e)
        print("Press F9 in game. No automatic retries.")
        return 1
    except KeyboardInterrupt:
        print("Cancelled. Press F9 in game.")
        return 130
    finally:
        try: REQUEST.unlink(missing_ok=True)
        except OSError: pass
if __name__=="__main__":
    raise SystemExit(main())
