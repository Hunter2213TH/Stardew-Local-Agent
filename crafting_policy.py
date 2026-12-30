"""Useful recipes from the live learned-recipe table; never fabricate stock.
Placement is a separately verified native action on owned, accessible land.
"""
import life,homestead,projects,release,resource_reservation
from farming import plots_from
from navigation import Grid,tile_of,manhattan
import design
import atlas
NAMES={"Field Snack","Furnace","Scarecrow","Sprinkler","Quality Sprinkler","Preserves Jar","Keg"}
PLACE=NAMES-{"Field Snack"}
def state(p):return p.data.setdefault("craft_v21",{"placed":{},"made":{},"pending":{}})
def site(s,g,p):
    q=homestead.chest_site(s,g,p)
    if q and safe_site(s,g,p,q):return q
    return None
def safe_site(s,g,p,q):
    if s["location"]!="Farm" or q==tile_of(s) or not g.free(q) or q in homestead.exit_reserved(s):return False
    beds,aisles=homestead.plot_sets(p)
    if q in beds|aisles or q in atlas.local_roads(s,p) or plots_from(s).get(q,{}).get("kind")!="diggable":return False
    w=life.world(s)
    if not isinstance(w.get("objects"),list) or not isinstance(w.get("furniture"),list):return False
    if any((v.get("x"),v.get("y"))==q for v in w["objects"]+w["furniture"]):return False
    base=design.reachable(g,tile_of(s))
    return q in base and design.reachable(g,tile_of(s),q)==base-{q}
def useful(s,p,name):
    if name=="Field Snack":return s["energy"]<110 and not any(i.get("energyGain",0)>0 for i in s.get("inventory",[]))
    if name=="Furnace":return any(life.count_item(s,i)>=5 for i in ("(O)378","(O)380","(O)384"))
    plots=plots_from(s)
    crop=sum(v.get("kind")=="crop" for v in plots.values())
    if name=="Scarecrow":return crop>=3 and any(manhattan(tile_of(s),q)<=5 and v.get("kind")=="crop" for q,v in plots.items())
    if name in ("Sprinkler","Quality Sprinkler"):
        # No generic sprinkler placement: irrigation footprint must match a later
        # planned bed layout. Report as knowledge, not a wasted craft.
        return False
    if name in ("Preserves Jar","Keg"):return any(i.get("category") in (-75,-79) and i.get("count",0)>=3 for i in homestead.inventory(s))
    return False
def eligible(s,p,rec):
    if not release.enabled(s) or not p or s["location"]!="Farm" or s["time"]>=1730:return False
    name=rec.get("name")
    out=rec.get("output")
    if name not in NAMES or not out or not rec.get("craftable") or not rec.get("ingredients") or not useful(s,p,name):return False
    if not any(i<12 for i in homestead.estate(s).get("emptySlots",[])):return False
    if life.count_item(s,out)>0 or any(i.get("id")==out for c in homestead.estate(s).get("chests",[]) for i in c.get("items",[])):return False
    r=state(p)
    if name in PLACE and (r["placed"].get(name) or r["pending"].get(name) or not site(s,Grid.parse(s),p)):return False
    if r["made"].get(name)==life.date_key(s):return False
    if name in PLACE and any(v.get("id")==out for v in life.rows(life.world(s),"objects")):return False
    reserved=life.reserved_items(s)
    return None not in reserved and all(i["id"] not in reserved and life.count_item(s,i["id"])>=i["count"] and resource_reservation.may_remove(s,p,i,i["count"]) for i in rec["ingredients"])
def inject(s,g,p,add,action):
    if not release.enabled(s) or s["location"]!="Farm" or s["time"]>=1730:return
    for name,rec in projects.recipes(s).items():
        if name not in NAMES:continue
        out=rec.get("output")
        obj="craft_useful:"+name
        if name in PLACE and life.count_item(s,out)>0 and not state(p)["placed"].get(name) and useful(s,p,name):
            q=site(s,g,p)
            i=next((v for v in s.get("toolbar",[]) if v and v.get("id")==out),None)
            if q and i:
                action(obj+":place",life.Action("place_useful",q,i["slot"],out,object_id=name),"Install owned "+name+" at safe non-blocking farm site",104,"development",obj,True)
                continue
        if eligible(s,p,rec):
            add(obj,"estate","Craft useful learned "+name+" after checking material and quest reserves",{"action":"craft_useful",
                "recipe":name,"output":out,"quantity":rec["quantity"],"cost":rec["ingredients"]},95,"development",obj)
def matches(s,p,a):
    rec=projects.recipes(s).get(a.object_id)
    return bool(release.enabled(s) and p and rec and a.object_id in PLACE and rec.get("output")==a.item_id and a.item_id not in life.reserved_items(s) and None not in life.reserved_items(s) and safe_site(s,
        Grid.parse(s),p,a.tile))
def record(s,a,p,o,outcome):
    if not release.enabled(s) or outcome!="confirmed":return
    r=state(p)
    if o.kind=="estate" and o.data.get("action")=="craft_useful":
        n=o.data["recipe"]
        r["made"][n]=life.date_key(s)
        if n in PLACE:r["pending"][n]=o.data["output"]
        p.dirty=True
    elif o.kind=="life" and o.data.get("name")=="place_useful":
        n=o.data["object_id"]
        r["placed"][n]=list(o.data["tile"])
        r["pending"].pop(n,None)
        p.dirty=True
