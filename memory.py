"""Local per-save memory. Past observations are hints, not permissions."""
from __future__ import annotations
import sqlite3
import time
import json
import uuid
from pathlib import Path
import agent

DB_PATH = agent.DATA_DIR / "memory.sqlite3"

SCHEMA = """
CREATE TABLE IF NOT EXISTS farm_tiles_v5 (
 save_key TEXT NOT NULL, location TEXT NOT NULL, x INTEGER NOT NULL, y INTEGER NOT NULL,
 year INTEGER, season TEXT, day INTEGER, game_time INTEGER, sampled_at INTEGER,
 kind TEXT, crop TEXT, watered INTEGER, ready INTEGER, dead INTEGER,
 PRIMARY KEY(save_key,location,x,y)
);
CREATE TABLE IF NOT EXISTS farm_runs_v5 (
 run_id TEXT PRIMARY KEY, save_key TEXT NOT NULL, year INTEGER, season TEXT, day INTEGER,
 started INTEGER, ended INTEGER, mode TEXT, anchor_x INTEGER, anchor_y INTEGER,
 status TEXT, counts TEXT, reason TEXT, return_status TEXT
);
CREATE TABLE IF NOT EXISTS farm_actions_v5 (
 id INTEGER PRIMARY KEY, run_id TEXT, save_key TEXT NOT NULL,
 year INTEGER, season TEXT, day INTEGER, game_time INTEGER, recorded INTEGER,
 action TEXT, x INTEGER, y INTEGER, outcome TEXT, detail TEXT
);
CREATE INDEX IF NOT EXISTS farm_actions_v5_day ON farm_actions_v5(save_key,year,season,day);
CREATE INDEX IF NOT EXISTS farm_runs_v5_save ON farm_runs_v5(save_key,started);
"""

def save_key(state):
    value=state.get("saveKey")
    if not isinstance(value,str) or not value.isdecimal() or not 1 <= len(value) <= 24 or int(value)==0:
        raise ValueError("Bridge v0.5 stable save identity unavailable; memory not opened.")
    return value

def date(state):
    return state["year"],state["season"],state["day"]

class Memory:
    def __init__(self,state,path=DB_PATH):
        self.key=save_key(state)
        self.path=Path(path)
        self.path.parent.mkdir(parents=True,exist_ok=True)
        self.db=sqlite3.connect(self.path,timeout=2)
        try:
            self.db.executescript(SCHEMA)
            self.db.commit()
        except BaseException:
            self.db.close()
            raise
    def __enter__(self):
        return self
    def __exit__(self,*args):
        self.db.close()
    def check(self,state):
        if save_key(state)!=self.key:
            raise ValueError("Save identity changed; memory stopped.")
    def observe(self,state,plots):
        self.check(state)
        if state.get("location")!="Farm": return
        f=state["farm"]
        cx,cy,r=f["centerX"],f["centerY"],f["radius"]
        sampled=f["sampledAt"]
        if type(r) is not int or not 0<=r<=10:
            raise ValueError("Invalid farm observation radius.")
        # Replace only fully observed rectangle; keep older out-of-view facts.
        # Bare diggable ground is not useful long-term. Removing vanished facts
        # inside the scan means harvested or removed crops are not remembered forever.
        rows=[(self.key,"Farm",x,y,*date(state),state["time"],sampled,
                p["kind"],str(p.get("crop",""))[:100],int(bool(p.get("watered"))),
                int(bool(p.get("ready"))),int(bool(p.get("dead"))))
              for (x,y),p in plots.items()
              if p["kind"] in ("crop","tilled","water_source")
              and abs(x-cx)<=r and abs(y-cy)<=r]
        with self.db:
            self.db.execute("""DELETE FROM farm_tiles_v5 WHERE save_key=? AND location='Farm'
                AND x BETWEEN ? AND ? AND y BETWEEN ? AND ? AND sampled_at<=?""",
                (self.key,cx-r,cx+r,cy-r,cy+r,sampled))
            self.db.executemany("""INSERT INTO farm_tiles_v5 VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?)
                ON CONFLICT(save_key,location,x,y) DO UPDATE SET
                year=excluded.year,season=excluded.season,day=excluded.day,game_time=excluded.game_time,
                sampled_at=excluded.sampled_at,kind=excluded.kind,crop=excluded.crop,
                watered=excluded.watered,ready=excluded.ready,dead=excluded.dead
                WHERE excluded.sampled_at>=farm_tiles_v5.sampled_at""",rows)
    def summary(self,state):
        self.check(state)
        today=(self.key,*date(state))
        counts=dict(self.db.execute("""SELECT action,COUNT(*) FROM farm_actions_v5
            WHERE save_key=? AND year=? AND season=? AND day=? AND outcome='confirmed'
            GROUP BY action""",today))
        failures=self.db.execute("""SELECT COUNT(*) FROM farm_actions_v5 WHERE save_key=?
            AND year=? AND season=? AND day=? AND outcome='unconfirmed'""",today).fetchone()[0]
        observed=dict(self.db.execute("""SELECT kind,COUNT(*) FROM farm_tiles_v5
            WHERE save_key=? GROUP BY kind""",(self.key,)))
        last=self.db.execute("""SELECT mode,status,return_status FROM farm_runs_v5
            WHERE save_key=? ORDER BY started DESC LIMIT 1""",(self.key,)).fetchone()
        return {"confirmed_today":counts,"unconfirmed_today":failures,
                "last_seen_tiles":observed,"last_session":list(last) if last else None}
    def start(self,state,mode,anchor):
        self.check(state)
        run=uuid.uuid4().hex
        with self.db:
            self.db.execute("""INSERT INTO farm_runs_v5
                (run_id,save_key,year,season,day,started,mode,anchor_x,anchor_y,status,counts,reason,return_status)
                VALUES (?,?,?,?,?,?,?,?,?,'running','{}','','pending')""",
                (run,self.key,*date(state),agent.unix_ms(),mode,*anchor))
        return run
    def action(self,run,state,task,outcome,detail=""):
        self.check(state)
        with self.db:
            self.db.execute("""INSERT INTO farm_actions_v5
                (run_id,save_key,year,season,day,game_time,recorded,action,x,y,outcome,detail)
                VALUES (?,?,?,?,?,?,?,?,?,?,?,?)""",
                (run,self.key,*date(state),state["time"],agent.unix_ms(),task.action,*task.target,outcome,str(detail)[:300]))
    def finish(self,run,status,counts,reason,return_status):
        with self.db:
            self.db.execute("""UPDATE farm_runs_v5 SET ended=?,status=?,counts=?,reason=?,return_status=?
                WHERE run_id=? AND save_key=?""",
                (agent.unix_ms(),status,json.dumps(counts),str(reason)[:300],return_status,run,self.key))
    def report(self,state):
        print("LOCAL MEMORY (this save only; prior observations can be stale)")
        print(json.dumps(self.summary(state),ensure_ascii=False,indent=2))
        print("\nRecent sessions:")
        for year,season,day,mode,status,counts,ret in self.db.execute("""SELECT year,season,day,mode,status,counts,return_status
          FROM farm_runs_v5 WHERE save_key=? ORDER BY started DESC LIMIT 8""",(self.key,)):
            print(f"Y{year} {season} {day} | {mode} | {status} | {counts} | return: {ret}")
        print("\nLast observed crops (up to 20; recheck in game before any task):")
        for x,y,crop,year,season,day,watered,ready in self.db.execute("""SELECT x,y,crop,year,season,day,watered,ready
          FROM farm_tiles_v5 WHERE save_key=? AND kind='crop' ORDER BY sampled_at DESC,x,y LIMIT 20""",(self.key,)):
            print(f"({x},{y}) {crop} | last seen Y{year} {season} {day} | watered={bool(watered)} ready={bool(ready)}")
        print("Database:",self.path)
