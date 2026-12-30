"""Persistent 8x8 farm work sectors. Only live debris can be acted on.
A survey records coverage, not proof that every kind of object is removable.
"""
from __future__ import annotations
import agent,atlas,agency,audit,knowledge,life,navengine
from navigation import Grid,tile_of,manhattan,DIRECTIONS
import daily

SIZE=8
def enabled(s):return s.get("strategyVersion")==1
def state(p):
    return p.data.setdefault("sectors",{"active":None,"rows":{},"history":[]})
def key(q):return f"{q[0]//SIZE},{q[1]//SIZE}"
def bounds(k,w,h):
    x,y=(int(v)*SIZE for v in k.split(","))
    return x,y,min(x+SIZE,w),min(y+SIZE,h)
def cells(b):
    x,y,x2,y2=b
    return {(i,j) for i in range(x,x2) for j in range(y,y2)}
def pt(q):return f"{q[0]},{q[1]}"
def point(k):return tuple(map(int,k.split(",")))
def tool_for(s,d):
    return next((i for i in s.get("toolbar",[]) if i and i.get("toolType")==d.get("tool") and (i.get("upgradeLevel") or 0)>=d.get("requiredUpgrade",0)),None)

def survey(s):
    w=s.get("world") or {}
    v=w.get("debrisSurvey")
    if w.get("location")!="Farm" or not isinstance(w.get("debris"),list) or not isinstance(v,dict):return None
    if not -500<=agent.unix_ms()-w.get("sampledAt",0)<=2000:return None
    vals=[v.get(k) for k in ("centerX","centerY","radius","width","height")]
    if not all(type(x) is int for x in vals):return None
    x,y,r,W,H=vals
    if not (0<=x<W<=256 and 0<=y<H<=256 and r==8 and W*H<=50000):return None
    return x,y,r,W,H

def fresh_rows(s):
    return life.rows(s.get("world") or {},"debris") if survey(s) else []

def finish(s,p,reason,completed=False):
    d=state(p)
    k=d.get("active")
    if not k:return
    r=d["rows"][k]
    r.update(status="surveyed" if completed else "deferred",last_day=life.date_key(s),reason=reason)
    if not completed:
        r["deferred_day"]=life.date_key(s)
        if s.get("decisionVersion")==1:r["retry_at"]=knowledge.minutes(s["time"])+30
    d["history"].append({"sector":k,"date":life.date_key(s),"time":s["time"],"status":r["status"],"reason":reason,"cleared":r.get("cleared",0)})
    d["history"]=d["history"][-50:]
    d["active"]=None
    p.dirty=True
    if s.get("missionVersion"):
        import mission_runtime as mr
        runtime=mr.state(s,p)
        v=runtime["tasks"].get("sector:"+k)
        if v:
            v.update(status="completed" if completed else "blocked",reason=reason)
            if runtime["active"]==v["id"]:runtime["active"]=None
    audit.emit("sector_end",s,{"sector":k,"bounds":r["bounds"],"reason":reason,"remaining":len(r["debris"]),"verified_clears":r.get("cleared",0)},action="sector",outcome=r["status"])

def observe(s,p):
    if not enabled(s) or not p or s["location"]!="Farm":return
    surveyed=survey(s)
    if surveyed is None:return
    d=state(p)
    day=life.date_key(s)
    w=s["world"]
    stamp=w["sampledAt"]
    if d.get("sample")==stamp:return
    d["sample"]=stamp
    cx,cy,r,W,H=surveyed
    d["size"]=[W,H]
    bypoint={pt((row["x"],row["y"])):row for row in fresh_rows(s) if type(row.get("x")) is int and type(row.get("y")) is int and 0<=row["x"]<W and 0<=row["y"]<H}
    for x in range(max(0,cx-r),min(W,cx+r+1)):
        for y in range(max(0,cy-r),min(H,cy+r+1)):
            k=key((x,y))
            row=d["rows"].setdefault(k,{"bounds":list(bounds(k,W,H)),"coverage":[],"debris":{},"status":"open","cleared":0})
            if row.get("day")!=day:
                row.update(day=day,coverage=[],failures=0,surveys=0,missing=0,missing_at=None,waypoints={})
                if row.get("status")=="deferred":row["status"]="open"
            q=pt((x,y))
            if q not in row["coverage"]:row["coverage"].append(q)
            old=row["debris"].get(q)
            if q in bypoint:
                row["debris"][q]=bypoint[q]
                if row.get("status")=="surveyed":row["status"]="open"
            elif old:row["debris"].pop(q,None)
    # Old unsurveyed records can guide a walk, never a tool use.
    k=d.get("active")
    if k and k in d["rows"]:
        row=d["rows"][k]
        n=len(cells(row["bounds"]))
        if row.get("day")==day and len(row["coverage"])>=n:
            remaining=list(row["debris"].values())
            if not remaining:finish(s,p,"Full live survey of known debris: no listed obstructions remain",True)
            elif not any(tool_for(s,v) for v in remaining):
                finish(s,p,"Remaining observed debris requires unavailable tool tier",False)
    if not d.get("active"):
        import daily,homestead
        home=daily.home_anchor(s,p)
        beds,aisles=homestead.plot_sets(p)
        candidates=[]
        for k,row in d["rows"].items():
            if row.get("status")=="surveyed":continue
            if row.get("deferred_day")==day and (s.get("decisionVersion")!=1 or knowledge.minutes(s["time"])<row.get("retry_at",9999)):continue
            debris=list(row.get("debris",{}).values())
            if not any(tool_for(s,v) for v in debris):continue
            area=cells(row["bounds"])
            dist=min(manhattan(home,q) for q in area)
            candidates.append((not bool(area&(beds|aisles)),dist,min(manhattan(tile_of(s),q) for q in area),k))
        if candidates:
            k=min(candidates)[-1]
            d["active"]=k
            row=d["rows"][k]
            row.update(status="active",failures=0,surveys=0,missing=0,selected_day=day)
            audit.emit("sector_start",s,{"sector":k,"bounds":row["bounds"],"size":SIZE,"observed_debris":len(row["debris"]),
                "note":"Finish observed work here before choosing a different sector."},action="sector",outcome="selected")
    p.dirty=True

def active(p):
    if not p:return None,None
    d=state(p)
    k=d.get("active")
    return k,d["rows"].get(k) if k else None

def sector_option(o,k):
    return bool(k and o.objective=="sector:"+k)

def choose_waypoint(s,g,p,k,row):
    start=tile_of(s)
    if s.get("missionVersion"):
        view=navengine.view_from(s,p)
        bad=agency.route_edges(s)|atlas.failure_edges(s,p)
        if not view:return None
        missing=cells(row["bounds"])-{point(q) for q in row.get("coverage",[])}
        # Select a target stand next to known actionable debris. If no
        # verified stand can be reached, explore only a route to new coverage.
        goals={(d["x"]+dx,d["y"]+dy) for d in row["debris"].values() if tool_for(s,d) for dx,dy in DIRECTIONS}
        goals={q for q in goals if view.cell(q)!="#"}
        if start in goals:goals.remove(start)
        visited=row.setdefault("waypoints",{})
        prior=tuple(row.get("route_goal",[]))
        goalset={prior} if prior in goals else goals
        route=navengine.planned(view,start,goalset,bad) if goalset else None
        if not route and missing:
            # Reach a tile from which the unsurveyed area will be observed.
            candidates={q for q in cells(row["bounds"]) if view.cell(q)!="#" and q!=start}
            route=navengine.planned(view,start,candidates,bad)
        if not route:return None
        path=route[0]
        row["route_goal"]=list(path[-1])
        prefix=[start]
        for q in path[1:11]:
            if not g.free(q) or (prefix[-1],q) in bad:break
            prefix.append(q)
        if len(prefix)<=1:return None
        end=prefix[-1]
        # A second visit to the same waypoint without any new coverage or
        # cleared target indicates stalled sector approach.
        if visited.get(pt(end),0)>=1:return None
        return end
    wanted={point(q) for q in row.get("debris",{}) if q not in row.get("coverage",[])}
    missing=cells(row["bounds"])-{point(q) for q in row.get("coverage",[])}
    targets=wanted|missing
    # An observed rock might be on the other side of the local grid. When
    # all cells have already been surveyed, aim at a known adjacent approach.
    if not targets:
        targets={(d["x"]+dx,d["y"]+dy) for d in row["debris"].values() if tool_for(s,d) for dx,dy in DIRECTIONS}
    if not targets:return None
    bad=agency.route_edges(s)|atlas.failure_edges(s,p)
    reached,_=atlas.reachable(g,start,bad,limit=len(g.rows)*len(g.rows[0]))
    visits=row.get("waypoints",{})
    candidates=[q for q in reached if q!=start and reached[q]<=10 and visits.get(pt(q),0)<2]
    def rank(q):
        covered=sum(max(abs(q[0]-x),abs(q[1]-y))<=8 for x,y in missing)
        return (-covered,min(manhattan(q,t) for t in targets),reached[q],q)
    helpful=[q for q in candidates if rank(q)[0]<0 or min(manhattan(q,t) for t in targets)<min(manhattan(start,t) for t in targets)]
    if helpful:return min(helpful,key=rank)
    view=navengine.view_from(s,p)
    plan=navengine.Search().choose(view,g,start,targets,bad)
    if plan and plan[0]!=start and visits.get(pt(plan[0]),0)<2:return plan[0]
    return None

def populate(s,g,p,add,action):
    k,row=active(p)
    if not k or not row:
        d=state(p)
        day=life.date_key(s)
        if d.get("scout_day")!=day:d.update(scout_day=day,scout_points=[])
        if len(d.get("scout_points",[]))>=5 or not survey(s):return
        start=tile_of(s)
        home=daily.home_anchor(s,p)
        W,H=d.get("size",[0,0])
        known={point(q) for r in d["rows"].values() if r.get("day")==day for q in r.get("coverage",[])}
        visited={tuple(q) for q in d.get("scout_points",[])}
        reach,_=atlas.reachable(g,start,agency.route_edges(s)|atlas.failure_edges(s,p),limit=len(g.rows)*len(g.rows[0]))
        choices=[]
        for q,n in reach.items():
            if not 4<=n<=10 or q in visited:continue
            new=sum((x,y) not in known for x in range(max(0,q[0]-8),min(W,q[0]+9)) for y in range(max(0,q[1]-8),min(H,q[1]+9)))
            if new>=12:choices.append((manhattan(home,q)-new*.15,-new,n,q))
        if choices:
            q=min(choices)[-1]
            add("sector_discover:"+pt(q),"explore","Survey nearby uncovered farm sectors before selecting another area",{"tile":q},52,"clearing","sector_discover")
        return
    before_count=0
    # All tool options use *this* live frame and exact object ID. The target
    # remains in the active sector even if its viable stand is outside it.
    for d in sorted(fresh_rows(s),key=lambda v:(manhattan(tile_of(s),(v["x"],v["y"])),v["y"],v["x"])):
        q=(d["x"],d["y"])
        if key(q)!=k:continue
        i=tool_for(s,d)
        if not i:continue
        action("sector_clear:"+str(q)+":"+d["id"],life.Action("clear",q,i["slot"],i["id"],object_id=d["id"]),
               "Clear one verified obstruction inside sector "+k,105-min(25,manhattan(tile_of(s),q)),"clearing","sector:"+k,True)
        before_count+=1
        if before_count>=32:break
    # Generate the survey even if some tool candidates may later be capped.
    q=choose_waypoint(s,g,p,k,row)
    if q and row.get("surveys",0)<10:
        add("sector_survey:"+k+":"+pt(q),"explore","Survey or approach the unfinished sector "+k,{"tile":q},65,"clearing","sector:"+k)

def note_no_option(s,p,opts):
    k,row=active(p)
    if not row or s["location"]!="Farm" or s["energy"]<18 or s["time"]>=2030:return
    if any(sector_option(o,k) for o in opts):
        row["missing"]=0
        return
    # Don't falsely finish or instantly switch on one stale/blocked sample.
    now=knowledge.minutes(s["time"])
    if row.get("missing_at")!=now:
        row["missing_at"]=now
        row["missing"]=row.get("missing",0)+1
        p.dirty=True
    if row.get("missing",0)>=2:finish(s,p,"No verified actionable approach after repeated observations; retain work for later")

def record(s,p,o,outcome):
    if o.objective=="sector_discover":
        d=state(p)
        d.setdefault("scout_points",[]).append(list(o.data["tile"]))
        p.dirty=True
        return
    k,row=active(p)
    if not row or not sector_option(o,k):return
    if o.kind=="explore":
        row["surveys"]=row.get("surveys",0)+1
        v=row.setdefault("waypoints",{})
        q=pt(o.data["tile"])
        v[q]=v.get(q,0)+1
    if o.kind=="life" and o.data.get("name")=="clear" and outcome=="confirmed":
        row["cleared"]=row.get("cleared",0)+1
        row["failures"]=0
        if s.get("missionVersion"):
            row["waypoints"]={}
            row.pop("route_goal",None)
        audit.emit("sector_progress",s,{"sector":k,"bounds":row["bounds"],"tile":o.data.get("tile"),"verified_clears":row["cleared"],
            "last_survey_debris_count":len(row["debris"])},action=o.id,outcome="confirmed")
    elif outcome in ("blocked","unconfirmed","no_work","stopped","return incomplete"):
        if s.get("decisionVersion")==1 and o.kind=="life" and o.data.get("name")=="clear":
            # Individual failed object is held by the action policy, not the sector.
            p.dirty=True
            return
        row["failures"]=row.get("failures",0)+1
        if row["failures"]>=3:finish(s,p,"Three verified work/route failures; revisit on later day")
    p.dirty=True

def upgrade_needs(s,p):
    needs={}
    for k,row in state(p).get("rows",{}).items():
        for d in row.get("debris",{}).values():
            n=d.get("requiredUpgrade",0)
            if type(n) is int and n>0 and d.get("tool") in ("Axe","Pickaxe") and not tool_for(s,d):
                v=needs.setdefault(d["tool"],{"level":n,"tiles":0,"sectors":set()})
                v["level"]=max(v["level"],n)
                v["tiles"]+=1
                v["sectors"].add(k)
    return {k:{**v,"sectors":sorted(v["sectors"])} for k,v in needs.items()}
