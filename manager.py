"""Bounded daily farm manager. LLM chooses a policy; verified skills execute it."""
from __future__ import annotations
import argparse
import json
import time
import urllib.request
from dataclasses import dataclass
import agent
import audit
from navigation import (Grid, NavigationStop, astar, manhattan, tile_of, wait_for_arm)
from farming import (FarmController, FarmDriver, wait_farm, plots_from, item_at,
                     watering_can_any, find_tool, eligible, adjacent_path, show)

MAX_NEW = 6
MAX_ACTIONS = 24
ENERGY_RESERVE = 50
def energy_reserve(s):return 12 if s.get("dailyVersion")==1 else ENERGY_RESERVE
STOP_TIME = 1800
MAX_RUNTIME = 120
ZONE_RADIUS = 6


def as_minutes(clock):
    return (clock // 100) * 60 + clock % 100


def date_of(state):
    return state["year"], state["season"], state["day"]


def season_safe(seed, state):
    """Conservative: only known crops which fit the rest of this season."""
    info = seed.get("seedInfo") if seed else None
    if state.get("cognitiveVersion")==1 and seed and seed.get("id")=="(O)770" and (not isinstance(info,dict) or info.get("known") is not True):
        return state["season"].lower() in ("spring","summer","fall") and state["day"]<=14
    return bool(isinstance(info, dict) and info.get("known") is True
                and isinstance(info.get("baseDays"), int) and 0 < info["baseDays"] <= 28
                and state["season"].lower() in info.get("seasons", [])
                and state["day"] + info["baseDays"] <= 28)


def select_seed(state):
    """Use first safe crop seed in toolbar, announced before arm."""
    choices=[i for i in state.get("toolbar", []) if i and i["kind"] == "seed" and i["count"] > 0 and season_safe(i,state)]
    if state.get("cognitiveVersion")==1:choices.sort(key=lambda i:i.get("id")=="(O)770")
    return choices[0] if choices else None


def zones(plots, anchor):
    return {tile for tile in plots if manhattan(tile, anchor) <= ZONE_RADIUS}


def refill_choice(state, grid, plots, anchor):
    if not state.get("farm", {}).get("refillSupported"):
        return None
    can = watering_can_any(state)
    if can is None:
        return None
    start = tile_of(state)
    options = []
    for tile, p in plots.items():
        if p["kind"] != "water_source" or not state.get("betaVersion") and manhattan(tile, anchor) > 8:
            continue
        path = adjacent_path(grid, start, tile)
        if path and (state.get("betaVersion") or manhattan(path[-1], anchor) <= 8):
            options.append((len(path)-1, tile))
    return min(options)[1] if options else None


def choose_patch(state, grid, plots, zone, max_new):
    """Choose nearby reachable, adjacent cells (one connected patch where possible).
    No existing crop is altered; existing tilled plots are preferred.
    """
    start = tile_of(state)
    existing = {t for t in zone if plots[t]["kind"] == "crop" and not plots[t]["dead"]}
    candidates = {}
    for t in zone:
        p = plots[t]
        if t == start or p["kind"] not in ("diggable", "tilled"):
            continue
        if p["kind"] == "diggable" and not grid.free(t):
            continue
        path = adjacent_path(grid, start, t)
        if path:
            candidates[t] = len(path)-1
    selected = []
    while candidates and len(selected) < max_new:
        # First cell near crops / player, then keep a connected expansion.
        pool = [t for t in candidates if not selected or any(manhattan(t, a) == 1 for a in selected)]
        if not pool:
            break
        def rank(t):
            adjacent_existing = sum(manhattan(t, e) == 1 for e in existing)
            proximity = min((manhattan(t,e) for e in existing), default=manhattan(t,start))
            return (not bool(adjacent_existing), plots[t]["kind"] != "tilled",
                    proximity, candidates[t], t)
        t = min(pool,key=rank)
        selected.append(t)
        candidates.pop(t)
    return selected


def expansion_budget(state, grid, plots, zone, seed, anchor):
    """Conservative estimate; hard limits rechecked with actual state each action."""
    can = watering_can_any(state)
    if not seed or not can or not find_tool(state,"hoe") or not season_safe(seed,state):
        return 0
    rest = max(0, int((state.get("energy",0)-energy_reserve(state))//6))
    minutes = max(0, as_minutes(STOP_TIME)-as_minutes(state["time"]))
    time_budget = minutes//20
    dry = sum(eligible(plots[t],"water") for t in zone)
    if refill_choice(state,grid,plots,anchor) is not None:
        water_budget = MAX_NEW
    else:
        water_budget = max(0,can["water"]-dry)
    return max(0,min(MAX_NEW, seed["count"], rest, time_budget, water_budget))


def suggest_policy(state, seed, budget, crops, model=agent.MODEL, memory_hint=None):
    """One constrained local inference per run, then no LLM per action."""
    if budget <= 0:
        audit.emit("farm_policy",state,{"source":"rule","new_plots":0,"reason":"No safe expansion budget"})
        return 0, "No safe expansion budget; maintain existing crops."
    options = sorted(set([0, min(2,budget), budget] + ([min(6,budget)] if memory_hint is not None else [])))
    # The model selects only an allowed number; it cannot generate a tool command.
    schema = {"type":"object","properties":{
        "new_plots":{"type":"integer","enum":options},
        "reason":{"type":"string","maxLength":140}},
        "required":["new_plots","reason"],"additionalProperties":False}
    data = {"energy":state["energy"],"time":state["time"],"season":state["season"],
            "day":state["day"],"seed":seed["name"],"seed_count":seed["count"],
            "base_growth_days":seed["seedInfo"]["baseDays"],"nearby_existing":crops,
            "allowed_new_plots":options,"energy_reserve":ENERGY_RESERVE,"stop_time":STOP_TIME}
    if memory_hint is not None:
        data["past_run_hints"] = memory_hint
    payload={"model":model,"stream":False,"format":schema,"keep_alive":"15m",
        "options":{"temperature":.1,"num_ctx":2048,"num_predict":150},
        "messages":[{"role":"system","content":"Choose a bounded Stardew Valley outdoor farm session. "
                    "Existing ripe or dry crops always come first. When resources are comfortable, "
                    "choose the maximum allowed new plots to expand a small connected patch. "
                    "Choose fewer only with a concrete reason from the data. History is advisory; live state wins. Return short JSON only."},
                    {"role":"user","content":json.dumps(data)}]}
    start=time.monotonic()
    try:
        req=urllib.request.Request("http://127.0.0.1:11434/api/chat",
            data=json.dumps(payload).encode(),headers={"Content-Type":"application/json"})
        with urllib.request.build_opener(urllib.request.ProxyHandler({})).open(req,timeout=30) as reply:
            response=json.load(reply)
        answer=json.loads(response["message"]["content"])
        if (not isinstance(answer,dict) or set(answer)!={"new_plots","reason"}
                or type(answer["new_plots"]) is not int or answer["new_plots"] not in options
                or not isinstance(answer["reason"],str) or len(answer["reason"])>140):
            raise ValueError("invalid policy shape")
        print(f"Planner latency: {time.monotonic()-start:.2f}s")
        audit.emit("farm_policy",state,{"source":"ollama","context":data,"response":answer,"latency_s":round(time.monotonic()-start,3)},full=True)
        return answer["new_plots"],answer["reason"]
    except (OSError,ValueError,KeyError,TypeError) as e:
        audit.emit("farm_policy",state,{"source":"rule_fallback","context":data,"error":str(e),"new_plots":min(2,budget)},full=True)
        # Conservative deterministic fallback keeps the project usable offline.
        return min(2,budget),"Local model unavailable/invalid; rule fallback: at most two new plots."


@dataclass(frozen=True)
class Plan:
    anchor: tuple[int,int]
    area: frozenset
    new_tiles: tuple
    care: frozenset
    seed: dict | None
    date: tuple
    reason: str


def build_plan(state,grid,plots,maintain=False,model=agent.MODEL):
    anchor=tile_of(state)
    area=zones(plots,anchor)
    seed=None if maintain else select_seed(state)
    budget=0 if maintain else expansion_budget(state,grid,plots,area,seed,anchor)
    crops=sum(plots[t]["kind"]=="crop" for t in area)
    n,reason=suggest_policy(state,seed,budget,crops,model)
    patch=choose_patch(state,grid,plots,area,n) if n else []
    care={t for t in area if plots[t]["kind"]=="crop"} | set(patch)
    return Plan(anchor,frozenset(area),tuple(patch),frozenset(care),seed,date_of(state),reason)


@dataclass(frozen=True)
class Task:
    action: str
    target: tuple[int,int]
    seed: dict | None = None


def next_task(state,grid,plots,plan,planted,completed,refilled):
    """Return one action from live state; never invent new approved coordinates."""
    start=tile_of(state)
    if date_of(state)!=plan.date:
        return None,"Day/season changed"
    if state["time"]>=STOP_TIME:
        return None,"Daily stop time reached"
    if state["energy"]<energy_reserve(state)+3:
        return None,"Conserving energy"
    # Keep the approved area visible. No guesswork if movement left observation range.
    if manhattan(start,plan.anchor)>8:
        return None,"Outside approved farm area"
    # A cached local crop observation can omit an out-of-view tile. Do not assume it is empty.
    work=[]
    dry_exists=False
    ripe_exists=False
    can=watering_can_any(state)
    for t in plan.care:
        p=plots.get(t)
        for action,priority in (("harvest",0),("water",1)):
            if not eligible(p,action):
                continue
            if action=="water": dry_exists=True
            else: ripe_exists=True
            if (action,t) in completed:
                continue
            if action=="water" and (can is None or can["water"]<=0):
                continue
            if action=="harvest" and not (find_tool(state,"hoe") or find_tool(state,"watering_can")):
                continue
            path=adjacent_path(grid,start,t)
            if path:
                work.append((priority,len(path),t,action))
    if work:
        _,_,target,action=min(work)
        return Task(action,target),"maintain existing crop"
    if dry_exists and (can is None or can["water"]<=0):
        source=refill_choice(state,grid,plots,plan.anchor)
        if source is not None and can is not None and not refilled:
            return Task("refill",source),"watering can empty"
        return None,"Need water; no permitted reachable refill (or refill already tried)"
    if dry_exists or ripe_exists:
        return None,"Some existing crops still need care but are not safely reachable/workable"
    f=state.get("farm",{})
    center=(f.get("centerX",start[0]),f.get("centerY",start[1]))
    radius=f.get("radius",10)
    if any(max(abs(t[0]-center[0]),abs(t[1]-center[1]))>radius for t in plan.care):
        if start!=plan.anchor and astar(grid,start,plan.anchor):
            return Task("return",plan.anchor),"return to observe approved area"
        return None,"Some approved tiles are outside the current observation"
    if len(planted)>=len(plan.new_tiles):
        return None,"Approved planting budget complete"
    # Advance sequentially through the announced patch; care for each new plant before more planting.
    for t in plan.new_tiles:
        if t in planted:
            continue
        p=plots.get(t)
        if not p or p["kind"] not in ("diggable","tilled"):
            continue
        if not plan.seed:
            continue
        seed=item_at(state,plan.seed["slot"])
        if not seed or seed["id"]!=plan.seed["id"] or seed["count"]<=0 or not season_safe(seed,state):
            return None,"Approved seed stack unavailable or season unsafe"
        # Check water, time, and energy before starting a new tile.
        if state["energy"] < energy_reserve(state)+6 or as_minutes(STOP_TIME)-as_minutes(state["time"]) < 20:
            return None,"Not enough reserved energy/time for another complete plot"
        if can is None or can["water"]<=0:
            source=refill_choice(state,grid,plots,plan.anchor)
            if source is not None and can is not None and not refilled:
                return Task("refill",source),"refill before planting"
            return None,"No water for new crops"
        if p["kind"]=="diggable" and (not grid.free(t) or not find_tool(state,"hoe")):
            continue
        if not adjacent_path(grid,start,t):
            continue
        if p["kind"]=="diggable":
            if ("till",t) in completed:
                return None,"Tilled tile did not remain tilled; no blind repeat"
            return Task("till",t),"prepare approved tile"
        if ("plant",t) in completed:
            return None,"Planting already attempted; no blind repeat"
        return Task("plant",t,seed),"plant approved seed"
    return None,"No remaining safe approved work"


class DailyController(FarmController):
    def __init__(self,driver,armed,plan):
        super().__init__(driver,armed)
        self.deadline=time.monotonic()+MAX_RUNTIME
        self.daily_date=plan.date
        self.anchor=plan.anchor

    def _limit(self,s,allow_busy=False):
        if date_of(s)!=self.daily_date:
            raise NavigationStop("Day/season changed")
        if manhattan(tile_of(s),self.anchor)>9:
            raise NavigationStop("Left approved local work area")
        # The input guard prevents new late/low-energy actions; permit reading
        # completion of an action that was already accepted.
        if not allow_busy and (s["time"]>=STOP_TIME or s["energy"]<energy_reserve(s)):
            raise NavigationStop("Daily energy/time reserve reached")
        return s

    def current(self):
        return self._limit(super().current())

    def observe(self,allow_busy=False):
        return self._limit(super().observe(allow_busy),allow_busy)


def print_plan(plan,state,plots):
    print("\nDAILY FARM PLAN")
    print(f"Day: {state['season']} {state['day']}, time {state['time']}, energy {state['energy']}")
    print(f"Policy: {plan.reason}")
    print(f"Approved zone: within {ZONE_RADIUS} tiles of {plan.anchor}")
    print(f"Seed: {plan.seed['name'] if plan.seed else 'none (maintenance only)'}")
    print(f"Planting cap: {len(plan.new_tiles)} tiles:", list(plan.new_tiles))
    print(f"Existing crops: {sum(plots[t]['kind']=='crop' for t in plan.area)}")
    print(f"Limits: {MAX_ACTIONS} actions, {MAX_RUNTIME}s, energy >= {ENERGY_RESERVE}, before 18:00.")
    print("Priority: hand-harvest -> water existing -> refill if needed -> till/plant approved patch -> water new crop.")


def run(state,grid,plots,plan):
    print_plan(plan,state,plots)
    task,reason=next_task(state,grid,plots,plan,set(),set(),False)
    if task is None:
        print("No action:",reason)
        return
    print("First action:",task.action,task.target)
    print("F8 authorizes this bounded plan, including up to the stated seed count. F9 stops.")
    driver=FarmDriver()
    armed=wait_for_arm(state,driver)
    ctl=DailyController(driver,armed,plan)
    planted=set()
    completed=set()
    refilled=False
    counts={"till":0,"plant":0,"water":0,"harvest":0,"refill":0}
    end="Maximum work actions reached"
    try:
        for i in range(MAX_ACTIONS):
            live=ctl.observe()
            current_plots=plots_from(live)
            task,reason=next_task(live,Grid.parse(live),current_plots,plan,planted,completed,refilled)
            if task is None:
                end=reason
                break
            print(f"\n[{i+1}/{MAX_ACTIONS}] {task.action} {task.target} | {reason}",flush=True)
            if task.action=="return":
                outcome=ctl.go(task.target)
                if not outcome.startswith("arrived"):
                    raise NavigationStop(outcome)
                continue
            ctl.act(task.target,task.action,task.seed)
            counts[task.action]+=1
            completed.add((task.action,task.target))
            if task.action=="plant":
                planted.add(task.target)
            if task.action=="refill":
                refilled=True
    except (NavigationStop, OSError, ValueError, RuntimeError, KeyError, TypeError) as exc:
        end=str(exc)
    except KeyboardInterrupt:
        end="Keyboard interrupt"
    finally:
        print("\nDAILY SUMMARY",json.dumps(counts),flush=True)
        print("Stopped:",end,flush=True)
        print("Press F9 in game to disarm.")
        agent.log_event("daily_farm",end,state,json.dumps(counts))


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument("mode", choices=["auto","maintain","refill","preview"])
    parser.add_argument("--model",default=agent.MODEL)
    args=parser.parse_args()
    try:
        state,grid,plots=wait_farm()
        if state.get("bridgeVersion") not in (4,5,6,10):
            raise NavigationStop("Install bridge v0.4 before using daily farm menu")
        if args.mode=="refill":
            can=watering_can_any(state)
            target=refill_choice(state,grid,plots,tile_of(state))
            if not can or target is None:
                raise NavigationStop("No reachable verified refill source nearby; stand closer to pond and try again.")
            print("Current water:",can["water"],"Refill source:",target)
            driver=FarmDriver()
            armed=wait_for_arm(state,driver)
            # A separate refill test uses the proven farm controller and normal tool input.
            ctl=FarmController(driver,armed)
            ctl.act(target,"refill")
            print("Refill confirmed. F9 disarms.")
            return 0
        if state["time"]>=STOP_TIME or state["energy"]<energy_reserve(state)+3:
            print("Daily guard: too late or not enough energy.")
            return 0
        plan=build_plan(state,grid,plots,maintain=args.mode=="maintain",model=args.model)
        if args.mode=="preview":
            print_plan(plan,state,plots)
            print("Preview only; no control.")
            return 0
        run(state,grid,plots,plan)
        return 0
    except KeyboardInterrupt:
        print("Stopped.")
        return 130
    except (NavigationStop,ValueError,OSError,RuntimeError,TypeError,KeyError) as exc:
        print("MANAGER:",exc)
        return 1


if __name__=="__main__":
    raise SystemExit(main())
