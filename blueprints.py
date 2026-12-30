"""Original reusable zoning patterns; no copied farm images or coordinates."""
import audit
PATTERNS={
 "market_garden":{"label":"Compact market garden","beds":[[3,3],[3,4],[2,3],[2,2]],"aisle":1,"zones":["crops",
     "storage","shipping","water","orchard"],"principle":"Compact beds and short daily walking"},
 "orchard_village":{"label":"Orchard courtyard","beds":[[3,3],[2,3],[2,2]],"aisle":2,"zones":["crops","orchard","home","animals","storage"],"principle":"Wide connected paths and space for trees"},
 "ranch_pasture":{"label":"Pasture and produce","beds":[[2,3],[3,3],[2,2]],"aisle":2,"zones":["animals","hay",
     "crops","storage","shipping"],"principle":"Keep animal grazing and entrance routes separate"},
 "artisan_grid":{"label":"Artisan work district","beds":[[4,3],[3,3],[3,4],[2,2]],"aisle":1,"zones":["crops","storage",
     "processing","shipping","animals"],"principle":"Transport-efficient workflow; future sheds near shipping"},
}
def select(s,p):
    import progression,audit
    old=p.data.get("farm_blueprint",{})
    if old.get("id") in PATTERNS:return old
    stage,m=progression.assess(s,p)
    ident="ranch_pasture" if m["animal_count"]>=3 else "artisan_grid" if stage=="late" else "orchard_village" if m["house_level"]>=1 else "market_garden"
    row={"id":ident,**PATTERNS[ident],"selected_at":s["time"],"stage":stage}
    if getattr(p,"preview",False):return row
    p.data["farm_blueprint"]=row
    p.dirty=True
    audit.emit("farm_blueprint",s,row,action="design",outcome="planned")
    return row


def commit(s,p,ident):
    # Never silently move a previously seeded layout. Style choice before
    # physical beds are made; later changes require the existing retirement plan.
    if ident not in PATTERNS or p.data.get("farm_blueprint",{}).get("id")==ident:return
    if p.data.get("beds"):
        if s.get("missionVersion"):
            from life import date_key
            prior=p.data.get("future_blueprint")
            if not prior or prior.get("id")!=ident:
                p.data["future_blueprint"]={"id":ident,**PATTERNS[ident],"state":"wait_for_harvest_and_live_site_validation","date":date_key(s)}
                p.dirty=True
                audit.emit("blueprint_future",s,p.data["future_blueprint"],action="design",outcome="planned")
        return
    p.data["farm_blueprint"]={"id":ident,**PATTERNS[ident],"selected_at":s["time"]}
    p.dirty=True
    audit.emit("farm_blueprint",s,p.data["farm_blueprint"],action="design",outcome="planned")
