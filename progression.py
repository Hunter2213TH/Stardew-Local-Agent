"""Evidence-based strategic targets, not a script of predetermined actions."""
import knowledge
EARLY=("crops","clearing","storage","income","shopping","home","blueprint","quests","social","fishing","mining","animals","development")
MID=("crops","income","storage","clearing","development","animals","quests","mining","shopping","social","home","fishing","blueprint")
LATE=("crops","quests","development","animals","home","income","mining","social","storage","clearing","shopping","fishing","blueprint")

def enabled(s):return s.get("goalVersion")==1

def metrics(s,p):
    data=p.data if p else {}
    farm=data.get("farm_progress",{})
    e=s.get("estate") or {}
    tools=[i for i in s.get("toolbar",[]) if i and i.get("tool")]
    upgrades=sum((i.get("upgradeLevel") or 0)>0 for i in tools)
    beds=data.get("beds",[])
    return {"beds":sum(len(b.get("tiles",[])) for b in beds),"crop_tiles":farm.get("crops",0),
            "cleared":farm.get("cleared",0),"upgraded_tools":upgrades,"gold":s.get("money",0),
            "mine_depth":max(data.get("mine_progress",{}).get("deepest",0),(s.get("daily") or {}).get("mineDepth",0) or 0),
            "animal_count":farm.get("animals",0),"house_level":farm.get("house",0),
            "capacity":e.get("capacity",0) or 0}

def assess(s,p):
    m=metrics(s,p)
    foundation=m["beds"]>=24 and m["crop_tiles"]>=8 and m["cleared"]>=20 and (s.get("farmFirstVersion") or m["upgraded_tools"]>=1 or m["gold"]>=5000)
    advanced=foundation and m["beds"]>=60 and m["upgraded_tools"]>=3 and m["mine_depth"]>=80 and m["animal_count"]>=4 and m["house_level"]>=1
    return ("late" if advanced else "mid" if foundation else "early"),m

def observe(s,p):
    if not enabled(s) or not p:return
    from farming import plots_from
    import life
    f=p.data.setdefault("farm_progress",{})
    if s["location"]=="Farm":
        try:
            count=sum(v.get("kind")=="crop" and not v.get("dead") for v in plots_from(s).values())
            f["crops"]=max(count,f.get("crops",0))
        except Exception:pass
        f["animals"]=max(f.get("animals",0),len((s.get("daily") or {}).get("animals",[])))
    if s["location"].startswith(("FarmHouse","Barn","Coop","AnimalHouse")):
        f["animals"]=max(f.get("animals",0),len((s.get("daily") or {}).get("animals",[])))
    w=s.get("world") or {}
    if type(w.get("houseLevel")) is int:f["house"]=max(f.get("house",0),w["houseLevel"])
    old=p.data.get("progression",{})
    stage,m=assess(s,p)
    if old.get("stage")!=stage:
        import audit
        audit.emit("progression_stage",s,{"old":old.get("stage"),"stage":stage,"metrics":m},action="strategy",outcome="planned")
    p.data["progression"]={"stage":stage,"metrics":m}
    p.dirty=True
    # Complete catalog is factual local runtime metadata, not a generated quest list.
    catalog=(s.get("daily") or {}).get("questCatalog")
    if isinstance(catalog,list) and catalog:
        p.data["quest_catalog"]={str(q["id"]):q for q in catalog if isinstance(q,dict) and "id" in q}
    for q in life.rows(w,"quests"):
        if q.get("id"):p.data.setdefault("quest_observed",{})[str(q["id"])]=q

def priorities(s,p,model_order=()):
    stage,_=assess(s,p)
    base={"early":EARLY,"mid":MID,"late":LATE}[stage]
    # Model can rank tasks within broad priority bands, not replace the
    # owner's progression objectives with a full-day speculative mine trip.
    bands=(4,8,len(base)) if stage=="early" else (3,8,len(base))
    order=[]
    start=0
    for stop in bands:
        part=base[start:stop]
        order+=sorted(part,key=lambda f:(model_order.index(f) if f in model_order else len(model_order)+part.index(f)))
        start=stop
    return order

def record(s,p,o,report):
    if not enabled(s) or not p:return
    if s["location"]=="Farm" and o.data.get("name")=="clear" and report.get("productive") and report.get("outcome","confirmed")!="partial":
        f=p.data.setdefault("farm_progress",{})
        f["cleared"]=f.get("cleared",0)+1
        p.dirty=True
