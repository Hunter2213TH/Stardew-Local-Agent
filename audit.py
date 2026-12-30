"""Research logs: daily TXT by default, optional structured JSONL/CSV, separate experiment database."""
from __future__ import annotations
import csv, json, os, threading, uuid, time
from collections import Counter
from datetime import datetime, timezone
from pathlib import Path
import agent,brain,logpaths,release,replay_cases,copy
import daily_tables

ACTIVE = None

def stamp(s):
    return f"Y{int(s['year']):03d}_{str(s['season']).lower()}_{int(s['day']):02d}"

def game_clock(s):
    v=int(s.get("time",0))
    return f"{v//100:02d}:{v%100:02d}"

def compact(s):
    if not s:return None
    return {k:s.get(k) for k in ("year","season","day","time","location","tileX","tileY","energy","health","money",
        "menu","ready","selectedSlot","inventory","lastAction","lifeStatus","journeyStatus","lastSaved")}

def _snapshot(s):
    # Geometry is remembered in the separate AI atlas, not duplicated on every event.
    d=dict(s)
    if isinstance(d.get("atlas"),dict):
        d["atlas"]={k:v for k,v in d["atlas"].items() if k not in ("rows","roads")}
    if isinstance(d.get("locationCatalog"),list):
        d["locationCatalog"]={"count":len(d["locationCatalog"])}
    if isinstance(d.get("daily"),dict) and isinstance(d["daily"].get("questCatalog"),list):
        d["daily"]={**d["daily"],"questCatalog":{"count":len(d["daily"]["questCatalog"])}}
    return d

def daily_snapshot(s, full=False):
    """Compact, readable evidence. Atlas geometry remains in AI memory."""
    d=compact(s)
    for key in ("health","maxHealth","energy","maxEnergy","autoMenu","gameEvent","lastSaved","fishing","snapshotRevision",
        "dailyVersion","bridgeVersion","taskV21Version","nativeTaskVersion","nativeWalkStatus","nativeWalkAvailable","coordinationVersion",
        "walkGate","ready","publishedAt","decisionVersion","realtimeVersion"):
        if key in s:d[key]=s[key]
    e=s.get("estate") or {}
    d["estate"]={k:e[k] for k in ("capacity","emptySlots") if k in e}
    day=s.get("daily") or {}
    d["daily"]={k:day[k] for k in ("weather","festival","animals","machines") if k in day}
    if full:
        w=s.get("world") or {}
        d["world"]={k:w[k] for k in ("quests","repairs","houseUpgradeDays") if k in w}
        for key,fields in (("npcs",("id","x","y","datable")),("relationships",("id","points","talked","status","giftsToday","giftsWeek"))):
            if isinstance(w.get(key),list):d["world"][key]=[{k:v[k] for k in fields if k in v} for v in w[key] if isinstance(v,dict)]
    return d

def log_files(root):
    return set(Path(root).rglob("*_events*.txt")) | set(Path(root).rglob("*_daily*.txt"))

class Audit:
    def __init__(self,s,root=None,memory_root=None,structured=None):
        self.run=uuid.uuid4().hex
        self.session=s["session"]
        self.save_key=s["saveKey"]
        self.connection=1
        # Strict filename sanitization and a separate run folder on each restart.
        key="".join(c for c in str(s["saveKey"]) if c.isalnum())[:80] or "unknown"
        folder=datetime.now().strftime("%Y%m%d_%H%M%S")+"_"+self.run[:8]
        self.daily_single=release.enabled(s)
        self.root=Path(root or logpaths.research_root())/key/("Daily" if self.daily_single else folder)
        self.memory_path=Path(memory_root or agent.DATA_DIR/"ExperimentMemory")/key/folder/"memory.sqlite3"
        self.memory_path.parent.mkdir(parents=True,exist_ok=True)
        self.structured=False if self.daily_single else (brain.settings()["structured_logs"] if structured is None else structured)
        self.root.mkdir(parents=True,exist_ok=self.daily_single)
        self.lock=threading.RLock()
        self.seq=0
        self.choice=None
        self.last=s
        self.days={}
        self.failed=None
        self.last_summary={}
        self.replay_seen={}
        self.index=self.root/"events.csv"
        if self.structured:
            with self.index.open("w",newline="",encoding="utf-8-sig") as f:
                csv.writer(f).writerow(["seq","run","decision","game_day","game_time","wall_time","event","action","outcome","location","energy","gold","detail"])
        self.emit("run_start",s,{"mode":"observer","human_goal_instructions":False,"ai_version":release.WRITER if self.daily_single else "legacy",
            "behavior_policy":"v2.6_progress_decision" if self.daily_single else "v1.9.0_mission_runtime" if s.get("missionVersion") else "v1.8.0_project_intelligence" if s.get("projectVersion") else "v1.7.0_cognitive_executive" if s.get("cognitiveVersion") else "v1.6.0_strategic_director" if s.get("strategyVersion") else "v1.5.1_farm_first" if s.get("farmFirstVersion") else "v1.5_goal_driven" if s.get("goalVersion") else "v1.4.1_navigation_recovery" if s.get("navigationVersion",
            0)>=2 else "v1.4_navigation" if s.get("navigationVersion") else "v1.2_beta_hotfix","brains":brain.describe(),"transport_version":3,
            "menu_version":2,"estate_version":1,"daily_version":1,"model":agent.MODEL},full=True)
    def rebind(self,s):
        """Resume the same research run on a freshly observed bridge session."""
        with self.lock:
            if s.get("saveKey")!=self.save_key:raise ValueError("Cannot reconnect research log to another save")
            previous=self.session
            old_stamp=stamp(self.last)
            new_stamp=stamp(s)
            self.connection+=1
            self.session=s["session"]
            self.last=s
            self.choice=None
            self.emit("connection_recovered",s,{"previous_session":previous,"new_session":self.session,
                      "last_observed_game_day":old_stamp,"current_game_day":new_stamp,
                      "observation_gap":True},full=True)
    def emit(self,event,s=None,detail=None,*,full=False,action="",outcome="",decision=None):
        with self.lock:
            if self.failed:raise OSError(self.failed)
            s=s or self.last
            if s.get("session")!=self.session:raise ValueError("Audit session mismatch")
            if s.get("publishedAt",0)>=self.last.get("publishedAt",0):self.last=s
            day=stamp(s)
            self.seq+=1
            wall=datetime.now(timezone.utc).astimezone().isoformat(timespec="milliseconds")
            data={"schema":1,"seq":self.seq,"run":self.run,"decision":decision if decision is not None else self.choice,
                  "connection":self.connection,"bridge_session":self.session,"game_day":day,"game_time":game_clock(s),"game_clock":s.get("time"),"wall_time":wall,
                  "event":event,"action":action,"outcome":outcome,"detail":detail if detail is not None else {},
                  "state":daily_snapshot(s,full) if self.daily_single else (_snapshot(s) if full else compact(s))}
            d=self.days.setdefault(day,{"first":compact(s),"last":compact(s),"last_at":s.get("publishedAt",0),"counts":Counter(),"actions":Counter(),"outcomes":Counter(),"timeline":[],"table_pending":[]})
            if s.get("publishedAt",0)>=d["last_at"]:
                d["last"]=compact(s)
                d["last_at"]=s.get("publishedAt",0)
            d["counts"][event]+=1
            if action:d["actions"][action]+=1
            if outcome:d["outcomes"][outcome]+=1
            if not self.daily_single and (event.startswith(("navigation_","project_","plan_","menu_progress","night_")) or event in ("routine_block_start",
                "routine_block_end","focus_paused","focus_resumed","bridge_ack","decision","phase_after","design_plan","transaction_result",
                "purchase_observed","inventory_store","letter_attachment","letter_quest_result","menu_after","dialogue_result",
                "action_after","run_end","day_start","day_end","connection_lost","connection_recovered","goal_selected","goal_progress",
                "goal_abandoned","behavior_day_review","behavior_snapshot","estate_result","knowledge_loaded","daily_plan","continuous_clear",
                "fishing_result","quest_board_result","service_cooldown","npc_clue","npc_response_learned","dialogue_recovery",
                "future_plan","navigation_recovery","refill_result","progression_stage","farm_blueprint","mine_retreat","farm_first_policy",
                "mine_native_after","strategy_plan","upgrade_goal","sector_start","sector_end","sector_progress","mission_start",
                "mission_end","mission_pause","mission_resume","cognitive_review","cognitive_block_start","cognitive_block_end",
                "cognitive_shop_choice","cognitive_tactical_choice","watchdog_issue","precondition_failed","precondition_recovered",
                "night_lock","night_complete")):
                summary=copy.deepcopy(detail if isinstance(detail,dict) else {"detail":detail})
                if event=="decision":summary={k:summary.get(k) for k in ("source","response","scope","latency_s","model","role")}
                d["timeline"].append({"seq":self.seq,"time":game_clock(s),"event":event,"action":action,"outcome":outcome,"detail":summary})
            try:
                # Human-readable text is always present, with complete contextual
                # detail and verified before/after state. Structured copies opt-in.
                path=self.root/(day+("_daily.txt" if self.daily_single else "_events.txt"))
                fresh=not path.exists() or path.stat().st_size==0
                replay=None
                if self.daily_single and replay_cases.relevant(event,outcome):
                    if day not in self.replay_seen:
                        self.replay_seen[day]={replay_cases.identity(r) for r in replay_cases.read(path)} if path.exists() else set()
                    seen=self.replay_seen[day]
                    if len(seen)<replay_cases.LIMIT:
                        case=replay_cases.make(event,outcome,action,s,detail,release.WRITER,self.seq)
                        if case:
                            fingerprint=replay_cases.identity(case)
                            if fingerprint not in seen:
                                seen.add(fingerprint)
                                replay=case
                with path.open("a",encoding="utf-8-sig") as f:
                    if self.daily_single and fresh:
                        f.write(f"STARDEW LOCAL AGENT | DAILY LOG | schema=2 | save={self.save_key} | game_day={day}\n")
                    writer=f" | AI_VERSION={release.WRITER} | RUN={self.run} | CONNECTION={self.connection}" if self.daily_single else ""
                    f.write(f"[{data['game_time']} | {wall}] #{self.seq} {event} {action} {outcome} | {s.get('location')} ({s.get('tileX')},{s.get('tileY')}) | Energy {s.get('energy')} | Gold {s.get('money')}{writer}\n")
                    f.write("DETAIL "+json.dumps(data["detail"],ensure_ascii=False,separators=(",",":"))+"\n")
                    f.write("STATE "+json.dumps(data["state"],ensure_ascii=False,separators=(",",":"))+"\n\n")
                    if replay:
                        f.write("REPLAY "+json.dumps(replay,ensure_ascii=False,separators=(",",":"))+"\n")
                    if self.daily_single:
                        row=daily_tables.row(data,release.WRITER)
                        if row is not None:
                            d["table_pending"].append(row)
                        if len(d["table_pending"])>=daily_tables.MAX_ROWS:
                            f.write(daily_tables.timeline(d["table_pending"]))
                            d["table_pending"].clear()
                    if event in ("decision","action_before","native_input_before","phase_before","menu_before","run_start","run_end"):
                        f.flush()
                        os.fsync(f.fileno())
                if not self.daily_single and event.startswith("navigation_"):
                    with (self.root/(day+"_navigation.txt")).open("a",encoding="utf-8-sig") as f:
                        f.write(f"[{data['game_time']} | {wall}] {event} {outcome} | {s.get('location')} ({s.get('tileX')},{s.get('tileY')}) ")
                        f.write(json.dumps(data["detail"],ensure_ascii=False,separators=(",",":"))+"\n")
                if self.structured:
                    with (self.root/(day+".jsonl")).open("a",encoding="utf-8") as f:
                        f.write(json.dumps(data,ensure_ascii=False,separators=(",",":"))+"\n")
                    with self.index.open("a",encoding="utf-8",newline="") as f:
                        csv.writer(f).writerow([self.seq,self.run,data["decision"],day,data["game_time"],wall,event,action,outcome,
                            s.get("location"),s.get("energy"),s.get("money"),json.dumps(detail,ensure_ascii=False,separators=(",",":"))])
                if event in ("day_end","run_end","connection_lost"):
                    self.summarize(day if self.daily_single else None,final=event=="run_end")
                elif s.get("strategyVersion")==1 and time.monotonic()-self.last_summary.get(day,-1e9)>=(120 if self.daily_single else 30):
                    self.summarize(day)
                    self.last_summary[day]=time.monotonic()
            except OSError as e:
                self.failed="Research log failed: "+str(e)
                raise
            return self.seq
    def verified_day(self,previous,current):
        """Append the summary to the SAME previous-day TXT only after game save."""
        if not self.daily_single or not current.get("ready"):
            return
        import daily_metrics
        import life
        if (current.get("lastSaved") or {}).get("date")!=life.date_key(current):
            return
        if stamp(previous)==stamp(current):
            return
        with self.lock:
            day=stamp(previous)
            path=self.root/(day+"_daily.txt")
            if not path.exists():return
            marker="DAY_REPORT AI_VERSION="+release.WRITER+" NEXT_DATE="+life.date_key(current)+" "
            with path.open(encoding="utf-8-sig",errors="replace") as f:
                if any(line.startswith(marker) for line in f):return
            previous={**previous,"session":self.session}
            before_gold,after_gold=previous.get("money"),current.get("money")
            overnight_net=after_gold-before_gold if type(before_gold) is int and type(after_gold) is int else None
            self.emit("sleep_verified_day",previous,{"next_date":life.date_key(current),
                      "overnight_net":overnight_net,"money_after_save":after_gold},
                      action="sleep",outcome="confirmed")
            report=daily_metrics.report(path,release.WRITER)
            with path.open("a",encoding="utf-8-sig") as f:
                pending=self.days[day]["table_pending"]
                f.write(daily_tables.timeline(pending))
                pending.clear()
                f.write(marker+json.dumps(report,ensure_ascii=False)+"\n")
                f.write(daily_tables.summary(report,saved=True))

    def summarize(self,only_day=None,*,final=False):
        for day,d in self.days.items():
            if only_day is not None and day!=only_day:continue
            if self.daily_single:
                path=self.root/(day+"_daily.txt")
                summary={"scope":"current_run_only","events":dict(d["counts"]),"outcomes":dict(d["outcomes"]),"first":d["first"],"last":d["last"]}
                with path.open("a",encoding="utf-8-sig") as f:
                    f.write(daily_tables.timeline(d["table_pending"]))
                    d["table_pending"].clear()
                    f.write("CHECKPOINT AI_VERSION="+release.WRITER+" RUN="+self.run+" "+json.dumps(summary,ensure_ascii=False,separators=(",",":"))+"\n\n")
                if final:
                    import daily_metrics
                    report=daily_metrics.report(path,release.WRITER,compare=False)
                    with path.open("a",encoding="utf-8-sig") as f:
                        f.write(daily_tables.summary(report,saved=bool(report["counts"].get("saved_days"))))
                continue
            if self.structured:
                path=self.root/(day+"_summary.json")
                tmp=path.with_suffix(".tmp")
                tmp.write_text(json.dumps({"day":day,**d},ensure_ascii=False,indent=2),encoding="utf-8")
                os.replace(tmp,path)
            txt=self.root/(day+"_timeline.txt")
            first,last=d["first"],d["last"]
            lines=[day, f"Start: {game_clock(first)}  Gold {first.get('money')}  Energy {first.get('energy')}",
                f"End: {game_clock(last)}  Gold {last.get('money')}  Energy {last.get('energy')}",
                "Outcome counts: "+json.dumps(d["outcomes"],ensure_ascii=False),"","Chronological event index (full detail in daily events TXT):"]
            for entry in d["timeline"]:
                lines.append(f"[{entry['time']}] #{entry['seq']} {entry['event']} {entry['action']} {entry['outcome']}  "+json.dumps(entry["detail"],ensure_ascii=False))
            temp=txt.with_suffix(".tmp")
            temp.write_text("\n".join(lines)+"\n",encoding="utf-8-sig")
            os.replace(temp,txt)
    def finish(self,s,reason):
        self.emit("run_end",s,{"reason":reason},full=True,outcome="stopped")

def emit(event,s=None,detail=None,**kwargs):
    if ACTIVE:return ACTIVE.emit(event,s,detail,**kwargs)

def memory_db(default):
    """Experiments start with a fresh local memory, never prior guided sessions."""
    return ACTIVE.memory_path if ACTIVE is not None else default
