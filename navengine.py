"""V1.4 CPU navigation. Runtime map geometry is a hint, never input authority.

The global search sees portal groups and actual arrival positions, the local
search sees collision cells. Only a live verified prefix can be executed.
No game assets, position writes, or LLM calls in this module.
"""
from __future__ import annotations
from collections import Counter
from dataclasses import dataclass, field
import hashlib
import heapq
import math

import atlas
import navigation as n

VERSION = 2
PREFIX = 10

@dataclass
class View:
    rows: list[str]
    roads: list[str]
    complete: bool = False
    width: int = 0
    height: int = 0

    def cell(self, p):
        x,y=p
        return self.rows[y][x] if 0<=x<self.width and 0<=y<self.height else "#"

    def cost(self, p, optimistic):
        c=self.cell(p)
        if c=="#":return math.inf
        if c=="?":return 5.0 if optimistic else math.inf
        x,y=p
        return .65 if self.roads and self.roads[y][x]=="p" else 1.0

def view_from(s, profile=None, location=None):
    loc=location or s["location"]
    live=loc==s["location"]
    old=profile.data.get("atlas",{}).get(loc,{}) if profile else {}
    raw=(s.get("atlas") or {}) if live else {}
    if raw.get("location")!=loc:raw={}
    nav=(s.get("nav") or {}) if live else {}
    w=raw.get("width",nav.get("mapWidth",old.get("width")))
    h=raw.get("height",nav.get("mapHeight",old.get("height")))
    if type(w) is not int or type(h) is not int or not (1<=w<=256 and 1<=h<=256 and w*h<=50000):return None
    def valid(a,key,alphabet):return atlas._valid(a.get(key),w,h,alphabet)
    # Discard an incompatible map layout, even if the name is unchanged.
    compatible=not (raw.get("mapRevision") and raw["mapRevision"]!=old.get("mapRevision"))
    rows=old["rows"].copy() if compatible and valid(old,"rows",{".","#","?"}) else ["?"*w for _ in range(h)]
    if valid(raw,"rows",{".","#","?"}):
        rows=["".join(a if b=="?" else b for a,b in zip(prior,new)) for prior,new in zip(rows,raw["rows"])]
    roads=raw["roads"] if valid(raw,"roads",{"p",".","?"}) else old["roads"] if compatible and valid(old,"roads",{"p",".","?"}) else []
    if live:
        try:
            g=n.Grid.parse(s)
            for y,line in enumerate(g.rows,g.y):
                if 0<=y<h and 0<=g.x and g.x+len(line)<=w:
                    rows[y]=rows[y][:g.x]+line+rows[y][g.x+len(line):]
            x,y=n.tile_of(s)
            if 0<=x<w and 0<=y<h:rows[y]=rows[y][:x]+"."+rows[y][x+1:]
        except n.NavigationStop:pass
    complete=all("?" not in row for row in rows)
    return View(rows,roads,complete,w,h)

def shortest(view,start,goals,blocked=(),optimistic=False):
    """Multi-goal weighted A*, including detours which increase Manhattan distance."""
    goals={p for p in goals if view.cost(p,optimistic)<math.inf or p==start}
    if not goals:return None
    if start in goals:return [start],0.
    bad=set(blocked)
    dist={start:0.}
    parent={}
    queue=[]
    def h(p):return .65*min(n.manhattan(p,t) for t in goals)
    heapq.heappush(queue,(h(start),0.,start))
    while queue:
        _,cost,p=heapq.heappop(queue)
        if cost!=dist[p]:continue
        if p in goals:
            path=[p]
            while p in parent:
                p=parent[p]
                path.append(p)
            return path[::-1],cost
        for dx,dy in n.DIRECTIONS:
            q=(p[0]+dx,p[1]+dy)
            if (p,q) in bad:continue
            v=cost+view.cost(q,optimistic)
            if v<dist.get(q,math.inf):
                dist[q]=v
                parent[q]=p
                heapq.heappush(queue,(v+h(q),v,q))
    return None

def planned(view,start,goals,blocked=()):
    if view is None:return None
    result=shortest(view,start,goals,blocked)
    if result is None and not view.complete:result=shortest(view,start,goals,blocked,True)
    return result

def fingerprint(view):
    if view is None:return ""
    return hashlib.blake2s("\n".join(view.rows).encode(),digest_size=12).hexdigest()

@dataclass
class Search:
    # A frontier may require walking back along a known corridor, but not
    # repeatedly choosing the same frontier or repeating the same move.
    attempts: Counter = field(default_factory=Counter)
    visits: Counter = field(default_factory=Counter)
    frontiers: set = field(default_factory=set)
    failed: set = field(default_factory=set)
    last: tuple | None = None
    no_progress: int = 0
    last_prefix: list = field(default_factory=list)
    last_blocks: set = field(default_factory=set)

    def observe(self,p):
        self.visits[p]+=1
        if p==self.last:self.no_progress+=1
        else:self.no_progress=0
        self.last=p

    def choose(self,view,grid,start,goals,blocked=()):
        bad=set(blocked)|self.failed
        # Try alternate corridors before abandoning a whole portal group.
        # Repeated waypoint selection invalidates only the first directed step,
        # not all exits to the destination.
        for _ in range(4):
            path=planned(view,start,goals,bad)
            if not path:break
            full,cost=path
            prefix=[start]
            for p in full[1:PREFIX+1]:
                if not grid.free(p) or (prefix[-1],p) in bad:break
                prefix.append(p)
            if len(prefix)>1:
                end=prefix[-1]
                key=(start,end,prefix[1])
                if self.attempts[key]<2 and self.visits[end]<4:
                    self.attempts[key]+=1
                    self.last_prefix=prefix
                    self.last_blocks=bad.copy()
                    return end,{"mode":"corridor","remaining":len(full)-1,"cost":round(cost,2),"prefix":prefix}
                bad.add((start,prefix[1]))
                continue
            if start in goals:return start,{"mode":"arrived","remaining":0}
            break
        # Only explore real unknown boundaries. A fully known disconnected
        # map is a route failure, NOT permission to repeatedly visit edges.
        if view is None or view.complete:return None
        costs,parents=atlas.reachable(grid,start,bad,limit=grid_width(grid)*len(grid.rows))
        candidates=[]
        for p,cost in costs.items():
            if p==start or p in self.frontiers:continue
            if not any(view.cell((p[0]+dx,p[1]+dy))=="?" and (p,(p[0]+dx,p[1]+dy)) not in bad for dx,dy in n.DIRECTIONS):continue
            path=[p]
            while path[-1]!=start:path.append(parents[path[-1]])
            path.reverse()
            end=path[min(PREFIX,len(path)-1)]
            if self.attempts[start,end,path[1]]>=2 or self.visits[end]>=4:continue
            estimate=min((n.manhattan(p,g) for g in goals),default=0)
            candidates.append((cost+estimate+5*self.visits[p],p,end,path))
        if not candidates:return None
        _,p,end,path=min(candidates)
        if p==end:self.frontiers.add(p)
        self.attempts[start,end,path[1]]+=1
        self.last_prefix=path[:PREFIX+1]
        self.last_blocks=bad.copy()
        return end,{"mode":"frontier","frontier":p,"prefix":path[:PREFIX+1]}

    def result(self,start,goal,actual,ok):
        if not ok:
            if actual==start and len(self.last_prefix)>1:self.attempts[start,goal,self.last_prefix[1]]=2
            if actual in self.last_prefix:
                i=self.last_prefix.index(actual)
                if i+1<len(self.last_prefix):self.failed.add((actual,self.last_prefix[i+1]))
        if ok and actual==goal:self.no_progress=0

def grid_width(g):return len(g.rows[0]) if g.rows else 0

def portal_stands(s,targets):
    import journey
    return {p for t in targets for p in journey.approach_stands(s,t)}

def ordinary_blocks(s):
    import journey
    return {((t.tile[0]+dx,t.tile[1]+dy),t.tile) for t in journey.targets_from(s) for dx,dy in n.DIRECTIONS}

def remembered_stands(profile,loc,dest):
    if not profile:return set()
    a=profile.data.get("atlas",{}).get(loc,{})
    stands=set()
    for t in a.get("targets",[]):
        if not isinstance(t,dict) or t.get("destination")!=dest or t.get("kind") not in ("warp","door"):continue
        x,y=t.get("x"),t.get("y")
        if type(x) is not int or type(y) is not int:continue
        if t["kind"]=="door" and (dest=="FarmHouse" or dest.startswith(("Barn","Coop","AnimalHouse"))):stands.add((x,y+1))
        else:stands.update((x+dx,y+dy) for dx,dy in n.DIRECTIONS)
        for lane in a.get("exitLanes",[]):
            if lane.get("targetX")==x and lane.get("targetY")==y and lane.get("destination")==dest and type(lane.get("standX")) is int and type(lane.get("standY")) is int:
                stands.add((lane["standX"],lane["standY"]))
    return stands

class Router:
    """Dijkstra on (map, entry portal), scoring the actual local approach.
    Unvisited maps remain tentative; no route authorizes a native transition.
    """
    def __init__(self,s,graph,profile=None,*,live_targets=None):
        self.s=s
        self.graph=graph
        self.profile=profile
        self.cache={}
        self.views={}
        self.targets={}
        self.actual=n.tile_of(s)
        import daily
        self.closed_shops={d for d in daily.SHOP_HOURS if not daily.shop_open(s,d)}
        import journey
        import portal_memory
        for t in (portal_memory.available(s, journey.targets_from(s), profile) if live_targets is None else live_targets):
            if t.kind in ("door","warp"):self.targets.setdefault(t.destination,[]).append(t)
        self.bad=ordinary_blocks(s)|atlas.failure_edges(s,profile)

    def view(self,loc):
        if loc not in self.views:self.views[loc]=view_from(self.s,self.profile,loc)
        return self.views[loc]

    def arrival(self,a,b):
        if not self.profile:return None
        values=self.profile.data.get("portal_arrivals",{}).get(a+">"+b,[])
        if values and isinstance(values[-1],list) and len(values[-1])==2 and all(type(i) is int for i in values[-1]):return tuple(values[-1])
        return None

    def cost(self,loc,prev,dest):
        key=(loc,prev,dest)
        if key in self.cache:return self.cache[key]
        start=self.actual if prev is None and loc==self.s["location"] else self.arrival(prev,loc) if prev else None
        targets=self.targets.get(dest,[]) if loc==self.s["location"] else []
        goals=portal_stands(self.s,targets) if targets else remembered_stands(self.profile,loc,dest)
        view=self.view(loc)
        value=30.
        if self.profile:
            values=self.profile.data.get("travel",{}).get(loc+">"+dest,[])
            if values:value=max(10,sum(values)/len(values))
        if view and start is not None and goals:
            path=planned(view,start,goals,self.bad if loc==self.s["location"] else ())
            if path:
                p,cost=path
                value=max(10,cost*0.7+8, value*.65)
                if any(view.cell(q)=="?" for q in p):value+=15
            else:
                # A remembered collision can be stale/clearable: costly, not
                # an irreversible assertion that the game has no passage.
                value+=150 if loc!="Farm" else 65
                if self.s.get("navigationVersion",0)>=2 and view.complete and loc!=self.s["location"]:
                    value+=300
        elif not goals or start is None:value+=15
        self.cache[key]=value
        return value

    def entry_compatible(self,loc,prev,dest,initial=False):
        # Backwoods has an upper Farm/Mountain path and a lower BusStop/Tunnel
        # road before the community shortcut. Never infer their connectivity
        # just because both exits share the same map name.
        upper={"Farm","Mountain"}
        lower={"BusStop","Tunnel"}
        if loc!="Backwoods" or not ((prev in upper and dest in lower) or (prev in lower and dest in upper)):
            return True
        view=self.view(loc)
        start=self.actual if initial else self.arrival(prev,loc)
        goals=portal_stands(self.s,self.targets.get(dest,[])) if initial else remembered_stands(self.profile,loc,dest)
        return bool(view and view.complete and start is not None and goals and shortest(view,start,goals,self.bad if initial else ()))

    def route(self,goal,avoid=(),*,entry=None,blocked_entries=(),used=()):
        source=self.s["location"]
        if source==goal:return [source]
        bad=set(avoid)
        blocked_entries=set(blocked_entries)
        used=set(used)
        q=[(0.,(source,))]
        best={(source,entry):0.}
        while q:
            cost,path=heapq.heappop(q)
            loc=path[-1]
            prev=path[-2] if len(path)>1 else entry
            if cost!=best.get((loc,prev)):continue
            if loc==goal:return list(path)
            for dest in sorted(self.graph.get(loc,())):
                if (loc,dest) in bad or dest in self.closed_shops or (prev,loc,dest) in blocked_entries:continue
                # No duplicate directed leg within one itinerary. An alternate
                # entrance is allowed only through a genuinely different edge.
                if (loc,dest) in zip(path,path[1:]):continue
                if self.s.get("navigationVersion",0)>=2 and (dest in path or not self.entry_compatible(loc,prev,dest,len(path)==1)):continue
                step=self.cost(loc,None if len(path)==1 else prev,dest)
                if (loc,dest) in used:step+=100
                v=cost+step
                if v<best.get((dest,loc),math.inf):
                    best[dest,loc]=v
                    heapq.heappush(q,(v,path+(dest,)))
        return None

    def eta(self,path):
        if not path:return 120
        return math.ceil(sum(self.cost(a,path[i-1] if i else None,b) for i,(a,b) in enumerate(zip(path,path[1:]))))
