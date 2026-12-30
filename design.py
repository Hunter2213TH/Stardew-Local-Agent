"""Locally observed farm blueprints and low-impact home decoration."""
from __future__ import annotations
from collections import deque
import agent
import life
import manager as m
import longrun as lr
from farming import plots_from, adjacent_path
from navigation import Grid, NavigationStop, tile_of, manhattan, DIRECTIONS, astar
from memory import Memory

def rectangle_plan(s,g,plots,hint):
    anchor=tile_of(s)
    zone=m.zones(plots,anchor)
    seed=m.select_seed(s)
    budget=lr.expansion_budget(s,g,plots,zone,seed,anchor,hint)
    candidates=[]
    for w,h in ((3,4),(4,3),(3,3),(2,4),(4,2),(3,2),(2,3),(2,2),(2,1),(1,2),(1,1)):
        if w*h>budget:continue
        for x,y in sorted(zone):
            patch=tuple((x+dx,y+dy) for dy in range(h) for dx in range(w))
            aisle=tuple((x+dx,y+h) for dx in range(w))
            if any(t not in zone or t==anchor or plots[t]["kind"] not in ("diggable","tilled") or not g.free(t) for t in patch):continue
            if any(not g.free(t) or plots.get(t,{}).get("kind")=="crop" for t in aisle):continue
            if not all(astar(g,anchor,t) for t in aisle):continue
            if not all(adjacent_path(g,anchor,t) for t in patch):continue
            candidates.append((-len(patch),min(manhattan(anchor,t) for t in patch),patch,aisle))
    patch=aisle=()
    if candidates:_,_,patch,aisle=min(candidates)
    care={t for t in zone if plots[t]["kind"]=="crop"} | set(patch)
    p=m.Plan(anchor,frozenset(zone),tuple(patch),frozenset(care),seed,m.date_of(s),
             "Rectangular live blueprint with a reserved walking aisle. Existing crops untouched except maintenance.")
    return p,aisle

def print_layout(s,g,plots,patch=(),aisle=(),decor=()):
    print("      "+"".join(str(x//10%10) for x in range(g.x,g.x+len(g.rows[0]))))
    print("      "+"".join(str(x%10) for x in range(g.x,g.x+len(g.rows[0]))))
    for y,row in enumerate(g.rows,g.y):
        out=[]
        for x,c in enumerate(row,g.x):
            t=(x,y)
            p=plots.get(t,{})
            if t==tile_of(s):c="@"
            elif t in patch:c="P"
            elif t in aisle:c="="
            elif t in decor:c="D"
            elif p.get("kind")=="crop":c="H" if p.get("ready") else "W" if p.get("watered") else "C"
            elif c=="." and p.get("kind")=="diggable":c="d"
            out.append(c)
        print(f"{y:4}  "+"".join(out))
    print("@ player | P proposed crop | = reserved aisle | D proposed decoration | C/W/H existing crop | # blocked")

def farm_layout():
    s=life.get_state()
    if s["location"]!="Farm":raise NavigationStop("Stand outdoors on the farm")
    g=Grid.parse(s)
    plots=plots_from(s)
    with Memory(s) as mem:
        mem.observe(s,plots)
        hint=mem.summary(s)
        plan,aisle=rectangle_plan(s,g,plots,hint)
        print_layout(s,g,plots,plan.new_tiles,aisle)
        lr.print_plan(plan,s,plots,hint)
        if not plan.new_tiles:
            print("No safe rectangular expansion in the visible zone with available seeds, energy or time.")
            return
        print("This will use up to",len(plan.new_tiles),"seeds and maintain the local crops. No clearing or demolition.")
        if input("Type APPLY to approve this exact crop blueprint: ").strip()!="APPLY":return
        lr.run(s,g,plots,plan,mem,hint,"v1_blueprint")

def reachable(g,start,blocked=None):
    blocked=set() if blocked is None else ({blocked} if isinstance(blocked,tuple) and len(blocked)==2 and all(isinstance(x,int) for x in blocked) else set(blocked))
    seen={start}
    q=deque([start])
    while q:
        x,y=q.popleft()
        for dx,dy in DIRECTIONS:
            t=x+dx,y+dy
            if t not in blocked and t not in seen and g.free(t):
                seen.add(t)
                q.append(t)
    return seen

def decoration_tiles(s,g):
    start=tile_of(s)
    w=life.world(s)
    if not isinstance(w.get("furniture"),list):return []
    base=reachable(g,start)
    forbidden=set()
    for f in life.rows(w,"furniture"):
        # Unknown footprint is conservatively treated as a 4x4 area.
        if type(f.get("x")) is int and type(f.get("y")) is int:
            width=f.get("w")
            height=f.get("h")
            for dx in range(width if type(width) is int and 1<=width<=8 else 4):
                for dy in range(height if type(height) is int and 1<=height<=8 else 4):
                    forbidden.add((f["x"]+dx,f["y"]+dy))
    for t in s.get("journeyTargets") or []:
        if isinstance(t,dict) and type(t.get("x")) is int and type(t.get("y")) is int:
            pos=t["x"],t["y"]
            forbidden.add(pos)
            forbidden.update((pos[0]+dx,pos[1]+dy) for dx,dy in DIRECTIONS)
    options=[]
    for t in base:
        if t==start or t in forbidden or manhattan(start,t)>8:continue
        if not adjacent_path(g,start,t):continue
        if reachable(g,start,blocked=t)!=(base-{t}):continue
        walls=sum(g.cell((t[0]+dx,t[1]+dy))=="#" for dx,dy in DIRECTIONS)
        options.append((-walls,manhattan(t,start),t))
    return [v[2] for v in sorted(options)[:8]]

def home_decor():
    s=life.get_state()
    if s["location"]!="FarmHouse":raise NavigationStop("Stand inside your farmhouse.")
    g=Grid.parse(s)
    options=decoration_tiles(s,g)
    print_layout(s,g,{},decor=options)
    print("Suggested empty one-tile locations (all preserve currently reachable walking paths):",options)
    print("Current furniture:",life.rows(life.world(s),"furniture"))
    owned=[i for i in s.get("toolbar",[]) if i and i.get("furnitureW")==1 and i.get("furnitureH")==1]
    for i in owned:print("Toolbar",i["slot"]+1,i["name"])
    if not owned or not options:
        print("Preview only. Move one owned 1x1 furniture into the toolbar and try again; no existing furniture moved.")
        return
    sl=int(input("Toolbar number for owned 1x1 furniture (0 cancels): "))-1
    item=next((i for i in owned if i["slot"]==sl),None)
    if not item:return
    xy=tuple(map(int,input("Choose approved X Y: ").split()))
    if xy not in options:raise NavigationStop("Tile not in proposed safe list")
    print("Place ONE",item["name"],"at",xy)
    if input("Type PLACE to approve: ").strip()!="PLACE":return
    life.perform(s,life.Action("place",xy,sl,item["id"]),approved=True)

def building_site(s,project):
    """Propose one observed empty site, not a construction authorization."""
    if s["location"]!="Farm":return None
    g=Grid.parse(s)
    plots=plots_from(s)
    start=tile_of(s)
    width,height=project.get("size",[None,None])
    if type(width) is not int or type(height) is not int or not 1<=width<=8 or not 1<=height<=8:return None
    w=life.world(s)
    reserved=set()
    for t in s.get("journeyTargets") or []:
        if t.get("kind") in ("door","warp"):reserved.add((t["x"],t["y"]))
    for b in life.rows(w,"buildings"):
        x,y,bw,bh=(b.get(k) for k in ("x","y","w","h"))
        if all(type(v) is int for v in (x,y,bw,bh)) and 1<=bw<=30 and 1<=bh<=30:
            reserved.update((x+dx,y+dy) for dx in range(bw) for dy in range(bh))
    base=reachable(g,start)
    opts=[]
    for y in range(g.y,g.y+len(g.rows)-height):
        for x in range(g.x,g.x+len(g.rows[0])-width+1):
            site={(x+dx,y+dy) for dx in range(width) for dy in range(height)}
            aisle={(x+dx,y+height) for dx in range(width)}
            if start in site or any(t in reserved or not g.free(t) for t in site|aisle):continue
            if any(plots.get(t,{}).get("kind") in ("crop","tilled","water_source") for t in site):continue
            if not aisle<=reachable(g,start,site):continue
            if reachable(g,start,site)!=(base-site):continue
            opts.append((manhattan(start,(x,y)),(x,y),site,aisle))
    if not opts:return None
    _,origin,site,aisle=min(opts,key=lambda a:(a[0],a[1]))
    return origin,site,aisle
