"""Versioned day KPI from terminal observed events, not planning claims."""
from collections import Counter, defaultdict
import re
import json
from pathlib import Path

HEADER=re.compile(r'^\[(\d{2}:\d{2}) \| .*?\] #(\d+) (\S+) (.*?) \| (.*?) \| AI_VERSION=([^ |]+) \| RUN=([^ |]+)')
WALK={"arrived","blocked","rejected","interrupted","cancelled"}
STUCK={"task_route_loop","task_stall_checkpoint","watchdog_issue","bed_recovery_hold","progress_route_loop","deadlock_recovery"}
FARM={"till":"tilled_tiles","plant":"planted_tiles","water":"watered_tiles","harvest":"harvested_tiles"}


def verified_quest_ids(before,after,choice,outcome):
    """Quest completed flag or a verified native delivery, not mere acceptance."""
    b=(before.get("world") or {}).get("quests")
    a=(after.get("world") or {}).get("quests")
    result=set()
    if isinstance(b,list) and isinstance(a,list):
        old={q.get("id") for q in b if isinstance(q,dict) and q.get("completed") is False and q.get("id")}
        result.update(q["id"] for q in a if isinstance(q,dict) and q.get("id") in old and q.get("completed") is True)
    if outcome=="confirmed" and choice.kind=="life" and choice.data.get("name")=="deliver":
        if choice.data.get("quest_id"):
            result.add(choice.data["quest_id"])
    return sorted(str(v) for v in result)


def analyze(path):
    totals=defaultdict(Counter)
    reasons=defaultdict(Counter)
    tiles=defaultdict(lambda:defaultdict(set))
    quests=defaultdict(set)
    info=defaultdict(dict)
    yes_runs=defaultdict(set)
    save_runs=defaultdict(set)
    # Each persisted event is keyed by its original run/sequence. Checkpoints
    # and human-readable tables are not events and cannot inflate counters.
    seen=set()
    event=action=outcome=writer=None
    loc=clock=None
    with Path(path).open(encoding="utf-8-sig",errors="replace") as f:
        for line in f:
            m=HEADER.match(line)
            if m:
                clock,seq,event,tail,location_text,writer,run=m.groups()
                identity=(writer,run,seq)
                if identity in seen:
                    event=None
                    continue
                seen.add(identity)
                parts=tail.rsplit(" ",1)
                action,outcome=parts if len(parts)==2 else ("",tail.strip())
                loc=location_text.split(" (",1)[0]
                t=totals[writer]
                if event=="native_walk_result" and outcome in WALK:
                    t["walk_attempts"]+=1
                    t["walk_arrived"]+=outcome=="arrived"
                    t["walk_rejected"]+=outcome=="rejected"
                    t["walk_blocked"]+=outcome=="blocked"
                elif event=="decision":
                    t["decisions"]+=1
                    t["wait_decisions"]+=action=="wait"
                elif event=="goal_progress" and outcome=="progress":t["productive_effects"]+=1
                elif event=="phase_after" and outcome in ("confirmed","blocked","unconfirmed","rejected"):
                    t["actions_terminal"]+=1
                    t["actions_rejected"]+=outcome in ("rejected","blocked")
                    t["actions_confirmed"]+=outcome=="confirmed"
                elif event in STUCK:t["stuck_signals"]+=1
                elif event=="action_before" and action=="sleep":t["bed_attempts"]+=1
                elif event=="bed_entry_verified" and outcome=="prompt_seen":
                    t["bed_prompts"]+=1
                    info[writer]["bed_prompt_time"]=clock
                elif event=="sleep_yes_ack" and outcome=="authorized":
                    info[writer]["sleep_yes_time"]=clock
                    yes_runs[writer].add(run)
                elif event=="sleep_verified_day" and outcome=="confirmed":
                    t["saved_days"]+=1
                    save_runs[writer].add(run)
                elif event=="home_portal_retry" and outcome=="attempted":t["home_retries"]+=1
                continue
            if not event or not line.startswith("DETAIL "):
                continue
            if event not in ("action_after","phase_after","wait_reason","sleep_verified_day"):
                continue
            try:d=json.loads(line[7:])
            except (ValueError,TypeError):continue
            if not isinstance(d,dict):continue
            if event=="action_after" and outcome=="confirmed" and action in FARM:
                totals[writer][action+"_actions"]+=1
                target=d.get("target")
                if isinstance(target,list) and len(target)==2 and all(type(v) is int for v in target):
                    tiles[writer][FARM[action]].add((loc,*target))
            elif event=="phase_after":
                q=d.get("choice") or {}
                payload=q.get("data") or {}
                if outcome=="confirmed" and q.get("kind")=="life" and payload.get("name")=="deliver" and payload.get("quest_id"):
                    quests[writer].add(str(payload["quest_id"]))
                ids=d.get("quest_completed_ids")
                if isinstance(ids,list):quests[writer].update(str(v) for v in ids if isinstance(v,(str,int)) and v!="")
                delta=d.get("gold_delta")
                if type(delta) is int:
                    i=info[writer]
                    i["gold_increase"]=i.get("gold_increase",0)+max(delta,0)
                    i["gold_spend"]=i.get("gold_spend",0)+max(-delta,0)
                    i["gold_net"]=i.get("gold_net",0)+delta
            elif event=="wait_reason":
                reasons[writer][str(d.get("reason") or "unknown")[:120]]+=1
            elif event=="sleep_verified_day" and type(d.get("overnight_net")) is int:
                info[writer]["overnight_net"]=d["overnight_net"]
            event=None
    result={}
    for writer,t in totals.items():
        for label,positions in tiles[writer].items():
            t[label]=len(positions)
        t["quests_completed"]=len(quests[writer])
        i=info[writer]
        i["wait_reasons"]=dict(reasons[writer])
        i["bedtime_verified"]=bool(yes_runs[writer]&save_runs[writer])
        result[writer]={"counts":dict(t),"details":i}
    return result


def collect(path):
    return {writer:v["counts"] for writer,v in analyze(path).items()}


def rates(counts):
    def pct(n,d):return round(100*counts.get(n,0)/counts[d],2) if counts.get(d) else None
    return {"walking_arrival_pct":pct("walk_arrived","walk_attempts"),
            "walking_rejection_pct":pct("walk_rejected","walk_attempts"),
            "phase_rejection_or_block_pct":pct("actions_rejected","actions_terminal"),
            "phase_confirmed_pct":pct("actions_confirmed","actions_terminal"),
            "wait_decision_pct":pct("wait_decisions","decisions"),
            "bed_prompt_pct":pct("bed_prompts","bed_attempts")}


def report(path,writer,*,compare=True):
    p=Path(path)
    all_rows=analyze(p)
    totals={k:v["counts"] for k,v in all_rows.items()}
    current=totals.get(writer,{})
    prior=None
    for candidate in ([p,*sorted(p.parent.glob("*_daily.txt"),reverse=True)[:30]] if compare else []):
        try:
            data=totals if candidate==p else collect(candidate)
        except OSError:continue
        def version(k):
            match=re.match(r"(\d+)\.(\d+)\.(\d+)",k)
            return tuple(map(int,match.groups())) if match else (0,0,0)
        others=sorted((k for k in data if version(k)<version(writer) and data[k].get("walk_attempts")),key=version)
        if others:
            old=others[-1]
            prior={"date_file":candidate.name,"writer":old,"counts":data[old],"rates":rates(data[old])}
            break
    return {"writer":writer,"scope":"observed log events; counts include reconnects and potentially unsaved replays",
            "counts":current,"rates":rates(current),"details":all_rows.get(writer,{}).get("details",{}),"comparison":prior,
            "note":"Different days/conditions are not a controlled benchmark. Unique tiles are per writer/day/map, not item quantities. Null means unobserved or no denominator."}
