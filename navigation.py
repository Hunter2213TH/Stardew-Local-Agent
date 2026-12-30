"""Bounded, local-only tile navigation using A* and live game observations."""
from __future__ import annotations

import argparse
from collections import deque
from dataclasses import dataclass
import heapq
import json
import math
import time
import urllib.request

import agent

TILE = 64
TOLERANCE = 12
STATE_MAX_AGE = 0.9
MAP_MAX_AGE = 2.0
MAX_PATH = 18
MAX_SECONDS = 40
DIRECTIONS = ((1, 0), (0, 1), (-1, 0), (0, -1))
SCANS = {(dx, dy): scan for scan, dx, dy in agent.MOVES.values()}


class NavigationStop(RuntimeError):
    pass


class ObservationInterrupted(NavigationStop):
    """Transport, focus or authorization changed, not a gameplay obstruction."""
    pass


def observation_interrupted(error):
    return isinstance(error,ObservationInterrupted) or any(x in str(error).lower() for x in (
        "state stale","position is stale","stale state","no fresh post-", "observation is stale","map too old","world data stale",
        "lease revoked","lease unavailable","game not foreground","game lost foreground",
        "game not ready","menu/animation","activity scene changed",
        "observer stopped","f9, focus","permission, focus","session or location changed"
    ))


@dataclass(frozen=True)
class Grid:
    x: int
    y: int
    rows: tuple[str, ...]

    @classmethod
    def parse(cls, state, now=None):
        try:
            now = agent.unix_ms() if now is None else now
            m = state["nav"]
            if state.get("bridgeVersion") not in (2, 3, 4, 5, 6, 10) or m["location"] != state["location"]:
                raise ValueError("wrong map or bridge version")
            age = (now - m["sampledAt"]) / 1000
            if not -0.5 <= age <= MAP_MAX_AGE:
                raise ValueError("map too old")
            x, y = m["originX"], m["originY"]
            rows = m["rows"]
            if (type(x) is not int or type(y) is not int or x < 0 or y < 0
                    or not isinstance(rows, list) or not 1 <= len(rows) <= 21
                    or not isinstance(rows[0], str) or not 1 <= len(rows[0]) <= 21
                    or not all(isinstance(r, str) and len(r) == len(rows[0])
                               and set(r) <= {".", "#"} for r in rows)):
                raise ValueError("malformed map")
            return cls(x, y, tuple(rows))
        except (KeyError, TypeError, ValueError) as exc:
            detail = state.get("navError") if isinstance(state, dict) else None
            raise NavigationStop(f"Navigation map unavailable: {detail or exc}") from exc

    def cell(self, tile):
        x, y = tile[0] - self.x, tile[1] - self.y
        if 0 <= y < len(self.rows) and 0 <= x < len(self.rows[0]):
            return self.rows[y][x]
        return "?"

    def free(self, tile):
        return self.cell(tile) == "."


def manhattan(a, b):
    return abs(a[0] - b[0]) + abs(a[1] - b[1])


def astar(grid, start, goal, blocked_edges=frozenset(), familiar=None, roads=None):
    familiar=familiar or {}
    roads=roads or set()
    """Return cardinal path inclusive of endpoints; unknown tiles are blocked."""
    if start == goal:
        return [start]
    if not grid.free(goal) or grid.cell(start) == "?":
        return None
    # Among the shortest safe paths, prefer fewer turns to avoid zigzags.
    first = (start, (0, 0))
    opened = [(manhattan(start, goal), 0, 0, 0, first)]
    came_from, cost = {}, {first: (0, 0, 0)}
    while opened:
        _, turns, unfamiliar, distance, node = heapq.heappop(opened)
        if (distance, turns, unfamiliar) != cost[node]:
            continue
        current, heading = node
        if current == goal:
            path = [current]
            while node in came_from:
                node = came_from[node]
                path.append(node[0])
            return path[::-1]
        for dx, dy in DIRECTIONS:
            nxt = current[0] + dx, current[1] + dy
            if not grid.free(nxt) or (current, nxt) in blocked_edges:
                continue
            direction = (dx, dy)
            new = (nxt, direction)
            new_cost = (distance + (1.0 if not roads or nxt in roads else 1.55), turns + int(heading not in ((0, 0), direction)), unfamiliar + int((current,nxt) not in familiar))
            if new_cost < cost.get(new, (math.inf, math.inf, math.inf)):
                cost[new] = new_cost
                came_from[new] = node
                heapq.heappush(opened, (new_cost[0] + manhattan(nxt, goal), new_cost[1], new_cost[2], new_cost[0], new))
    return None


def tile_of(state):
    return int(state["feetX"] // TILE), int(state["feetY"] // TILE)


def route_choices(grid, start):
    """Find a few deterministic reachable trial goals, 3–6 moves away."""
    queue = deque([(start, 0)])
    seen = {start}
    options = []
    while queue:
        tile, d = queue.popleft()
        if 3 <= d <= 6 and manhattan(start, tile) >= 2:
            options.append((tile, d))
        if d == 6:
            continue
        for dx, dy in DIRECTIONS:
            nxt = tile[0] + dx, tile[1] + dy
            if nxt not in seen and grid.free(nxt):
                seen.add(nxt)
                queue.append((nxt, d + 1))
    # Prefer varied directions; prevent an unnecessarily large model context.
    selected = []
    for dx, dy in DIRECTIONS:
        ranked = sorted((entry for entry in options
                         if (entry[0][0] - start[0]) * dx + (entry[0][1] - start[1]) * dy > 0),
                        key=lambda entry: (-((entry[0][0] - start[0]) * dx +
                                             (entry[0][1] - start[1]) * dy),
                                           abs(entry[1] - 4), entry[0]))
        for entry in ranked:
            if entry not in selected:
                selected.append(entry)
                break
    return selected


def render_map(grid, player, path=()):
    path = set(path)
    print("      " + "".join(str((grid.x+i)//10 % 10) for i in range(len(grid.rows[0]))))
    print("      " + "".join(str((grid.x+i) % 10) for i in range(len(grid.rows[0]))))
    for j, row in enumerate(grid.rows):
        y = grid.y + j
        cells = "".join("@" if (grid.x+i, y) == player else "+" if (grid.x+i, y) in path
                        else ch for i, ch in enumerate(row))
        print(f"{y:4d}  {cells}")
    print("@ player | . walkable | # blocked | + planned route")
    print(f"Current X Y: {player[0]} {player[1]}")


def choose_with_model(state, candidates, model):
    # Goal IDs are checked again locally. The model never invents coordinates
    # or issues keyboard events. Candidate 0 always means stop.
    choices = [{"id": i+1, "x": tile[0], "y": tile[1], "steps": steps}
               for i, (tile, steps) in enumerate(candidates)]
    allowed = list(range(len(candidates)+1))
    schema = {"type": "object", "properties": {
        "choice": {"type": "integer", "enum": allowed},
        "reason": {"type": "string", "maxLength": 140}},
        "required": ["choice", "reason"], "additionalProperties": False}
    payload = {
        "model": model, "stream": False, "format": schema, "keep_alive": "15m",
        "options": {"temperature": 0.1, "num_ctx": 2048, "num_predict": 120},
        "messages": [
            {"role": "system", "content": "Choose one short exploration destination for a Stardew Valley "
             "movement test. All supplied candidates are reachable on an estimated collision map; "
             "no resource or landmark data is provided, so do not claim a purpose other than exploration. "
             "Choose 0 to stop, especially if health or energy is low. Return only structured JSON."},
            {"role": "user", "content": json.dumps({"location": state["location"], "time": state["time"],
                "energy": state["energy"], "health": state["health"], "player": tile_of(state),
                "choices": choices})}]
    }
    request = urllib.request.Request("http://127.0.0.1:11434/api/chat",
        data=json.dumps(payload).encode(), headers={"Content-Type": "application/json"})
    start = time.monotonic()
    with urllib.request.build_opener(urllib.request.ProxyHandler({})).open(request, timeout=120) as r:
        reply = json.load(r)
    result = json.loads(reply["message"]["content"])
    if (not isinstance(result, dict) or set(result) != {"choice", "reason"}
            or type(result["choice"]) is not int or result["choice"] not in allowed
            or not isinstance(result["reason"], str) or len(result["reason"]) > 140):
        raise NavigationStop("Model gave an invalid choice. No movement.")
    print(f"Planner latency: {time.monotonic()-start:.2f}s")
    print(json.dumps(result, ensure_ascii=False))
    return None if result["choice"] == 0 else candidates[result["choice"]-1][0]


def wait_for_map():
    deadline = time.monotonic() + 60
    issue = "No ready game state"
    print("Waiting for v0.2 bridge and collision map (60s)...", flush=True)
    while time.monotonic() < deadline:
        state = agent.read_state()
        if state and state.get("ready"):
            if state.get("bridgeVersion") not in (2, 3, 4, 5, 6, 10):
                raise NavigationStop("Old bridge detected. Build and install v0.2, then restart SMAPI.")
            try:
                grid = Grid.parse(state)
                tile_of(state)
                return state, grid
            except (NavigationStop, KeyError, TypeError) as exc:
                issue = str(exc)
                if state.get("navError"):
                    raise NavigationStop(issue) from exc
        time.sleep(0.15)
    raise NavigationStop(issue)


class Controller:
    def __init__(self, driver, armed):
        self.driver = driver
        self.session = armed["session"]
        self.location = armed["location"]
        self.arm = armed["armedSince"]
        self.deadline = time.monotonic() + MAX_SECONDS

    def current(self):
        if time.monotonic() >= self.deadline:
            raise NavigationStop("Navigation time limit reached")
        s = agent.read_state()
        if not self.driver.foreground():
            raise ObservationInterrupted("Game lost foreground; input released")
        if not s or agent.unix_ms()-s.get("publishedAt",0)>STATE_MAX_AGE*1000:
            raise ObservationInterrupted("Live state stale or unavailable; input released")
        if s.get("session")!=self.session:
            raise ObservationInterrupted("Bridge session changed; input released")
        if s.get("location")!=self.location:
            raise NavigationStop("Unexpected location changed during ordinary walking")
        if s.get("reflexVersion"):
            import autonomy_context as ac,reflex
            ac.current(s,self.driver)
            reflex.checkpoint(s)
        if not s.get("ready"):
            raise ObservationInterrupted("Game not ready (menu/animation); input released")
        if not agent.is_armed(s,self.session,self.arm,location=self.location) or s.get("armedSince")!=self.arm:
            raise ObservationInterrupted("Movement lease changed or expired; input released")
        if s.get("bridgeVersion") not in (2, 3, 4, 5, 6, 10) or s.get("health", 0) <= 0:
            raise NavigationStop("Stopped: bridge version or health")
        import autonomy_context as ac
        ac.current(s, self.driver)
        try:Grid.parse(s)
        except NavigationStop as exc:
            if "too old" in str(exc) or "stale" in str(exc):raise ObservationInterrupted("Navigation map stale; input released") from exc
            raise
        return s

    def pulse(self, direction, seconds, before):
        # Hold one key briefly, check permission during hold and always release.
        scan = SCANS[direction]
        self.current()
        try:
            self.driver.send(scan)
            until = time.monotonic() + seconds
            while time.monotonic() < until:
                self.current()
                time.sleep(0.012)
        finally:
            self.driver.send(scan, release=True)
        release_ms = agent.unix_ms()
        # Wait for a new observation *after release*, not a repeated pre-pulse
        # snapshot. The timeout fails closed instead of blindly pressing again.
        until = time.monotonic() + 0.35
        while time.monotonic() < until:
            s = self.current()
            if s["publishedAt"] > max(before["publishedAt"], release_ms):
                return s
            time.sleep(0.015)
        raise ObservationInterrupted("Stopped: no fresh post-pulse position")

    def step(self, start, target):
        """Center within current tile or move to one cardinal neighbor."""
        if manhattan(start, target) > 1:
            raise NavigationStop("Invalid non-adjacent waypoint")
        import native_walk
        initial=self.current()
        if native_walk.enabled(initial):
            if tile_of(initial)!=start:return False
            if start!=target and not Grid.parse(initial).free(target):return False
            return native_walk.walk(self,initial,target,{start,target})
        deadline = time.monotonic() + 3
        target_x, target_y = target[0]*TILE + TILE/2, target[1]*TILE + TILE/2
        previous_dist = math.inf
        no_progress = 0
        s = self.current()
        while time.monotonic() < deadline:
            tile = tile_of(s)
            if tile not in (start, target):
                if s.get("goalVersion"):raise ObservationInterrupted("Movement overshot verified corridor; re-observe actual position")
                raise NavigationStop("Stopped: moved outside planned corridor")
            if tile != target and not Grid.parse(s).free(target):
                return False
            ex, ey = target_x - s["feetX"], target_y - s["feetY"]
            if abs(ex) <= TOLERANCE and abs(ey) <= TOLERANCE and tile == target:
                return True
            distance = abs(ex) + abs(ey)
            if distance >= previous_dist - 2:
                no_progress += 1
            else:
                no_progress = 0
            previous_dist = distance
            if no_progress >= 5:
                return False

            # Align the perpendicular coordinate before crossing a tile edge.
            # Use adaptive pulse length to avoid the v0.1 overrun.
            dx, dy = target[0]-start[0], target[1]-start[1]
            if dx != 0 and abs(ey) > TOLERANCE:
                direction, error = (0, 1 if ey > 0 else -1), abs(ey)
            elif dy != 0 and abs(ex) > TOLERANCE:
                direction, error = (1 if ex > 0 else -1, 0), abs(ex)
            elif abs(ex) >= abs(ey):
                direction, error = (1 if ex > 0 else -1, 0), abs(ex)
            else:
                direction, error = (0, 1 if ey > 0 else -1), abs(ey)
            seconds = max(0.018, min(0.08, (error - 5) / 430))
            s = self.pulse(direction, seconds, s)
        return False

    def segment(self, path):
        """Hold one direction across a verified straight corridor, then center once."""
        start, target = path[0], path[-1]
        direction = tuple(b-a for a,b in zip(start,path[1]))
        if direction not in SCANS or any(tuple(b-a for a,b in zip(u,v)) != direction
                                         for u,v in zip(path,path[1:])):
            raise NavigationStop("Invalid straight corridor")
        s = self.current()
        if tile_of(s) != start:
            raise NavigationStop("Player moved before segment")
        axis = 0 if direction[0] else 1
        along, cross = ("feetX","feetY") if axis==0 else ("feetY","feetX")
        sign = direction[axis]
        if abs(s[cross]-(start[1-axis]*TILE+TILE/2)) > TOLERANCE:
            if not self.step(start,start):
                raise NavigationStop("Could not align for turn")
            s = self.current()
        if not all(Grid.parse(s).free(t) for t in path[1:]):
            return False
        scan = SCANS[direction]
        end_pos = target[axis]*TILE+TILE/2
        started = last_progress = time.monotonic()
        last_pos = s[along]
        last_sample = s["publishedAt"]
        speed = 300.0
        blocked = False
        try:
            self.current()
            self.driver.send(scan)
            while True:
                s = self.current()
                tile = tile_of(s)
                if tile not in path:
                    if s.get("navigationVersion",0)>=2:raise ObservationInterrupted("Movement overshot verified corridor; re-observe actual position")
                    raise NavigationStop("Stopped: outside straight corridor")
                grid = Grid.parse(s)
                index = path.index(tile)
                if any(not grid.free(t) for t in path[index+1:]):
                    blocked = True
                    break
                now = time.monotonic()
                elapsed = (s["publishedAt"]-last_sample)/1000
                if elapsed > 0:
                    delta = sign*(s[along]-last_pos)
                    if delta > 1:
                        last_progress = now
                        speed = .55*speed+.45*min(800,max(30,delta/elapsed))
                    last_pos,last_sample = s[along],s["publishedAt"]
                remaining = sign*(end_pos-s[along])
                # Live snapshots are sampled; anticipate position between
                # samples and one short game frame of input-release latency.
                age = max(0,min(.09,(agent.unix_ms()-s["publishedAt"])/1000))
                release_margin=max(8,min(30,speed*(age+.020)+6))
                if s.get("navigationVersion",0)>=2:
                    release_margin=max(release_margin,min(47,speed*(age+.045)+12))
                if remaining <= release_margin:
                    break
                if now-last_progress > .48 or now-started > max(2,len(path)*.85):
                    blocked = True
                    break
                time.sleep(.012)
        finally:
            self.driver.send(scan,release=True)
        released = agent.unix_ms()
        until = time.monotonic()+.65
        while time.monotonic()<until:
            s = self.current()
            if s["publishedAt"]>released:
                break
            time.sleep(.015)
        else:
            raise ObservationInterrupted("Stopped: no fresh post-segment observation")
        actual = tile_of(s)
        if actual not in path:
            if s.get("navigationVersion",0)>=2:raise ObservationInterrupted("Movement overshot verified corridor; re-observe actual position")
            raise NavigationStop("Stopped: moved outside planned corridor")
        if blocked and actual!=target:
            return False
        # Correction normally requires no more than a short pulse at the turn
        # or endpoint. Never pulse over intermediate tiles.
        if actual==target and all(abs(s[k]-(target[i]*TILE+TILE/2))<=TOLERANCE
                                  for i,k in enumerate(("feetX","feetY"))):
            return True
        if manhattan(actual,target)<=1:
            return self.step(actual,target)
        return False

    def follow_verified_prefix(self,path,blocked_edges=()):
        """Execute the planner's exact cardinal prefix, not a second A* path.
        Hold a direction along straight segments and revalidate each turn.
        The existing SMAPI lease, foreground checks and key-release finally
        remain authoritative; this method cannot issue a warp or teleport.
        """
        import audit,atlas,knowledge
        path=list(path)
        bad=set(blocked_edges)
        if not 1<=len(path)<=11 or any(manhattan(a,b)!=1 for a,b in zip(path,path[1:])):
            raise NavigationStop("Invalid verified navigation prefix")
        import native_walk
        initial=self.current()
        if native_walk.enabled(initial) and len(path)>1:
            start=tile_of(initial)
            goal=path[-1]
            if start!=path[0]:raise NavigationStop("Verified prefix start changed")
            if hasattr(self,"steps"):
                if self.steps+len(path)-1>getattr(self,"step_budget",80):raise NavigationStop("Journey step cap reached")
                self.steps+=len(path)-1
            grid=Grid.parse(initial)
            area={(x,y) for y,row in enumerate(grid.rows,grid.y) for x,c in enumerate(row,grid.x)
                  if c=="." and abs(x-start[0])<=10 and abs(y-start[1])<=10}
            area.add(start)
            if goal not in area:return "Stopped: native goal no longer free"
            detail={"from":start,"to":goal,"goal":goal,"mode":"native_tick","admitted_prefix":path}
            audit.emit("movement_before",initial,detail,action="walk")
            try:ok=native_walk.walk(self,initial,goal,area,bad,atlas.local_roads(initial,knowledge.ACTIVE))
            except Exception as exc:
                audit.emit("movement_after",agent.read_state() or initial,{**detail,"error":str(exc)},action="walk",outcome="unconfirmed")
                raise
            live=self.current()
            actual=tile_of(live)
            audit.emit("movement_after",live,detail,action="walk",outcome="arrived" if ok else "blocked")
            if ok and actual==goal:return f"arrived at X={goal[0]} Y={goal[1]}"
            return "Partial native recovery; replan from actual position" if actual!=start else "Stopped: native route blocked"
        ix=0
        while ix<len(path)-1:
            s=self.current()
            actual=tile_of(s)
            if actual!=path[ix]:raise NavigationStop("Verified prefix start changed")
            grid=Grid.parse(s)
            end=ix+1
            heading=(path[end][0]-path[ix][0],path[end][1]-path[ix][1])
            while end<len(path)-1 and (path[end+1][0]-path[end][0],path[end+1][1]-path[end][1])==heading:end+=1
            corridor=path[ix:end+1]
            # If a new obstruction is farther along this straight segment,
            # move only the still-verified prefix and replan beside it.
            cut=next((i for i,(u,v) in enumerate(zip(corridor,corridor[1:]),1) if not grid.free(v) or (u,v) in bad),len(corridor))
            clipped=cut<len(corridor)
            corridor=corridor[:cut]
            if len(corridor)<2:return "Stopped: live corridor changed"
            end=ix+len(corridor)-1
            detail={"from":corridor[0],"to":corridor[-1],"goal":path[-1],"corridor":corridor,"mode":"v14_verified_prefix"}
            print(f"NAV WALK {len(corridor)-1} tiles; {corridor[0]} -> {corridor[-1]}",flush=True)
            audit.emit("movement_before",s,detail,action="walk")
            try:
                if s.get("navigationVersion",0)>=2 and len(corridor)==2:
                    ok=self.step(*corridor)
                else:
                    ok=self.segment(corridor)
                if not ok and s.get("navigationVersion",0)>=2:
                    # Continuous movement can jam at a tight corner even with
                    # a free tile on the map. Recenter and retry exactly one
                    # verified cardinal tile before remembering a collision.
                    fresh=self.current()
                    p=tile_of(fresh)
                    if p in corridor and corridor.index(p)<len(corridor)-1:
                        q=corridor[corridor.index(p)+1]
                        if Grid.parse(fresh).free(q) and (p,q) not in bad and self.step(p,p):
                            self.step(p,q)
                            fresh=self.current()
                            if tile_of(fresh)==corridor[-1]:ok=True
                            elif tile_of(fresh)==q:
                                audit.emit("movement_after",fresh,detail,action="walk",outcome="partial_recovery")
                                return "Partial precise recovery; replan from actual position"
            except Exception as exc:
                audit.emit("movement_after",agent.read_state() or s,{**detail,"error":str(exc)},action="walk",outcome="unconfirmed")
                raise
            live=self.current()
            actual=tile_of(live)
            audit.emit("movement_after",live,detail,action="walk",outcome="arrived" if ok and actual==corridor[-1] else "blocked")
            if actual not in corridor:raise NavigationStop("Unexpected tile outside verified prefix")
            if ok and actual==corridor[-1]:
                if knowledge.ACTIVE is not None:knowledge.ACTIVE.record_segment(s,corridor)
                ix=end
                if clipped:return "Stopped: live corridor changed after safe prefix"
                continue
            if actual!=corridor[-1]:
                i=corridor.index(actual)
                atlas.fail(live,knowledge.ACTIVE,actual,corridor[i+1])
            return "Stopped: prefix interrupted by collision; replan from actual position"
        return f"arrived at X={path[-1][0]} Y={path[-1][1]}"

    def go_targets(self, goals, initial_blocked_edges=(), limit=40):
        """Multi-goal local A*: execute exact verified path, retry a different
        stand after physical collision. No unverified tile or implicit warp."""
        import atlas, knowledge, navengine
        goals=set(goals)
        failed=set(initial_blocked_edges)
        attempts=0
        for _ in range(10):
            s=self.current()
            start=tile_of(s)
            grid=Grid.parse(s)
            if start in goals:return f"arrived at X={start[0]} Y={start[1]}"
            bad=failed|navengine.ordinary_blocks(s)|atlas.failure_edges(s,knowledge.ACTIVE)
            costs,parents=atlas.reachable(grid,start,bad,limit=limit-attempts)
            available=[p for p in goals if p in costs]
            if not available:return "Stopped: no verified local stand/path"
            end=min(available,key=lambda p:(costs[p],p))
            path=[end]
            while path[-1]!=start:path.append(parents[path[-1]])
            path=path[::-1]
            if s.get("goalVersion"):
                roads=atlas.local_roads(s,knowledge.ACTIVE)
                paths=[astar(grid,start,p,bad,roads=roads) for p in sorted(available,key=lambda p:costs[p])[:8]]
                paths=[p for p in paths if p and len(p)-1<=limit-attempts]
                if paths:path=min(paths,key=lambda p:sum(.65 if t in roads else 1 for t in p[1:]))
            path=path[:11]
            attempts+=len(path)-1
            result=self.follow_verified_prefix(path,bad)
            actual=tile_of(self.current())
            if result.startswith("arrived"):
                if actual in goals:return result
            elif result.startswith("Partial") and actual!=start:continue
            elif actual in path and path.index(actual)<len(path)-1:
                failed.add((actual,path[path.index(actual)+1]))
            else:return result
            if attempts>=limit:break
        return "Stopped: bounded local recovery exhausted"

    def go_adjacent(self,target):
        goals={(target[0]+dx,target[1]+dy) for dx,dy in DIRECTIONS}
        return self.go_targets(goals,{(p,target) for p in goals},limit=32)

    def go(self, goal, initial_blocked_edges=()):
        if self.current().get("navigationVersion",0)>=2:
            return self.go_targets({goal},initial_blocked_edges,limit=60)
        blocked_edges = set(initial_blocked_edges)
        attempts, reroutes = 0, 0
        recent=[]
        while attempts < MAX_PATH*2 and reroutes <= 5:
            s = self.current()
            start = tile_of(s)
            if s.get("betaVersion"):
                recent.append(start)
                # One backtrack is permitted. Repeated return to the same
                # coordinate cannot be treated as progress on this route.
                if recent.count(start)>=3:
                    import audit
                    audit.emit("navigation_recovery",s,{"goal":goal,"repeat":start,"recent":recent[-8:]},action="walk",outcome="loop_aborted")
                    return "Stopped: repeated waypoint; route needs new plan"
            if start == goal:
                return f"arrived at X={goal[0]} Y={goal[1]}"
            import knowledge
            import atlas
            if s.get("betaVersion"):
                blocked_edges |= atlas.failure_edges(s,knowledge.ACTIVE)
            roads=atlas.local_roads(s,knowledge.ACTIVE) if s.get("betaVersion") else None
            path = astar(Grid.parse(s), start, goal, blocked_edges,knowledge.route_familiarity(s),roads)
            if not path or len(path)-1 > (MAX_PATH*2 if s.get("betaVersion") else MAX_PATH)-attempts:
                return "Stopped: no safe route within trial limits"
            heading = tuple(b-a for a,b in zip(start,path[1]))
            corridor = [start,path[1]]
            for u,v in zip(path[1:],path[2:]):
                if len(corridor)>=11 or tuple(b-a for a,b in zip(u,v))!=heading:
                    break
                corridor.append(v)
            nxt = corridor[-1]
            print(f"Walk {len(corridor)-1} tiles continuously; {start} -> {nxt} -> {goal}", flush=True)
            attempts += len(corridor)-1
            import audit
            detail={"from":start,"to":nxt,"goal":goal,"corridor":corridor,"mode":"continuous"}
            audit.emit("movement_before",s,detail,action="walk")
            try:moved=self.segment(corridor)
            except Exception as exc:
                audit.emit("movement_after",agent.read_state() or s,{**detail,"error":str(exc)},action="walk",outcome="unconfirmed")
                raise
            observation=agent.read_state() or s
            audit.emit("movement_after",observation,detail,action="walk",outcome="arrived" if moved else "blocked")
            if moved and knowledge.ACTIVE is not None and observation.get("location")==s["location"] and tile_of(observation)==nxt:
                knowledge.ACTIVE.record_segment(s,corridor)
            if not moved:
                s = self.current()
                actual = tile_of(s)
                if actual not in corridor:
                    raise NavigationStop("Stopped: unexpected tile")
                if actual==nxt:
                    return "Stopped: waypoint centering incomplete"
                edge=(actual,corridor[corridor.index(actual)+1])
                blocked_edges.add(edge)
                if s.get("betaVersion"):
                    atlas.fail(s,knowledge.ACTIVE,*edge)
                    # One verified backstep gives recovery room and avoids staring
                    # at a wall. Never walk into an unknown or newly blocked cell.
                    prev=corridor[corridor.index(actual)-1] if corridor.index(actual)>0 else None
                    if prev is not None and Grid.parse(s).free(prev) and (actual,prev) not in blocked_edges:
                        if self.step(actual,prev):
                            audit.emit("navigation_recovery",self.current(),{"blocked":edge,"backstep":prev},action="walk",outcome="replanned")
                reroutes += 1
                print("Blocked; recalculating A* from actual position", flush=True)
        return "Stopped: step/replan limit reached"


def wait_for_arm(expected, driver):
    import autonomy_context as ac
    if ac.ACTIVE is not None:
        deadline=time.monotonic()+3
        while time.monotonic()<deadline:
            s=agent.read_state()
            if s is None:
                time.sleep(.05)
                continue
            s=ac.current(s,driver)
            if s.get("location")!=expected["location"] or tile_of(s)!=tile_of(expected) or s.get("saveKey")!=expected.get("saveKey"):
                raise ObservationInterrupted("Game state changed before autonomous phase")
            if agent.is_armed(s,expected["session"],0,location=expected["location"]):
                Grid.parse(s)
                return s
            time.sleep(.08)
        raise ObservationInterrupted("Observer movement lease unavailable")
    after = agent.unix_ms()
    print("Switch to game; stand still in a safe area. Press F9 then F8. F9 stops.", flush=True)
    deadline = time.monotonic() + 60
    while time.monotonic() < deadline:
        s = agent.read_state()
        if s and (s.get("session") != expected["session"] or s.get("location") != expected["location"]):
            raise NavigationStop("Location or save changed before authorization.")
        if (agent.is_armed(s, expected["session"], after, location=expected["location"])
                and driver.foreground()):
            if tile_of(s) != tile_of(expected):
                raise NavigationStop("Player moved since planning. Start again.")
            Grid.parse(s)
            return s
        time.sleep(0.1)
    raise NavigationStop("Not armed in time; no movement")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("mode", choices=["map", "go", "pilot"])
    parser.add_argument("--model", default=agent.MODEL)
    args = parser.parse_args()
    try:
        state, grid = wait_for_map()
        pos = tile_of(state)
        render_map(grid, pos)
        if args.mode == "map":
            return 0
        if args.mode == "go":
            parts = input("Enter target X Y (example 20 15): ").split()
            if len(parts) != 2:
                raise NavigationStop("Enter two whole numbers")
            goal = int(parts[0]), int(parts[1])
        else:
            choices = route_choices(grid, pos)
            if not choices:
                raise NavigationStop("No nearby reachable trial targets")
            print("Reachable candidates:", choices)
            goal = choose_with_model(state, choices, args.model)
            if goal is None:
                print("AI chose to stop; no movement.")
                return 0
        path = astar(grid, pos, goal)
        if not path or len(path)-1 > MAX_PATH:
            raise NavigationStop("Target blocked, unknown or too far. Select a nearby '.' tile.")
        print(f"Target: {goal}; route {len(path)-1} tiles")
        render_map(grid, pos, path)
        if goal == pos:
            print("Already at target; no movement.")
            return 0
        driver = agent.WindowsInput()
        armed = wait_for_arm(state, driver)
        outcome = Controller(driver, armed).go(goal)
        print(outcome)
        agent.log_event("navigate", outcome, state, f"Target {goal}")
        return 0
    except KeyboardInterrupt:
        print("\nStopped.")
        return 130
    except (NavigationStop, ValueError, OSError, RuntimeError, KeyError, TypeError) as exc:
        print("NAVIGATION:", exc)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
