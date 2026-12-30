"""Bounded reproducible observation fixtures, embedded in the daily TXT.
Never execute a recorded action, never feed historical state to the live bridge.
"""
from __future__ import annotations
import argparse
import json
import hashlib
from pathlib import Path

EVENTS={"phase_error","watchdog_issue","task_route_loop","task_stall_checkpoint","bed_recovery_hold","navigation_recovery","deadlock_recovery","progress_route_loop","night_transition_pending"}
LIMIT=24
MAX_BYTES=120_000
FIELDS=("year","season","day","time","location","tileX","tileY","feetX","feetY",
        "health","maxHealth","energy","maxEnergy","money","menu","ready","gameEvent",
        "bridgeVersion","observerVersion","transportVersion","menuVersion","journeyVersion",
        "estateVersion","dailyVersion","hotfixVersion","nativeTaskVersion","taskV21Version",
        "coordinationVersion","walkGate","nativeWalkAvailable","menuResume","publishedAt",
        "selectedSlot","inventory","toolbar","nav","atlas","journeyTargets","estate","daily",
        "world","autoMenu","nativeWalkStatus","fishing","lastSaved","plots","farm","farmVersion",
        "navigationVersion","reflexVersion","projectVersion","strategyVersion","realtimeVersion","decisionVersion","bundleReserve","combatLive","mineLive")

def relevant(event,outcome):
    return (event in EVENTS or event=="native_walk_result" and outcome in ("blocked","rejected","interrupted")
            or event=="menu_progress" and outcome in ("blocked_menu","unchanged")
            or event in ("phase_after","fishing_result","mine_native_after","transaction_result","dialogue_result") and outcome in ("blocked","unconfirmed","rejected"))

def scrub(value,depth=0):
    if depth>9:return None
    if isinstance(value,dict):
        hidden={"session","saveKey","run","autonomyRun","autonomyStoppedRun","playerName","farmName","text","question","dialogue","reasoning","path","token","menuToken"}
        return {k:scrub(v,depth+1) for k,v in value.items() if isinstance(k,str) and k not in hidden}
    if isinstance(value,(tuple,list)):
        return [scrub(v,depth+1) for v in value[:300]]
    if isinstance(value,str):
        return value[:320]
    if value is None or type(value) in (bool,int,float):return value
    return None

def make(event,outcome,action,s,detail,writer,seq):
    state={k:scrub(s[k]) for k in FIELDS if k in s}
    state.update(session="replay-session",saveKey="1")
    if "tileX" not in state and type(state.get("feetX")) in (int,float):
        state["tileX"]=int(state["feetX"])//64
    if "tileY" not in state and type(state.get("feetY")) in (int,float):
        state["tileY"]=int(state["feetY"])//64
    if isinstance(state.get("autoMenu"),dict) and isinstance((s.get("autoMenu") or {}).get("token"),int):
        state["autoMenu"]["token"]=1
    row={"schema":1,"writer":writer,"seq":seq,"event":event,"outcome":outcome,
         "action":action,"state":state,"detail":scrub(detail),"geometry":"nav" in state}
    # Large modded maps may exceed the bound. Preserve local collision first.
    for key in ("atlas","world","estate","daily"):
        if len(json.dumps(row,ensure_ascii=False).encode())<=MAX_BYTES:break
        state.pop(key,None)
    if len(json.dumps(row,ensure_ascii=False).encode())>MAX_BYTES:
        return None
    return row

def identity(row):
    s=row["state"]
    detail=row.get("detail") or {}
    signature=[row["event"],row["action"],s.get("location"),s.get("tileX"),s.get("tileY"),s.get("menu"),row["outcome"],
               detail.get("code") if isinstance(detail,dict) else None]
    return hashlib.sha256(json.dumps(signature,sort_keys=True).encode()).hexdigest()

def read(path):
    with Path(path).open(encoding="utf-8-sig",errors="replace") as f:
        for line in f:
            if not line.startswith("REPLAY ") or len(line)>MAX_BYTES*2:continue
            try:
                row=json.loads(line[7:])
                if row.get("schema")==1 and isinstance(row.get("state"),dict) and isinstance(row.get("event"),str):
                    yield row
            except (AttributeError,ValueError):continue

def export(log,destination):
    dest=Path(destination)
    rows=list(read(log))
    if not rows:return 0
    # Do not overwrite hand-written regression fixtures.
    dest.mkdir(parents=True,exist_ok=True)
    count=0
    for row in rows:
        p=dest/(identity(row)[:20]+".json")
        try:
            with p.open("x",encoding="utf-8") as f:
                json.dump(row,f,ensure_ascii=False,indent=2)
            count+=1
        except FileExistsError:pass
    return count

def inspect(row):
    """Pure/offline checks only. Explicitly not an end-to-end game simulation."""
    from navigation import Grid
    from coordination import walk_interruption
    s=row["state"]
    result={"event":row["event"],"geometry":row["geometry"]}
    if row["geometry"]:
        g=Grid.parse(s,now=s["nav"]["sampledAt"])
        result["player_cell"]=g.cell((s["tileX"],s["tileY"])) if "tileX" in s and "tileY" in s else "unknown"
    if row["event"]=="native_walk_result" and row["outcome"] in ("rejected","interrupted","cancelled"):
        result["interruption"]=walk_interruption(row["detail"])
    return result

if __name__=="__main__":
    parser=argparse.ArgumentParser()
    parser.add_argument("log",type=Path)
    parser.add_argument("--export",type=Path)
    args=parser.parse_args()
    if args.export:
        print("New fixtures:",export(args.log,args.export))
    else:
        for case in read(args.log):
            try:print(json.dumps(inspect(case),ensure_ascii=False))
            except (ValueError,KeyError,RuntimeError) as e:print("Replay needs review:",e)

def simulate_route(row,goal,obstruction=None,max_steps=441):
    """Replay a cardinal full path on one observed collision snapshot.
    Optional changed edge simulates an obstacle with replan from actual progress.
    No unknown tile traversal, teleport, or game invocation.
    """
    from navigation import Grid,astar,manhattan
    s=row["state"]
    g=Grid.parse(s,now=s["nav"]["sampledAt"])
    pos=(s["tileX"],s["tileY"])
    goal=tuple(goal)
    walked=[pos]
    blocked=set()
    replans=0
    while len(walked)<=max_steps:
        path=astar(g,pos,goal,blocked)
        if not path:return {"outcome":"blocked","steps":walked,"replans":replans}
        if pos==goal:return {"outcome":"arrived","steps":walked,"replans":replans}
        next_tile=path[1]
        if obstruction==(pos,next_tile) and obstruction not in blocked:
            blocked.add(obstruction)
            replans+=1
            continue
        if not g.free(next_tile) or manhattan(pos,next_tile)!=1:
            return {"outcome":"blocked","steps":walked,"replans":replans}
        pos=next_tile
        walked.append(pos)
    return {"outcome":"budget_exhausted","steps":walked,"replans":replans}
