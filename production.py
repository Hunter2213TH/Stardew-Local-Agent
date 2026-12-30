"""Bounded native furnace and artisan collection skills. Unknown machines
and recipes remain research/planning; never fabricate an output or edit saves."""
import life, resource_reservation
from farming import item_at

MACHINES={"(BC)12","(BC)13","(BC)15"}
ORE={"(O)378","(O)380","(O)384"}
COAL="(O)382"
def rows(s):
    if s.get("cognitiveV2Version")!=1 or s.get("location") not in ("Farm","FarmHouse"):return []
    return [r for r in life.rows(s.get("daily") or {},"machines") if r.get("id") in MACHINES and type(r.get("x")) is int and type(r.get("y")) is int]
def at(s,a):
    return next((r for r in rows(s) if (r["x"],r["y"])==a.tile and r["id"]==a.object_id),None)
def has_space(s):
    import cognitive
    return (cognitive.free_slots(s) or 0)>0
def loadable(s,p,item):
    if not item or item.get("id") not in ORE or item.get("count",0)<5 or life.count_item(s,COAL)<1:return False
    reserved=life.reserved_items(s)
    return None not in reserved and not ({item["id"],COAL}&reserved) and resource_reservation.may_remove(s,p,item,5) and resource_reservation.may_remove(s,p,{"id":COAL},1)
def input_count(s,p,item,row):
    if row["id"]=="(BC)13":return 5 if loadable(s,p,item) else 0
    if s.get("taskV21Version")!=1 or row["id"] not in ("(BC)12","(BC)15") or not item:return 0
    reserved=life.reserved_items(s)
    from homestead import inventory
    item={**item,**next((v for v in inventory(s) if v.get("slot")==item.get("slot") and v.get("id")==item.get("id")),{})}
    return int(item.get("category") in (-75,-79) and item.get("kind")!="seed" and item.get("count",0)>=1 and not item.get("questItem")
        and None not in reserved and item.get("id") not in reserved and resource_reservation.may_remove(s,p,item,1))
def matches(s,a):
    import knowledge
    r=at(s,a)
    i=item_at(s,a.slot)
    if not r or not i or i.get("id")!=a.item_id:return False
    if a.name=="machine_collect":
        return r.get("state")=="ready" and isinstance(r.get("outputId"),str) and (r.get("outputCount") or 0)>0 and i.get("tool") is True and has_space(s)
    if a.name=="machine_load":
        return r.get("state")=="empty" and input_count(s,knowledge.ACTIVE,i,r)>0
    return False
def actions(s,p,tool):
    for r in rows(s):
        xy=(r["x"],r["y"])
        key="machine:"+str(xy)
        if tool and r.get("state")=="ready":
            a=life.Action("machine_collect",xy,tool["slot"],tool["id"],object_id=r["id"])
            if matches(s,a):yield a,key+":collect","Collect verified finished product from owned machine",96
        elif r.get("state")=="empty":
            for i in s.get("toolbar",[]):
                if input_count(s,p,i,r):
                    a=life.Action("machine_load",xy,i["slot"],i["id"],object_id=r["id"])
                    if matches(s,a):yield a,key+":load","Load actual unreserved material into verified owned machine",83
                    break
def verified(before,after,a):
    if before.get("location")!=after.get("location"):return False
    r,n=at(before,a),at(after,a)
    if not r or not n:return False
    if a.name=="machine_collect":
        q=r.get("outputId")
        return r.get("state")=="ready" and n.get("state")=="empty" and isinstance(q,str) and life.count_item(after,q)-life.count_item(before,q)==r.get("outputCount")
    if a.name=="machine_load":
        if r["id"]=="(BC)13":
            return r.get("state")=="empty" and n.get("state") in ("running","ready") and life.count_item(before,
                a.item_id)-life.count_item(after,a.item_id)==5 and life.count_item(before,COAL)-life.count_item(after,COAL)==1
        return before.get("taskV21Version")==1 and r["id"] in ("(BC)12","(BC)15") and r.get("state")=="empty" and n.get("state") in ("running",
            "ready") and life.count_item(before,a.item_id)-life.count_item(after,a.item_id)==1
    return False
