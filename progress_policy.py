"""V2.6 foreground progress arbitration. No game inputs or model-generated rules.

Old daily counters remain telemetry; live movement progress and scoped,
bounded cooldowns determine admission. All actual options still come from
observer_options and all native safety checks remain mandatory.
"""
from __future__ import annotations
from collections import defaultdict, deque
from dataclasses import replace
import time
import audit

MOVEMENT = {"travel", "approach", "explore", "recover", "mine_move"}
LOW = {"exploration", "resources", "blueprint"}
BAD = {"blocked", "unconfirmed", "stopped", "no_work", "no_site", "return incomplete", "unsupported"}
IDLE_STAGES = (3, 5, 10, 15, 30)


def enabled(s):
    return s.get("decisionVersion") == 1


def objective(o):
    return o.objective or o.id


def position(s):
    return (s.get("location"), s.get("tileX"), s.get("tileY"))


def clock(s):
    t = s["time"]
    return t // 100 * 60 + t % 100


def key(s, o):
    # Split a sector's objects and route waypoints; never quarantine the
    # entire farm for a failed strike. NPC pursuit stays identity-scoped.
    if o.kind in MOVEMENT:
        if o.kind == "travel":
            target = o.data.get("goal")
        elif objective(o).startswith("social:"):
            target = objective(o)
        else:
            target = o.data.get("target", o.data.get("tile", o.id))
        return ("move", s["location"], objective(o), str(target))
    return ("act", s["location"], o.id)


def actor_ready(s):
    return bool(s.get("ready") and not s.get("gameEvent") and not s.get("menu")
                and not (s.get("fishing") or {}).get("active")
                and s.get("health", 0) > 0 and s.get("energy", 0) > 18
                and 600 <= s["time"] < 2130
                and not str(s.get("location", "")).startswith("UndergroundMine"))


class Policy:
    def __init__(self):
        self.routes = defaultdict(lambda: deque(maxlen=12))
        self.cooldowns = {}
        self.unsafe = set()
        self.failed_targets = set()
        self.failed_routes = defaultdict(int)
        self.idle_since = None
        self.idle_key = None
        self.stage = 0
        self.last_review = -999.0
        self.reviews = 0
        self.last_wait_key = None
        self.recovery_budget = 0
        self.recovery_after = 0

    def reset_idle(self):
        self.idle_since = None
        self.idle_key = None
        self.stage = 0

    def pause(self):
        # Menu/event/animation/save time is not evidence of idleness.
        self.reset_idle()

    def cooling(self, s, o, now=None):
        now = time.monotonic() if now is None else now
        k = key(s, o)
        row = self.cooldowns.get(k)
        if not row:
            return False
        if now >= row[0] or clock(s) >= row[1]:
            self.cooldowns.pop(k, None)
            if k[0] == "move":
                self.routes.pop(k, None)
            return False
        return True

    def blocked(self, s, o, now=None):
        target=o.data.get("target")
        scope=(s["location"],objective(o),tuple(target) if isinstance(target,(list,tuple)) else None)
        return key(s, o) in self.unsafe or self.cooling(s, o, now) or o.kind in MOVEMENT and scope in self.failed_targets

    def record(self, before, after, o, outcome, productive, meta=None, now=None):
        now = time.monotonic() if now is None else now
        k = key(before, o)
        if (meta or {}).get("failed_portal") and o.kind == "travel":
            # Per-portal memory handles exact failure. A distinct fresh
            # portal or path should not inherit a whole-objective cooldown.
            self.cooldowns[k] = (now + 2, clock(after) + 10)
            return
        if o.kind in MOVEMENT:
            a, b = position(before), position(after)
            if outcome == "confirmed" and a != b:
                history = self.routes[k]
                # Positive progress includes detours: new positions/edges are
                # not capped by a fixed command count. Actual repeated
                # directed edges or A->B->A->B patterns trigger cooldown.
                repeated_edge = sum(x == (a, b) for x in history)
                reverse = (b, a) in history
                history.append((a, b))
                if repeated_edge >= 2 or repeated_edge >= 1 and reverse:
                    self.cooldowns[k] = (now + 12, clock(after) + 20)
                    self.failed_routes[k] += 1
                    audit.emit("progress_route_loop", after,
                               {"objective": objective(o), "from": a, "to": b, "actual_reverse": reverse},
                               action=o.id, outcome="cooldown")
                else:
                    self.reset_idle()
                return
            if outcome in BAD or outcome == "confirmed" and a == b:
                self.failed_routes[k] += 1
                self.cooldowns[k] = (now + min(45, 5 * self.failed_routes[k]), clock(after) + 20)
            return
        if productive or outcome == "planned":
            self.reset_idle()
            self.unsafe.discard(k)
            return
        if outcome in BAD and o.kind not in ("wait", "sleep"):
            # Unconfirmed item, tool or transaction input is NOT a soft
            # limit. A different freshly generated target remains eligible.
            self.unsafe.add(k)
            target=o.data.get("tile")
            if target is None and "x" in o.data and "y" in o.data:target=(o.data["x"],o.data["y"])
            if isinstance(target,(list,tuple)):
                self.failed_targets.add((before["location"],objective(o),tuple(target)))

    def observe_idle(self, s, raw, permitted, now=None, waiting=False):
        now = time.monotonic() if now is None else now
        if not actor_ready(s):
            self.pause()
            return 0
        if not waiting and self.idle_since is None and any(o.kind != "wait" and o.family not in LOW and o.family != "recovery" for o in permitted):
            return 0
        sig = position(s)
        if self.idle_since is None or sig != self.idle_key:
            self.idle_since, self.idle_key, self.stage = now, sig, 0
        elapsed = now - self.idle_since
        stage = max((n for n in IDLE_STAGES if elapsed >= n), default=0)
        if stage > self.stage:
            self.stage = stage
            audit.emit("deadlock_recovery", s, {"stage_seconds": stage,
                "raw": [o.id for o in raw if o.kind != "wait"][:32],
                "admitted": [o.id for o in permitted if o.kind != "wait"][:32],
                "position": list(sig), "hard_guards_retained": True},
                action="recovery", outcome="detected")
        return stage

    def review_due(self, s, options, now=None):
        now = time.monotonic() if now is None else now
        return actor_ready(s) and s["time"]<2030 and self.reviews<2 and self.stage >= 30 and now - self.last_review >= 90 and any(o.kind != "wait" for o in options)

    def filter(self, s, opts, behavior, now=None):
        import agency
        now = time.monotonic() if now is None else now
        work, low, idle, removed = [], [], [], []
        for o in opts:
            f = agency.family(o)
            if o.kind == "wait":
                idle.append(o)
                continue
            if agency.essential_travel(s, o):
                retry = behavior.exit_retry.get(agency.essential_key(s, o), {})
                if clock(s) < retry.get("retry_at", 0) and s["time"] < 2300:
                    removed.append({"id": o.id, "reason": "verified essential route retry cooldown"})
                    continue
            if self.blocked(s, o, now):
                removed.append({"id": o.id, "reason": "scoped failed action or live route cooldown"})
                continue
            # Scores are soft, never a global movement quota.
            bonus = 20 if behavior.goal and behavior.goal["objective"] == objective(o) else 0
            penalty = 0 if agency.urgent(o) else min(20, behavior.counts[f] * 2)
            adjusted = replace(o, score=o.score + bonus - penalty)
            if f in LOW or f == "recovery":
                low.append(adjusted)
            else:
                work.append(adjusted)
        # Keep recovery available only as an idle fallback. Never mask a
        # real time-sensitive task due to exploration or old daily caps.
        stage = self.observe_idle(s, opts, work, now)
        if work:
            return work + idle, removed
        if low and actor_ready(s):
            normal = [o for o in low if o.family != "recovery" and
                      behavior.counts[o.family] < agency.DAILY_LIMITS.get(o.family, 4)]
            if normal and stage < 10:
                return normal + idle, removed
            # After a bounded idle period admit a real fallback. Exploration
            # only uses options that the live map generator supplied.
            if stage >= 10 and now >= self.recovery_after and self.recovery_budget < 20:
                choices = sorted(low, key=lambda o: (o.family == "recovery", o.score), reverse=True)
                # Both a recovery movement and the next direct work need
                # revalidation; this is not permission to issue raw input.
                return choices + idle, removed
        return idle, removed

    def chosen(self, s, o, now=None):
        if o.family in LOW or o.family == "recovery":
            now = time.monotonic() if now is None else now
            if self.stage >= 10:
                self.recovery_after = now + 5
                self.recovery_budget += 1
