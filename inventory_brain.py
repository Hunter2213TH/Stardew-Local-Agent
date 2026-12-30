"""CPU inventory decisions. Exact live capacity, no overwrite or speculative disposal."""
import gameplay_routines
import life,homestead

def full(s):
    e=homestead.estate(s)
    return bool(e.get("available") and type(e.get("capacity")) is int and e["capacity"]>0 and e.get("emptySlots")==[])

def pressure(s):
    e=homestead.estate(s)
    cap=e.get("capacity")
    return max(0,min(1,1-len(e.get("emptySlots",[]))/cap)) if e.get("available") and type(cap) is int and cap>0 and isinstance(e.get("emptySlots"),list) else 0

def choices(s):
    if not s.get("modularVersion") or s["time"]>=(2140 if s.get("goalVersion") else 1730):return []
    e=homestead.estate(s)
    items=homestead.inventory(s)
    empty=e.get("emptySlots",[])
    if not e.get("available"):return []
    reserve=life.reserved_items(s)
    if None in reserve:return []
    def unlocked(i):
        import knowledge,resource_reservation
        return resource_reservation.may_remove(s,knowledge.ACTIVE,
            i) and not i.get("tool") and not i.get("questItem") and i.get("id") not in reserve and i.get("kind")!="seed" and i.get("id")!=homestead.CHEST
    # Consolidate matching stacks only with known equal quality; native CanStack
    # additionally validates the exact instances and metadata.
    for a in items:
        if a.get("tool") or a.get("questItem") or a.get("id") in reserve or type(a.get("quality")) is not int:continue
        for b in items:
            if b["slot"]>=a["slot"] or b.get("id")!=a.get("id") or b.get("quality")!=a.get("quality") or b.get("tool") or b.get("questItem") or b.get("id") in reserve:continue
            if a["count"]+b["count"]<=b.get("maxStack",0):
                return [("merge",{"slot":a["slot"],"to":b["slot"],"id":a["id"],"count":a["count"],"destCount":b["count"]},112,"Consolidate matching stacks to free an actual slot")]
    needed=[i for i in items if i["slot"]>=12 and (i.get("kind")=="seed" or i.get("id") in reserve or i.get("id")==homestead.CHEST or s["energy"]<=35 and i.get("energyGain",
        0)>0 or s.get("reflexVersion") and s["location"]=="Farm" and gameplay_routines.sale_stock(s,i))]
    if needed and not any(n<12 for n in empty):
        later=[n for n in empty if n>=12]
        candidates=[i for i in items if i["slot"]<12 and unlocked(i)]
        if later and candidates:
            a=min(candidates,key=lambda i:(i.get("energyGain",0)>0,i["slot"]))
            return [("bag_move",{"slot":a["slot"],"to":min(later),"id":a["id"],"count":a["count"]},111,"Move nonessential toolbar item into an actually unlocked empty backpack slot")]
    # Decide autonomously under genuine inventory pressure. Recyclable junk
    # is not worthless: preserve it when a visible chest can take the stack.
    # Never infer zero value from a missing price, never trash a crop/tool/seed.
    if s.get("reflexVersion") and full(s):
        import gameplay_routines
        chests=[c for c in e.get("chests",[]) if c.get("regular") and (c.get("x"),c.get("y")) not in homestead.exit_reserved(s)]
        if s["location"] in ("Farm","FarmHouse") and any(c.get("freeSlots",0)>0 for c in chests):return []
        if s["location"]=="Farm" and any(gameplay_routines.sale_stock(s,i) and i["slot"]<12 for i in items) and life.rows(life.world(s),"shippingTargets"):return []
        recycling={"(O)168":1,"(O)169":2,"(O)172":3,"(O)170":4,"(O)171":4}
        candidates=[i for i in items if unlocked(i) and i.get("id") in recycling and i.get("trashable") is True and type(i.get("sellPrice")) is int and i["sellPrice"]==0 and i.get("energyGain",
            0)<=0 and i.get("count",0)>0]
        if candidates:
            a=min(candidates,key=lambda i:(recycling[i["id"]]*i["count"],i["slot"]))
            return [("trash",{"slot":a["slot"],"id":a["id"],"count":a["count"]},94,
                     "Free a full bag using the least useful verified zero-price junk; preserve crops and supplies")]
    elif not s.get("repairVersion") and full(s) and s["location"] in ("Farm","FarmHouse") and not e.get("chests"):
        for a in items:
            if unlocked(a) and a.get("id")=="(O)168" and a.get("trashable") is True and a.get("sellPrice")==0:
                return [("trash",{"slot":a["slot"],"id":a["id"],"count":a["count"]},89,"Discard verified ordinary trash only when no container is visible")]

    return []

def verified(before,after,d):
    if not homestead.estate(after).get("available"):return False
    a=d["action"]
    old=homestead.estate_count(before,d["id"])
    new=homestead.estate_count(after,d["id"])
    slots={i["slot"]:i for i in homestead.inventory(after)}
    if a=="trash":return old-new==d["count"] and d["slot"] not in slots
    item=slots.get(d["to"],{})
    expected=d["count"]+d.get("destCount",0)
    return old==new and d["slot"] not in slots and item.get("id")==d["id"] and item.get("count")==expected
