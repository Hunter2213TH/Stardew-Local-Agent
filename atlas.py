"""CPU world knowledge. Whole-map hints are never permission for movement."""
from __future__ import annotations
from collections import deque
import heapq, math
import navigation as n

def region(name):
    if name in ("Farm","FarmHouse") or name.startswith(("Barn","Coop","AnimalHouse")):return "homestead"
    if name in ("SeedShop","ScienceHouse","AnimalShop","FishShop","Blacksmith","JojaMart","Saloon","AdventureGuild"):return "shop"
    if name in ("Beach","ElliottHouse"):return "coast_fishing"
    if name.startswith("UndergroundMine") or name=="Mine":return "mine"
    if name in ("Forest","Mountain","Backwoods","Railroad"):return "wilderness_fishing"
    if name=="Town":return "village"
    if name in ("BusStop",):return "transport"
    return "interior_or_unknown"

def _valid(rows,w,h,alphabet):
    return isinstance(rows,list) and len(rows)==h and all(isinstance(r,str) and len(r)==w and set(r)<=alphabet for r in rows)

def record(s,profile):
    if not profile or not s.get("betaVersion"):return
    raw=s.get("atlas") or {}
    catalog=s.get("locationCatalog")
    if isinstance(catalog,list):
        for row in catalog[:250]:
            if not isinstance(row,dict) or not isinstance(row.get("name"),str):continue
            name=row["name"]
            profile.data["world_catalog"][name]={**row,"region":region(name)}
        profile.dirty=True
    if raw.get("location")!=s.get("location"):return
    w,h=raw.get("width"),raw.get("height")
    if type(w) is not int or type(h) is not int or not (1<=w<=256 and 1<=h<=256 and w*h<=50000) or not _valid(raw.get("rows"),w,h,{".","#","?"}):return
    loc=s["location"]
    old=profile.data["atlas"].get(loc,{})
    incoming=raw["rows"]
    if (not raw.get("mapRevision") or raw["mapRevision"]==old.get("mapRevision")) and old.get("width")==w and old.get("height")==h and _valid(old.get("rows"),w,h,{".","#","?"}):
        rows=["".join(a if b=="?" else b for a,b in zip(prev,new)) for prev,new in zip(old["rows"],incoming)]
    else:rows=incoming.copy()
    # Overlay latest local scan. Unknown geometry only guides exploration.
    try:
        g=n.Grid.parse(s)
        for j,line in enumerate(g.rows,g.y):
            if 0<=j<h and 0<=g.x<w and g.x+len(line)<=w:rows[j]=rows[j][:g.x]+line+rows[j][g.x+len(line):]
    except n.NavigationStop:pass
    roads=raw.get("roads")
    if not _valid(roads,w,h,{"p","." ,"?"}):roads=old.get("roads",[])
    refill=raw.get("refill",[])
    prior=old.get("refill",[])
    pts=sorted({tuple(p) for p in (refill+prior) if isinstance(p,(list,tuple)) and len(p)==2 and all(type(v) is int for v in p) and 0<=p[0]<w and 0<=p[1]<h})
    profile.data["atlas"][loc]={"width":w,"height":h,"rows":rows,"roads":roads,"refill":[list(p) for p in pts],
        "region":region(loc),"targets":s.get("journeyTargets") or [],"scanned":raw.get("scanned",0),"mapRevision":raw.get("mapRevision"),
        "exitLanes":s.get("exitLanes") or []}
    profile.dirty=True

def map_hint(s,profile):
    raw=s.get("atlas") or {}
    if profile:
        old=profile.data["atlas"].get(s["location"])
        if old:return old
    return raw if raw.get("location")==s.get("location") else {}

def local_roads(s,profile=None):
    a=map_hint(s,profile)
    rows=a.get("roads") or []
    try:
        g=n.Grid.parse(s)
        return {(x,y) for y in range(g.y,g.y+len(g.rows)) for x in range(g.x,g.x+len(g.rows[0])) if y<len(rows) and x<len(rows[y]) and rows[y][x]=="p"}
    except (n.NavigationStop,TypeError,IndexError):return set()

def reachable(grid,start,blocked=(),limit=12):
    costs={start:0}
    parents={}
    q=deque([start])
    bad=set(blocked)
    while q:
        p=q.popleft()
        if costs[p]>=limit:continue
        for dx,dy in n.DIRECTIONS:
            t=p[0]+dx,p[1]+dy
            if t not in costs and grid.free(t) and (p,t) not in bad:
                costs[t]=costs[p]+1
                parents[t]=p
                q.append(t)
    return costs,parents

def global_dist(a,goals,blocked=()):
    rows=a.get("rows")
    w=a.get("width")
    h=a.get("height")
    if type(w) is not int or type(h) is not int or not _valid(rows,w,h,{".","#","?"}):return {}
    roads=a.get("roads")
    road_valid=_valid(roads,w,h,{"p",".","?"})
    def cell(p):
        x,y=p
        return rows[y][x] if 0<=x<w and 0<=y<h else "#"
    # Unknown cells are expensive speculative hints only. A local waypoint
    # may be verified while the rest of this tentative route is not.
    bad=set(blocked)
    d={p:0 for p in goals if cell(p)!="#"}
    q=[(v,p) for p,v in d.items()]
    heapq.heapify(q)
    while q:
        cost,p=heapq.heappop(q)
        if d[p]!=cost:continue
        for dx,dy in n.DIRECTIONS:
            t=p[0]+dx,p[1]+dy
            c=cell(t)
            if c=="#" or (t,p) in bad:continue
            step=4 if c=="?" else 0.65 if road_valid and roads[t[1]][t[0]]=="p" else 1.0
            v=cost+step
            if v<d.get(t,math.inf):
                d[t]=v
                heapq.heappush(q,(v,t))
    return d

def waypoint(s,grid,start,goals,seen,blocked=(),profile=None):
    """Choose a live reachable waypoint using a directed remembered route.
    Never select arbitrary far edges just because the same goal is blocked.
    """
    goals=set(goals)
    if not goals or start in goals:return None
    costs,parents=reachable(grid,start,blocked,limit=len(grid.rows)*len(grid.rows[0]))
    def prefix(p):
        # A frontier may require a long detour within the live 21x21 scan.
        # Walk only a bounded verified prefix, then rescan and replan.
        while costs[p]>12:p=parents[p]
        return p if p!=start else None
    # Directly reachable actual goals outrank speculative exploration.
    def visits(p):return seen.get(p,0) if hasattr(seen,"get") else int(p in seen)
    direct=[p for p in goals if p in costs and visits(prefix(p))<2]
    if direct:return prefix(min(direct,key=lambda p:(costs[p],p)))
    a=map_hint(s,profile)
    # A remembered map can predate a newly clear path or contain an edge
    # marked blocked by the global scanner. Overlay the current verified
    # local geometry before evaluating the distance field.
    rows=a.get("rows")
    if isinstance(rows,list):
        rows=rows.copy()
        for y,line in enumerate(grid.rows,grid.y):
            if 0<=y<len(rows) and 0<=grid.x and grid.x+len(line)<=len(rows[y]):
                rows[y]=rows[y][:grid.x]+line+rows[y][grid.x+len(line):]
        a={**a,"rows":rows}
    dist=global_dist(a,goals,blocked)
    raw=(s.get("nav") or {})
    w=a.get("width",raw.get("mapWidth"))
    h=a.get("height",raw.get("mapHeight"))
    rows=a.get("rows") or []
    def beyond_live(p):
        x,y=p
        if type(w) is int and type(h) is int and not (0<=x<w and 0<=y<h):return False
        if y<0 or x<0:return False
        if rows and y<len(rows) and x<len(rows[y]) and rows[y][x]=="#":return False
        return grid.cell(p)=="?"
    def edge(p):
        return any(beyond_live((p[0]+dx,p[1]+dy)) and (p,(p[0]+dx,p[1]+dy)) not in blocked for dx,dy in n.DIRECTIONS)
    candidates=[]
    base=dist.get(start,math.inf)
    for p,c in costs.items():
        if p==start or visits(p)>=2 or visits(prefix(p))>=2:continue
        # On a known route every waypoint must actually decrease the route
        # distance. Dist can decrease while Manhattan distance increases (detour).
        if p in dist and dist[p]<base-.01:
            score=dist[p]+c*.2+visits(p)*25
            candidates.append((score,-c,p))
    if candidates:return prefix(min(candidates)[2])
    # A stale or incomplete global distance field may strand a valid detour.
    # Only consider a genuinely unscanned neighbor, never a known wall or
    # an already visited edge, and never walk beyond current live geometry.
    def unknown_frontier(p):
        for dx,dy in n.DIRECTIONS:
            q=p[0]+dx,p[1]+dy
            if beyond_live(q) and (p,q) not in blocked:
                if not rows or q[1]>=len(rows) or q[0]>=len(rows[q[1]]) or rows[q[1]][q[0]]=="?":
                    return True
        return False
    fronts=[p for p in costs if p!=start and visits(p)==0 and visits(prefix(p))<2 and edge(p) and (start not in dist or unknown_frontier(p))]
    if fronts:
        return prefix(min(fronts,key=lambda p:(min(n.manhattan(p,g) for g in goals)+costs[p]*.2,-costs[p],p)))
    if s.get("modularVersion") and type(w) is int and type(h) is int:
        # A complete older atlas may disagree with the new local geometry.
        # Visit a NEW live reachable boundary only; do not cross unknown cells.
        def local_boundary(p):
            for dx,dy in n.DIRECTIONS:
                q=(p[0]+dx,p[1]+dy)
                if 0<=q[0]<w and 0<=q[1]<h and grid.cell(q)=="?" and (p,q) not in blocked:return True
            return False
        fresh=[p for p in costs if p!=start and visits(p)==0 and visits(prefix(p))<2 and local_boundary(p)]
        if fresh:
            return prefix(min(fresh,key=lambda p:(min(n.manhattan(p,g) for g in goals)+costs[p]*.2,-costs[p],p)))
    return None

def _approach_key(s,target):return f"{s['location']}:{target[0]},{target[1]}"
def approach_visits(s,profile,target):
    if not profile:return {}
    from knowledge import minutes
    row=profile.data.get("approach_history",{}).get(_approach_key(s,target),{})
    if row.get("date")!=f"{s['year']}:{s['season']}:{s['day']}" or minutes(s["time"])>=row.get("until",0):return {}
    out={}
    for k,v in row.get("points",{}).items():
        try:out[tuple(map(int,k.split(",")))]=int(v)
        except (ValueError,TypeError):pass
    return out

def note_approach(s,profile,target,actual,ok,attempted=None):
    if not profile:return
    from knowledge import minutes
    visits=approach_visits(s,profile,target)
    start=n.tile_of(s)
    for p in {start,actual}:visits[p]=visits.get(p,0)+1
    if not ok and attempted is not None:visits[attempted]=max(2,visits.get(attempted,0))
    rows=profile.data.setdefault("approach_history",{})
    rows[_approach_key(s,target)]={"date":f"{s['year']}:{s['season']}:{s['day']}","until":minutes(s["time"])+60,
                                 "points":{f"{p[0]},{p[1]}":v for p,v in list(visits.items())[-80:]}}
    if len(rows)>256:rows.pop(next(iter(rows)))
    profile.dirty=True

def remembered_water(s,profile):
    return [tuple(p) for p in map_hint(s,profile).get("refill",[]) if isinstance(p,(list,tuple)) and len(p)==2]

def failure_edges(s,profile):
    if not profile:return set()
    rows=profile.data["blocked_tiles"].get(s["location"],{})
    out=set()
    for key,v in rows.items():
        if not isinstance(v,dict) or v.get("date")!=f"{s['year']}:{s['season']}:{s['day']}":continue
        if s.get("navigationVersion",0)>=2 and v.get("navigationVersion",0)<2:continue
        try:
            if s["time"]<v["until"]:
                a,b=key.split(">")
                out.add((tuple(map(int,a.split(","))),tuple(map(int,b.split(",")))))
        except (ValueError,KeyError,TypeError):pass
    return out

def fail(s,profile,a,b):
    if not profile:return
    from knowledge import minutes
    rows=profile.data["blocked_tiles"].setdefault(s["location"],{})
    m=minutes(s["time"])+40
    rows[f"{a[0]},{a[1]}>{b[0]},{b[1]}"]={"date":f"{s['year']}:{s['season']}:{s['day']}","until":(m//60)*100+m%60,"navigationVersion":s.get("navigationVersion",0)}
    if len(rows)>256:rows.pop(next(iter(rows)))
    profile.dirty=True
