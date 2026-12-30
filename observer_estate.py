"""Observer subsystem: estate. """
from __future__ import annotations
import time
import uuid
import homestead
import knowledge
import daily
import mission_runtime as mr
import crafting_policy
import agent
import audit
import autonomy_context as ac
import life
import journey
import agency
from navigation import Grid
from navigation import NavigationStop
from navigation import tile_of
from navigation import manhattan
from navigation import wait_for_arm
from farming import adjacent_path

import inventory_brain
import projects
import resource_reservation

ESTATE_REQUEST=agent.DATA_DIR/"estate_action.json"

def estate_execute(lease,s,d):
    action=d["action"]
    if action in ("deposit","withdraw","project_withdraw","relocate"):
        target=(d["x"],d["y"])
        route=homestead.relocation_stand(Grid.parse(s),tile_of(s),target,(d["toX"],d["toY"])) if action=="relocate" else adjacent_path(Grid.parse(s),tile_of(s),target)
        if not route:raise NavigationStop("No adjacent chest route")
        if len(route)>1:
            ctl=journey.TravelController(lease.driver,wait_for_arm(s,lease.driver))
            if not ctl.go(route[-1],agency.route_edges(s)).startswith("arrived"):raise NavigationStop("Chest approach blocked")
    before=lease.state(require_ready=True)
    if before["location"]!=s["location"] or life.date_key(before)!=life.date_key(s) or not knowledge.ACTIVE or not knowledge.ACTIVE.check(before):
        raise NavigationStop("Estate action context changed")
    if action in ("bag_move","merge","trash"):
        expected=next((v for a,v,_,_ in inventory_brain.choices(before) if a==action and v=={k:v for k,v in d.items() if k!="action"}),None)
    elif action=="project_withdraw":
        row=projects.root(knowledge.ACTIVE)["goals"].get(d["project"],{})
        rec=projects.recipes(before).get(row.get("name"),{})
        c=next((c for c in homestead.estate(before).get("chests",[]) if c.get("regular") and (c["x"],c["y"])==(d["x"],d["y"])),None)
        expected=projects.enabled(before) and c and any(i["slot"]==d["slot"] and i["id"]==d["id"] and i["count"]==d["count"] for i in c["items"]) and (any(i["id"]==d["id"] and life.count_item(before,
            i["id"])<i["count"] for i in rec.get("ingredients",[])) or mr.enabled(before) and rec.get("output")==d["id"] and not life.count_item(before,
            d["id"]) and not row.get("done")) and d["id"] not in life.reserved_items(before) and None not in life.reserved_items(before)
    elif action=="craft_useful":
        rec=projects.recipes(before).get(d["recipe"])
        expected=rec and crafting_policy.eligible(before,knowledge.ACTIVE,rec) and rec["output"]==d["output"] and rec["quantity"]==d["quantity"] and rec["ingredients"]==d["cost"]
    elif action=="craft_path":
        rec=projects.recipes(before).get(d["recipe"])
        expected=projects.enabled(before) and rec and rec["name"] in projects.PATH_RECIPES and rec.get("craftable") and rec["output"]==d["output"] and rec["quantity"]==d["quantity"] and rec["ingredients"]==d["cost"] and not any(i["id"] in life.reserved_items(before) for i in d["cost"]) and None not in life.reserved_items(before)
    elif action=="relocate":
        expected=d and {k:v for k,v in d.items() if k!="action"} in homestead.relocation_choices(before,Grid.parse(before),knowledge.ACTIVE)
    elif action=="toolbar" and daily.active(before):
        item=next((i for i in homestead.inventory(before) if i["slot"]==d["slot"] and i["id"]==d["id"] and i["count"]==d["count"] and not i.get("tool")),None)
        expected=item and d["to"] in homestead.estate(before).get("emptySlots",[]) and d["to"]<12
    else:expected=next((v for a,v,_,_ in homestead.storage_choices(before,knowledge.ACTIVE) if a==action and v=={k:v for k,v in d.items() if k!="action"}),None)
    if expected and mr.enabled(before) and action in ("deposit","trash"):
        expected=resource_reservation.may_remove(before,knowledge.ACTIVE,{"id":d["id"],"count":d["count"]})
    if not expected:raise NavigationStop("Estate selection changed")
    if action in ("deposit","withdraw","project_withdraw","relocate") and manhattan(tile_of(before),(d["x"],d["y"]))!=1:raise NavigationStop("Chest no longer adjacent")
    ident=uuid.uuid4().hex
    payload={"id":ident,"run":lease.run,"session":lease.session,"source":before["location"],"date":life.date_key(before),"expiresAt":agent.unix_ms()+2500,
             "action":"withdraw" if action=="project_withdraw" else action}
    if action in ("craft","craft_path","craft_useful"):
        payload["recipe"]=d["recipe"]
        if action=="craft_useful":payload.update(output=d["output"],quantity=d["quantity"],cost=d["cost"])
    elif action=="relocate":payload.update({k:d[k] for k in ("x","y","toX","toY")})
    else:
        payload.update(slot=d["slot"],itemId=d["id"],count=d["count"])
        payload.update({k:d[k] for k in ("x","y","to","destCount") if k in d})
    audit.emit("native_input_before",before,payload,full=True,action=action)
    try:
        ac.atomic(ESTATE_REQUEST,payload)
        end=time.monotonic()+5
        while time.monotonic()<end:
            after=lease.state()
            ack=after.get("estateStatus") or {}
            if ack.get("id")==ident:
                if ack.get("phase")=="rejected":raise NavigationStop(str(ack.get("reason")))
                if ack.get("phase")=="authorized" and (inventory_brain.verified(before,after,d) if action in ("bag_move","merge","trash") else homestead.verified_transfer(before,after,d)):
                    if action=="relocate":
                        key=f"{before['location']}:{d['x']},{d['y']}"
                        new=f"{before['location']}:{d['toX']},{d['toY']}"
                        labels=knowledge.ACTIVE.data["chests"]
                        if key in labels:
                            labels[new]=labels.pop(key)
                            knowledge.ACTIVE.dirty=True
                    if action=="trash":
                        print("TRASH CONFIRMED: low-value junk discarded after full-bag check",d["id"],d["count"],flush=True)
                    if action=="deposit":
                        knowledge.ACTIVE.data["chests"].setdefault(d["chestKey"],d["category"])
                        knowledge.ACTIVE.dirty=True
                    audit.emit("estate_result",after,{"action":d,"request_id":ident},full=True,action=action,outcome="confirmed")
                    print("ESTATE CONFIRMED:",action,d,flush=True)
                    return "confirmed"
            time.sleep(.1)
        audit.emit("estate_result",lease.last,{"action":d,"request_id":ident},full=True,action=action,outcome="unconfirmed")
        return "unconfirmed"
    finally:
        try:ESTATE_REQUEST.unlink(missing_ok=True)
        except OSError:pass

