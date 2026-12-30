"""Rank real perimeter pairs for the live player bed. Remember proven entry pairs,
not an arbitrary map coordinate or a successful walk to its edge.
"""
from __future__ import annotations
import sqlite3
from contextlib import closing
import audit,agent
from navigation import Grid,astar,tile_of,manhattan,DIRECTIONS
from memory import save_key,DB_PATH

def geometry(targets):
    return sorted(set(t.tile for t in targets if t.kind=="bed"))

def key(s,tiles):
    return save_key(s),s["location"],";".join(f"{x},{y}" for x,y in tiles)

def prior(s,tiles,path=DB_PATH):
    path=audit.memory_db(path)
    if not path.exists():return set()
    try:
        with closing(sqlite3.connect(path,timeout=.25)) as db:
            return {( (x,y),(sx,sy) ) for x,y,sx,sy in db.execute(
                "SELECT x,y,sx,sy FROM bed_entries_v22 WHERE save=? AND location=? AND geometry=? ORDER BY at DESC LIMIT 12",key(s,tiles))}
    except sqlite3.Error:return set()

def remember(s,tiles,target,stand,path=DB_PATH):
    path=audit.memory_db(path)
    path.parent.mkdir(parents=True,exist_ok=True)
    try:
        with closing(sqlite3.connect(path,timeout=.5)) as db,db:
            db.execute("CREATE TABLE IF NOT EXISTS bed_entries_v22(save TEXT,location TEXT,geometry TEXT,x INT,y INT,sx INT,sy INT,at INT, PRIMARY KEY(save,location,geometry,x,y,sx,sy))")
            db.execute("INSERT OR REPLACE INTO bed_entries_v22 VALUES(?,?,?,?,?,?,?,?)",(*key(s,tiles),*target,*stand,agent.unix_ms()))
    except sqlite3.Error:pass

def pairs(s,targets,failures,date):
    tiles=geometry(targets)
    if not tiles:return []
    g=Grid.parse(s)
    start=tile_of(s)
    shape=set(tiles)
    learned=prior(s,tiles)
    # Don't use another bed tile as a "stand" or traverse a furniture footprint.
    blocked={((x+dx,y+dy),(x,y)) for x,y in shape for dx,dy in DIRECTIONS}
    mid=(min(y for x,y in shape)+max(y for x,y in shape))/2
    ranked=[]
    for t in targets:
        if t.kind!="bed":continue
        x,y=t.tile
        failed=failures.get((save_key(s),date,t.tile),set())
        for dx,dy in DIRECTIONS:
            stand=(x+dx,y+dy)
            if stand in shape or stand in failed or stand!=start and not g.free(stand):continue
            route=astar(g,start,stand,blocked)
            if not route:continue
            learned_pair=(t.tile,stand) in learned
            # A side approach to middle mattress is preferred to pillow or foot,
            # regardless of which one is currently closest.
            rank=(not learned_pair,0 if dx else 1,abs(y-mid),len(route),t.tile,stand)
            ranked.append((rank,t,stand))
    return [(t,stand) for _,t,stand in sorted(ranked,key=lambda a:a[0])]

# Per-night bounded recovery supervisor. Different live pairs first, then one
# refreshed window; no frame-by-frame dispatch of exhausted candidates.
_RECOVERY={}
MAX_PER_WINDOW=3
MAX_WINDOWS=3

def _rec(s):
    from journey import date_key
    k=(save_key(s),s.get("session"),date_key(s))
    if k not in _RECOVERY:
        _RECOVERY[k]={"attempts":0,"windows":1,"retry_at":0,"retry_min":0,"reset":False,"final":False}
        while len(_RECOVERY)>16:_RECOVERY.pop(next(iter(_RECOVERY)))
    return _RECOVERY[k]

def _minutes(s):return s["time"]//100*60+s["time"]%100

def hold(s,now=None):
    import time
    if s.get("coordinationVersion")!=1 or s.get("location")!="FarmHouse" or s.get("time",0)<2200:return False
    r=_rec(s)
    now=time.monotonic() if now is None else now
    if r["retry_at"]==0:return False
    if r["windows"]>=MAX_WINDOWS and not r["final"]:
        if s["time"]<2400:return True
        r["final"]=True
        r["attempts"]=0
        r["retry_at"]=0
        r["reset"]=True
        audit.emit("bed_recovery_window",s,{"window":"late_final"})
        return False
    if r["final"]:return True
    if now<r["retry_at"] or _minutes(s)<r["retry_min"]:return True
    r["windows"]+=1
    r["attempts"]=0
    r["retry_at"]=0
    r["reset"]=True
    audit.emit("bed_recovery_window",s,{"window":r["windows"]})
    return False

def failed(s,error,now=None):
    import time
    if s.get("coordinationVersion")!=1:return
    r=_rec(s)
    r["attempts"]+=1
    exhausted="no untried live bed entry pair" in str(error).lower() or "no live verified bed" in str(error).lower()
    if exhausted or r["attempts"]>=MAX_PER_WINDOW:
        r["retry_at"]=(time.monotonic() if now is None else now)+3
        r["retry_min"]=_minutes(s)+10
        audit.emit("bed_recovery_hold",s,{"attempts":r["attempts"],"window":r["windows"],"reason":str(error)[:200],"retry_min":r["retry_min"]},action="sleep",outcome="cooldown")

def prepare(s,targets,failures,date):
    if s.get("coordinationVersion")!=1:return
    r=_rec(s)
    if not r["reset"]:return
    r["reset"]=False
    tiles=geometry(targets)
    # Re-admit just proven geometry pairs for a bounded fresh attempt; if no
    # learned pair, permit a new geometry scan, still within window budget.
    learned=prior(s,tiles)
    if learned:
        for target,stand in learned:
            failures.get((save_key(s),date,target),set()).discard(stand)
    else:
        for tile in tiles:failures.pop((save_key(s),date,tile),None)
