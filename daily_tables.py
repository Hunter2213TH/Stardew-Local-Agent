"""Human-readable tables in the same TXT; the raw replay stream remains intact."""
from __future__ import annotations

EVENTS={"decision","phase_after","phase_error","wait_reason","navigation_leg","navigation_late_arrival",
        "home_portal_retry","farm_result","bed_entry_verified","sleep_verified_day","sleep_yes_ack",
        "quest_board_result","letter_observed","run_start","run_end"}
MAX_ROWS=48


def cell(value,limit=120):
    if value is None:
        return "-"
    return str(value).replace("|","/").replace("\n"," ").replace("\r"," ").replace("\t"," ")[:limit]


def row(data,writer):
    event=data["event"]
    if event not in EVENTS:
        return None
    d=data["detail"] if isinstance(data["detail"],dict) else {}
    s=data["state"] or {}
    reason=d.get("reason") or d.get("error") or d.get("description")
    if event=="decision":
        reason=(d.get("response") or {}).get("goal")
    if event=="phase_after":
        b=d.get("behavior") or {}
        meta=b.get("phase_detail") or {}
        reason=meta.get("error") or (meta.get("wait_diagnostic") or {}).get("reason") or ("verified productive effect" if b.get("productive") else "")
        if type(d.get("gold_delta")) is int and d["gold_delta"]:
            reason=f"{reason or ''} Gold change {d['gold_delta']:+d}"
    if event in ("navigation_leg","navigation_late_arrival"):
        timing=d.get("timing") or {}
        reason=f"{d.get('source')} -> {d.get('destination')}; {timing.get('game_minutes','?')} game min"
        if d.get("home_retry"):
            reason+="; night retry"
    if event=="home_portal_retry":
        reason=f"{d.get('portal')} attempt {d.get('attempt')}/{d.get('limit')}"
    if event=="farm_result":
        reason=", ".join(f"{k}={v}" for k,v in (d.get("counts") or {}).items())
    return [data["game_time"],writer,f"{data['run'][:8]}:{data['seq']}",s.get("location"),
            event,data.get("action"),data.get("outcome"),s.get("energy"),s.get("money"),reason]


def table(rows,headers):
    return "\n".join(["| "+" | ".join(headers)+" |",
        "| "+" | ".join("---" for _ in headers)+" |",
        *["| "+" | ".join(cell(v) for v in r)+" |" for r in rows]])+"\n"


def timeline(rows):
    if not rows:return ""
    return "\nTABLE_ACTIVITY (incremental; full state and replay above)\n"+table(rows,
        ["Game time","AI version","Run:seq","Location","Event","Task","Result","Energy","Gold","Detail"])+"TABLE_END\n"


def summary(report, *, saved=False):
    c=report["counts"]
    r=report["rates"]
    details=report.get("details",{})
    rows=[
        ("Decisions",c.get("decisions",0),""),
        ("Wait decisions",c.get("wait_decisions",0),r.get("wait_decision_pct")),
        ("Walks arrived",c.get("walk_arrived",0),r.get("walking_arrival_pct")),
        ("Verified productive effects",c.get("productive_effects",0),""),
        ("Unique tilled tiles",c.get("tilled_tiles",0),"Observed unique positions"),
        ("Unique planted tiles",c.get("planted_tiles",0),"Observed unique positions"),
        ("Unique watered tiles",c.get("watered_tiles",0),"Observed unique positions"),
        ("Unique harvested tiles",c.get("harvested_tiles",0),"Not item quantity"),
        ("Verified quest deliveries/completions",c.get("quests_completed",0),"Distinct quest IDs"),
        ("Positive coin deltas during phases",details.get("gold_increase"),"Not all income"),
        ("Negative coin deltas during phases",details.get("gold_spend"),"Observed spending"),
        ("Net coin change during phases",details.get("gold_net"),"Excludes overnight"),
        ("Overnight net coin change",details.get("overnight_net"),"Actual before/after save, not necessarily shipping"),
        ("Home portal retries",c.get("home_retries",0),"Budgeted attempts"),
        ("Stuck/watchdog signals",c.get("stuck_signals",0),"Incidents, not unique failures"),
        ("Bed prompt time",details.get("bed_prompt_time"),"Verified entry to bed"),
        ("Sleep Yes acknowledged time",details.get("sleep_yes_time"),"Native response authorization"),
        ("Verified next-day save",c.get("saved_days",0),"Save may also follow a collapse"),
        ("Bedtime confirmed by Yes + save",details.get("bedtime_verified"),"Not inferred from time alone"),
    ]
    reasons=details.get("wait_reasons",{})
    out="\nTABLE_DAY_SUMMARY AI_VERSION="+report["writer"]+(" | SAVED\n" if saved else " | PARTIAL / RUN END\n")
    out+=table(rows,["Metric","Value","Meaning"])
    out+="\nTABLE_WAIT_REASONS\n"+table(sorted(reasons.items(),key=lambda x:(-x[1],x[0])),["Reason","Observed occurrences"])
    prior=report.get("comparison")
    if prior:
        out+="\nTABLE_PREVIOUS_VERSION_COMPARISON (different game days; not controlled)\n"
        out+=table([(k,v,prior["rates"].get(k)) for k,v in r.items()],["Rate %",report["writer"],prior["writer"]])
    return out+"TABLE_END\n"
