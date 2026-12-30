"""CPU control for the ordinary Mines. Geometry is always live; no forced warp."""
import re
from navigation import manhattan,tile_of,Grid
import life,daily,journey,atlas
import knowledge
def floor(s):
    m=re.fullmatch(r"UndergroundMine(\d+)",str(s.get("location","")))
    return int(m[1]) if m and 1<=int(m[1])<=120 else 0

def threats(s,radius=5):
    return sorted([v for v in (s.get("daily") or {}).get("monsters",[]) if v.get("health",1)>0 and manhattan(tile_of(s),(v["x"],v["y"]))<=radius],
                  key=lambda v:manhattan(tile_of(s),(v["x"],v["y"])))

def record(s,p):
    if not p:return
    f=floor(s)
    if not f:return
    m=p.data.setdefault("mine_progress",{})
    m["deepest"]=max(m.get("deepest",0),f)
    # A procedural floor's old rocks/enemies must not authorize current play.
    row=m.setdefault("floors",{}).setdefault(str(f),{})
    row.update({"visits":row.get("visits",0)+int(m.get("last_floor")!=f),"last_seen":life.date_key(s),"ladder_seen":any(t.destination=="UndergroundMine"+str(f+1) for t in journey.targets_from(s)),
        "exit_seen":any(x.get("kind")=="mine_exit" for x in daily.info(s).get("chores",[]))})
    m["last_floor"]=f
    p.dirty=True

def populate(s,g,tool,add,action,travel,behavior=None,seen=()):
    """Only mine-related candidates during a mine mission. No villagers or random trips."""
    from dataclasses import asdict
    pos=tile_of(s)
    level=floor(s)
    near=threats(s)
    energy=s["energy"]
    health=s["health"]
    t=s["time"]
    sword=next((i for i in s.get("toolbar",[]) if i and i.get("toolType")=="MeleeWeapon"),None)
    pick=next((i for i in s.get("toolbar",[]) if i and i.get("toolType")=="Pickaxe"),None)
    exit_now=t>=1730 or energy<25 or health<55 or not sword
    # Food only using currently verified native energy rules (health restores as a benefit).
    if energy<=35:
        for i in daily.food_choices(s):
            for dx,dy in ((1,0),(-1,0),(0,1),(0,-1)):
                q=pos[0]+dx,pos[1]+dy
                if g.free(q) and all((v["x"],v["y"])!=q for v in near):
                    add("mine_food:"+i["id"],"eat","Recover before more mining",asdict(life.Action("eat",q,i["slot"],i["id"])),145,"rest","energy")
                    break
    if near and sword and health>=45 and energy>=12:
        for v in near:
            q=(v["x"],v["y"])
            distance=manhattan(pos,q)
            if distance==1:
                # HP and current tile changes create a fresh verified strike;
                # never authorize repeat strikes from an unchanged snapshot.
                key=f"fight:{v['id']}:{q}:{v.get('health')}"
                add(key,"life","Defend before mining",asdict(life.Action("fight",q,sword["slot"],sword["id"],object_id=v["id"])),150,"combat","defend")
        if not exit_now:
            for v in near[:2]:
                q=v["x"],v["y"]
                if manhattan(pos,q)>1:
                    action("combat:"+str(q),life.Action("fight",q,sword["slot"],sword["id"],object_id=v["id"]),
                        "Approach a live hostile monster only after evaluating local collision",125,"combat","defend",True)
    # Exit always remains an actionable alternative, independent of mining quota.
    if tool:
        for ch in daily.info(s).get("chores",[]):
            if ch.get("kind")=="mine_exit":
                q=ch["x"],ch["y"]
                ident=f"mine_exit:{level}:{s['time']//30}"
                action(ident,life.Action("mine_exit",q,tool["slot"],tool["id"],object_id=ch["id"]),"Return to entrance via verified up ladder",140 if exit_now else 60,"rest","mine_exit",True)
    if exit_now or near:return
    # New frontier is an extension of the same mine mission, not a wandering
    # objective. Only use a live reachable tile bordering genuinely unknown space.
    if behavior and t<1500 and energy>=40 and health>=65:
        import agency
        edges=agency.route_edges(s)|atlas.failure_edges(s,knowledge.ACTIVE)
        reached,_=atlas.reachable(g,pos,edges,limit=12)
        frontier=[p for p in reached if p!=pos and reached[p]>=4 and
                  (s["location"],p) not in seen and
                  any(g.cell((p[0]+dx,p[1]+dy))=="?" for dx,dy in agency.DIRECTIONS)]
        for p in sorted(frontier,key=lambda p:(-reached[p],p))[:2]:
            add("mine_scout:"+str(p),"explore","Inspect a new reachable mine frontier for ore or a ladder",{"tile":p},67,"mining","mine_scout:"+str(p))

    # A spawned down ladder beats breaking more ordinary stones.
    if health>=65 and energy>=35 and t<1530 and level<120:
        for target in journey.targets_from(s):
            if target.destination=="UndergroundMine"+str(level+1):
                travel(target.destination,"Descend actual native ladder toward next elevator checkpoint",118,"mining","mine_descent:"+str(level))
        # Do not return early if the ladder is present but every path is
        # blocked; the scheduler can still choose a verified nearby rock.
    if pick and energy>=25:
        debris=sorted(life.rows(life.world(s),"debris"),key=lambda d:(manhattan(pos,(d["x"],d["y"])),str(d.get("id"))))
        for d in debris[:14]:
            if d.get("tool")!="Pickaxe" or (pick.get("upgradeLevel") or 0)<d.get("requiredUpgrade",0):continue
            q=d["x"],d["y"]
            action(f"mine:{q}:{d['id']}",life.Action("clear",q,pick["slot"],pick["id"],object_id=d["id"]),"Clear a nearby verified rock or ore; watch for a new ladder",90,"mining","mine_rock:"+str(q),True)
