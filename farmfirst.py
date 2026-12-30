"""Non-negotiable stage/mission gates. The model chooses only eligible tasks."""
import life,progression
import inventory_brain
import knowledge
FARM_FAMILIES={"crops","clearing","storage","income","home","blueprint","development","animals"}
MINE_FAMILY="mining"

def enabled(s):return s.get("farmFirstVersion")==1
def mine_location(loc):return loc=="Mine" or str(loc).startswith("UndergroundMine")
def stage(s,p):return progression.assess(s,p)[0]
def session(s,p,create=True):
    if p is None:return {}
    m=p.data.setdefault("mine_progress",{}) if create else p.data.get("mine_progress",{})
    row=m.get("session_plan")
    if not isinstance(row,dict) or row.get("date")!=life.date_key(s):
        row={"date":life.date_key(s),"status":"available","misses":0,"rocks":0,"descents":0}
        if create:
            m["session_plan"]=row
            p.dirty=True
    return row

def max_health(s):
    h=s.get("maxHealth",100)
    return h if type(h) in (int,float) and h>0 else 100

def can_visit_mine(s,p):
    """After foundation only, allow the entrance/cutscene visit even if the
    starter weapon has not yet been received. Never enter a hostile floor
    without an actual weapon. One entrance expedition per game day."""
    if not enabled(s):return True
    if stage(s,p)=="early":return False
    row=session(s,p)
    if row.get("status") in ("retreat","closed"):return False
    tools={i.get("toolType") for i in s.get("toolbar",[]) if i}
    if "Pickaxe" not in tools:return False
    if row.get("status")=="active":
        return s["location"]=="Mine" and s["time"]<1400 and s["energy"]>=80 and s["health"]>=.75*max_health(s)
    return 1000<=s["time"]<1400 and s["energy"]>=100 and s["health"]>=.85*max_health(s)

def can_start_mine(s,p):
    if not enabled(s):return True
    return can_visit_mine(s,p) and any(i and i.get("toolType")=="MeleeWeapon" for i in s.get("toolbar",[]))

def can_travel_mine(s,p,destination):
    return can_visit_mine(s,p) if destination=="Mine" else can_start_mine(s,p)

def mine_option(o):
    goal=o.data.get("goal")
    return o.family=="mining" or (o.kind=="travel" and mine_location(goal)) or o.data.get("name")=="mine_elevator"
def allowed(s,p,o):
    if not enabled(s) or str(s["location"]).startswith("UndergroundMine"):return True
    return not mine_option(o) or can_travel_mine(s,p,o.data.get("goal"))
def filter_options(s,p,opts):return [o for o in opts if allowed(s,p,o)]

def observe(s,p):
    if not enabled(s) or not p:return
    row=session(s,p)
    loc=s["location"]
    last=row.get("location")
    if loc.startswith("UndergroundMine"):
        if row["status"]=="available":
            row.update(status="active",started=s["time"],entry_floor=loc)
        if row["status"]=="closed":row["status"]="retreat"
        if last and last.startswith("UndergroundMine") and last!=loc:
            row["descents"]=row.get("descents",0)+1
    elif last and last.startswith("UndergroundMine"):
        row["status"]="closed"
        row["finished"]=s["time"]
    elif loc=="Mine" and row["status"]=="available" and stage(s,p)!="early":
        row.update(status="active",started=s["time"])
    elif row["status"]=="active" and loc!="Mine":
        row["status"]="closed"
    row["location"]=loc
    p.dirty=True

def retreat(s,p,reason):
    row=session(s,p)
    if row and row.get("status")!="retreat":
        import audit
        row.update(status="retreat",reason=reason)
        p.dirty=True
        audit.emit("mine_retreat",s,{"reason":reason,"health":s.get("health"),"energy":s.get("energy"),"mission":dict(row)},action="mine_exit",outcome="planned")

def record(s,p,o,outcome,report):
    if not enabled(s) or not p:return
    row=session(s,p)
    if o.kind=="mine_native" and o.data.get("verb")=="fight":
        if outcome=="confirmed":row["misses"]=0
        else:row["misses"]=row.get("misses",0)+1
    if s["location"].startswith("UndergroundMine") and o.data.get("name")=="clear" and outcome=="confirmed":
        if o.id.startswith("mine_escape_clear:"):row["escape_clears"]=row.get("escape_clears",0)+1
        else:row["rocks"]=row.get("rocks",0)+1
    p.dirty=True

def farm_choice(s,opts,a,p):
    """Priority work before discretionary trips; optional extra farm work
    remains legal after quota. No return-home reset if a local route is blocked."""
    if not enabled(s) or stage(s,p)!="early":return None
    if mine_location(s["location"]):return None
    now=knowledge.minutes(s["time"])
    allowed=filter_options(s,p,opts)
    urgent=[o for o in allowed if o.kind=="sleep" or o.family=="rest" and o.objective=="night"]
    if urgent:return max(urgent,key=lambda o:o.score)
    if s["location"] not in ("Farm","FarmHouse"):
        return None # finish actual shopping/quest; return option is supplied separately
    if s["energy"]<18:return None
    cooldown=(a or {}).get("deferred_until",{})
    candidates=[o for o in allowed if o.family in FARM_FAMILIES and o.kind!="wait" and
                o.kind!="building_plan" and (o.kind!="travel" or o.data.get("goal") in ("Farm","FarmHouse")) and
                (o.kind=="refill_water" or now>=cooldown.get(o.family,0))]
    if not candidates:return None
    def rank(o):
        if o.kind=="refill_water" or o.kind=="farm" and o.data.get("dry_or_ripe",0)>0:return (5,o.score)
        if o.data.get("name")=="parcel":return (5,o.score)
        if o.family=="storage" and inventory_brain.pressure(s)>=.75:return (5,o.score)
        active=(a or {}).get("active_block") or {}
        if active.get("family")==o.family and active.get("movement",0)<7 and active.get("failures",0)<2:return (4,o.score)
        if o.family=="crops":return (3,o.score)
        if o.family=="clearing":return (2,o.score)
        return (1,o.score)
    return max(candidates,key=rank)
