"""Per-save, per-portal evidence. A failed crossing is not a failed map edge."""
from __future__ import annotations

import audit
import knowledge
import agent

HOME_RETRY_LIMIT = 2
HOME_RETRY_DELAY_MS = 8000


def enabled(s):
    return s.get("navigationVersion", 0) >= 2 and s.get("decisionVersion") == 1


def key(s, target):
    x, y = target.tile
    return f"{s['location']}|{target.kind}|{x},{y}|{target.destination}"


def rows(s, profile):
    if profile is None or not enabled(s) or not profile.check(s):
        return {}
    return profile.data.setdefault("portal_evidence", {})


def available(s, targets, profile):
    history = rows(s, profile)
    if not history:
        return list(targets)
    date = knowledge.date_number(s)
    return [t for t in targets if history.get(key(s, t), {}).get("uncertain_day") != date]


def preferred(s, targets, profile):
    history = rows(s, profile)
    return [t for t in targets if history.get(key(s, t), {}).get("confirmed", 0) > 0]


def record(s, target, profile, confirmed, reason=""):
    if profile is None or not enabled(s) or not profile.check(s):
        return
    history = rows(s, profile)
    k = key(s, target)
    old = history.pop(k, {})
    if confirmed:
        old["confirmed"] = old.get("confirmed", 0) + 1
        old.pop("uncertain_day", None)
        old.pop("retry_after_ms", None)
    else:
        old["uncertain_day"] = knowledge.date_number(s)
        old["failures"] = old.get("failures", 0) + 1
        # Use the failure time, not the stale initial approach snapshot.
        old["retry_after_ms"] = agent.unix_ms() + HOME_RETRY_DELAY_MS
        old["last_failure"] = str(reason)[:240]
    history[k] = old
    while len(history) > 512:
        history.pop(next(iter(history)))
    profile.dirty = True
    audit.emit("portal_evidence", s, {"portal": k, "confirmed": confirmed,
        "reason": reason, "alternative_policy": "distinct live first; bounded night-only recovery"},
        action="travel", outcome="confirmed" if confirmed else "deferred")



def home_retry_candidates(s, targets, profile, *, now=None, forecast=False):
    """Planning only. Uncertain targets stay excluded during ordinary work.

    The forecast may see a cooling candidate for ETA, but cannot dispatch it.
    Exhausted budgets, unrecognized failures and closed/unlisted portals never
    become eligible. A v2.6.2 row may lack a timestamp and failure reason.
    """
    history = rows(s, profile)
    if not history:
        return []
    now = agent.unix_ms() if now is None else now
    day = knowledge.date_number(s)
    valid = []
    for t in targets:
        if t.kind not in ("warp", "door"):
            continue
        row = history.get(key(s,t), {})
        if row.get("uncertain_day") != day:
            continue
        attempts = row.get("home_attempts",0) if row.get("home_retry_day") == day else 0
        if attempts >= HOME_RETRY_LIMIT:
            continue
        reason = row.get("last_failure")
        if reason and "Expected warp not confirmed" not in reason and "No matching SMAPI journey authorization" not in reason:
            continue
        if not forecast and now < row.get("retry_after_ms",0):
            continue
        valid.append(t)
    return valid


def claim_home_retry(s, target, profile, *, now=None):
    """Consume and persist one retry before the native crossing request."""
    import journey
    if (s.get("ready") is not True or s.get("journeyBusy") is not False or s.get("menu") or s.get("gameEvent")
            or target not in journey.targets_from(s) or target not in home_retry_candidates(s, [target], profile, now=now)):
        return False
    row = rows(s,profile)[key(s,target)]
    day = knowledge.date_number(s)
    if row.get("home_retry_day") != day:
        row.update(home_retry_day=day,home_attempts=0)
    row["home_attempts"] += 1
    # Even an interruption after the claim cannot cause unlimited repeats.
    row["retry_after_ms"] = (agent.unix_ms() if now is None else now) + HOME_RETRY_DELAY_MS
    profile.dirty = True
    profile.flush(s)
    audit.emit("home_portal_retry",s,{"portal":key(s,target),
        "attempt":row["home_attempts"],"limit":HOME_RETRY_LIMIT,
        "fresh_idle_snapshots":2},action="travel",outcome="attempted")
    return True


def recover_legacy_log(s, profile, path):
    """Migrate old same-day edge blocks using exact same-run portal evidence.

    No log record authorizes an action. If the source cannot be matched, the
    old block remains intact. A rolled-back save has no matching block.
    """
    import json
    import re
    from pathlib import Path
    import journey

    if not enabled(s) or profile is None or not profile.check(s):
        return 0
    path = Path(path)
    try:
        if path.stat().st_size > 24 * 1024 * 1024:
            return 0
        f = path.open(encoding="utf-8-sig", errors="replace")
    except OSError:
        return 0
    count = 0
    pending = {}
    history = rows(s, profile)
    blocks = profile.data.get("route_blocks", {})
    converted=set()
    expected_header = f"save={profile.key} | game_day={audit.stamp(s)}"
    with f:
        if expected_header not in f.readline().strip():
            return 0
        event = None
        run = None
        seq = 0
        for line in f:
            if line.startswith("["):
                m = re.match(r"^\[.*?\] #(\d+) (\w+) travel\s*([^|]*)\|.*?AI_VERSION=([^ |]+) \| RUN=([^ |]+) \| CONNECTION=(\d+)", line)
                event = None
                if not m:
                    continue
                seq, event, outcome, writer, run_id, connection = m.groups()
                seq = int(seq)
                run = (run_id, connection)
                if writer != "2.6.1-beta":
                    event = None
                continue
            if not line.startswith("DETAIL ") or event not in ("native_input_before", "navigation_leg", "navigation_recovery"):
                continue
            try:
                d = json.loads(line[7:])
            except ValueError:
                event = None
                continue
            if not isinstance(d, dict):
                event = None
                continue
            if event == "native_input_before":
                a,b=d.get("source"),d.get("destination")
                x,y=d.get("x"),d.get("y")
                if journey.allowed_location(a) and journey.allowed_location(b) and d.get("kind") in ("warp","door") and all(type(v) is int and -1<=v<=5000 for v in (x,y)):
                    pending[run]=(seq,a,journey.Target(d["kind"],(x,y),b))
            elif run in pending:
                native_seq, source, target=pending[run]
                edge=source+">"+target.destination
                if seq-native_seq <= 12 and outcome.strip()=="confirmed" and event=="navigation_leg" and d.get("source")==source and d.get("destination")==target.destination and d.get("portal")==list(target.tile):
                    k=key({**s,"location":source},target)
                    row=history.setdefault(k,{})
                    if not row.get("confirmed"):
                        row["confirmed"]=1
                        count+=1
                elif seq-native_seq <= 12 and event=="navigation_recovery" and outcome.strip()=="deferred" and d.get("edge")==edge and "Expected warp not confirmed" in str(d.get("reason")):
                    block=blocks.get(edge,{})
                    if block.get("date")==journey.date_key(s) and block.get("reason")==d.get("reason") and block.get("until")==d.get("cooldown_until"):
                        k=key({**s,"location":source},target)
                        row=history.setdefault(k,{})
                        if row.get("uncertain_day")!=knowledge.date_number(s):
                            row["uncertain_day"]=knowledge.date_number(s)
                            row["failures"]=max(1,row.get("failures",0))
                            count+=1
                        converted.add(edge)
                pending.pop(run,None)
            event=None
    for edge in converted:
        blocks.pop(edge,None)
    if converted and count==0:
        count=len(converted)
    while len(history)>512:
        history.pop(next(iter(history)))
    if count:
        profile.dirty=True
        audit.emit("portal_history_migrated",s,{"updated":count,"source":"same-save daily log, exact native event pair"},action="travel",outcome="observed")
    return count
