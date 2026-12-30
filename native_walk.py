"""V2.2 protocol: Python admits a local goal; SMAPI chooses and walks the route.
No OS input from this client; fail closed on timeout or lease loss.
"""
from __future__ import annotations
import time,uuid
import agent,audit
import autonomy_context as ac

REQUEST=agent.DATA_DIR/"native_walk.json"
CANCEL=agent.DATA_DIR/"native_walk_cancel.json"
TERMINAL={"arrived","blocked","cancelled","interrupted","rejected"}

def enabled(s):
    return s.get("nativeTaskVersion")==1 and ac.ACTIVE is not None

def payload(s,goal,area,blocked=(),roads=(),*,ident=None):
    ident=ident or uuid.uuid4().hex
    return {"id":ident,"session":s["session"],"run":s["autonomyRun"],"date":f"{s['year']}:{s['season']}:{s['day']}",
            "source":s["location"],"start":[s["tileX"],s["tileY"]],"goal":list(goal),
            "area":[list(p) for p in sorted(set(area))],"roads":[list(p) for p in sorted(set(roads)&set(area))],
            "blocked":[[list(a),list(b)] for a,b in sorted(set(blocked)) if a in area and b in area],
            "expiresAt":agent.unix_ms()+1800}

def walk(ctl,s,goal,area,blocked=(),roads=()):
    from navigation import NavigationStop,ObservationInterrupted,tile_of
    if not s.get("nativeWalkAvailable"):
        raise NavigationStop("Native walker unavailable in current bridge; rebuild/check SMAPI")
    start=tile_of(s)
    area=set(area)|{start}
    if goal not in area or len(area)>441 or abs(goal[0]-start[0])+abs(goal[1]-start[1])>10:
        raise NavigationStop("Invalid native walk envelope")
    if s.get("coordinationVersion")==1:
        import coordination
        s=coordination.await_walk_ready(ctl,s)
        if tile_of(s)!=start:raise ObservationInterrupted("Live state stale: walk start changed during readiness wait")
        if start==goal and all(abs(s[k]-(goal[i]*64+32))<=9 for i,k in enumerate(("feetX","feetY"))):
            return True
    req=payload(s,goal,area,blocked,roads)
    key=req["id"]
    done=False
    latest=s
    audit.emit("native_walk_start",s,{"id":key,"start":start,"goal":goal,"area_cells":len(area)},action="walk")
    agent.write_request(REQUEST,req)
    try:
        until=time.monotonic()+20
        while time.monotonic()<until:
            latest=ctl.current()
            status=latest.get("nativeWalkStatus") or {}
            if status.get("id")==key and status.get("phase") in TERMINAL:
                done=True
                audit.emit("native_walk_result",latest,status,action="walk",outcome=status["phase"])
                if status["phase"]=="arrived":
                    if tile_of(latest)==goal and all(abs(latest[k]-(goal[i]*64+32))<=12 for i,k in enumerate(("feetX","feetY"))):return True
                    return False
                if latest.get("coordinationVersion")==1 and status["phase"] in ("rejected","interrupted","cancelled"):
                    import coordination
                    # No false collision, route blacklist, or mission failure
                    # when the Mod never admitted movement.
                    raise ObservationInterrupted(coordination.walk_interruption(status))
                if status["phase"]=="interrupted":raise ObservationInterrupted(str(status.get("reason","Native walk interrupted")))
                return False
            time.sleep(.04)
        raise ObservationInterrupted("Native walker timed out — cancel and reobserve")
    finally:
        try:REQUEST.unlink(missing_ok=True)
        except OSError:pass
        if not done:
            cancelled=False
            try:
                agent.write_request(CANCEL,{"id":key,"session":req["session"],"run":req["run"]})
                until=time.monotonic()+.65
                while time.monotonic()<until:
                    fresh=agent.read_state() or {}
                    status=fresh.get("nativeWalkStatus") or {}
                    if (fresh.get("session")==req["session"] and fresh.get("autonomyRun")!=req["run"]) or (fresh.get("session")==req["session"] and status.get("id")==key and status.get("phase") in TERMINAL):
                        cancelled=True
                        break
                    time.sleep(.04)
            except OSError:pass
            if not cancelled and ac.ACTIVE is not None and getattr(ac.ACTIVE,"run",None)==req["run"]:
                # No subsequent Python input until the owner has torn down this lease.
                ac.ACTIVE.end("Native walk cancellation not verified","native_walk_cancel")
