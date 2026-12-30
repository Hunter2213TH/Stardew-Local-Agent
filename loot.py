"""Collect native loose drops through normal movement, never inject inventory."""
import time
import audit,life,reflex
from navigation import Grid,tile_of,manhattan,NavigationStop,wait_for_arm
from collections import Counter
def rows(s):
    w=life.world(s,fresh=False)
    return [r for r in w.get("drops") or [] if isinstance(r,dict) and isinstance(r.get("token"),str) and type(r.get("x")) is int and type(r.get("y")) is int]
def count(s):
    c=Counter()
    for i in s.get("inventory",[]):
        if i.get("id"):c[i["id"]]+=int(i.get("count",0))
    return c
def options(s,g,p,add):
    import cognitive,agency,atlas
    if not s.get("missionVersion") or s["location"]!="Farm" or s["time"]>=2100 or not (cognitive.free_slots(s) or 0)>0:return
    pos=tile_of(s)
    reached,_=atlas.reachable(g,pos,agency.route_edges(s)|atlas.failure_edges(s,p),limit=len(g.rows)*len(g.rows[0]))
    for r in sorted(rows(s),key=lambda d:manhattan(pos,(d["x"],d["y"])))[:10]:
        q=(r["x"],r["y"])
        near=[t for t,steps in reached.items() if steps<=12 and manhattan(t,q)<=1]
        if not near:continue
        stand=min(near,key=lambda t:(manhattan(t,q),reached[t]))
        add("loot:"+r["token"],"loot","Walk to a live resource drop and verify actual collection",{"token":r["token"],"tile":stand,"drop":q,"id":r.get("id")},116,"income","loot:"+r["token"])
        break
def collect(lease,s,d):
    import journey,agency,cognitive
    if s["location"]!="Farm" or not (cognitive.free_slots(s) or 0)>0:return "blocked"
    current=next((r for r in rows(s) if r["token"]==d["token"] and (r["x"],r["y"])==tuple(d["drop"])),None)
    if not current:return "target_changed"
    start=count(s)
    q=tuple(d["tile"])
    if q!=tile_of(s):
        ctl=journey.TravelController(lease.driver,wait_for_arm(s,lease.driver))
        ctl.home_only=True
        if not ctl.go(q,agency.route_edges(s)).startswith("arrived"):return "blocked"
    until=time.monotonic()+2.5
    while time.monotonic()<until:
        a=lease.state(passive=True)
        if a.get("location")!=s["location"] or life.date_key(a)!=life.date_key(s):return "unconfirmed"
        reflex.checkpoint(a)
        diff=count(a)-start
        if diff and (not d.get("id") or diff.get(d["id"],0)>0) and not any(r["token"]==d["token"] for r in rows(a)):
            audit.emit("loot_collected",a,{"target":d["token"],"gained":dict(diff)},action="loot",outcome="verified")
            return "confirmed"
        time.sleep(.15)
    return "unconfirmed"
