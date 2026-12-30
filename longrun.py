"""V0.5: extended local farm session, persistent observations, bounded return."""
from __future__ import annotations
import argparse
import json
import sqlite3
import time

import agent
import audit
import manager as m
from farming import FarmController, FarmDriver, wait_farm, plots_from, find_tool, watering_can_any, eligible
from navigation import Grid, NavigationStop, astar, manhattan, tile_of, wait_for_arm, DIRECTIONS
from memory import Memory, save_key

MAX_NEW=12
MAX_ACTIONS=48
MAX_RUNTIME=240
WORK_RUNTIME=205
WORK_STOP=1730
RETURN_STOP=2000
RETURN_ENERGY=15
ZONE_LIMIT=9


def expansion_budget(state,grid,plots,zone,seed,anchor,hint):
    can=watering_can_any(state)
    if not seed or not can or not find_tool(state,"hoe") or not m.season_safe(seed,state):
        return 0
    dry=sum(eligible(plots[t],"water") for t in zone)
    ripe=sum(eligible(plots[t],"harvest") for t in zone)
    available_energy=max(0,int(state["energy"]-m.energy_reserve(state)-3-dry*3))
    minutes=max(0,m.as_minutes(WORK_STOP)-m.as_minutes(state["time"]))
    water=MAX_NEW if m.refill_choice(state,grid,plots,anchor) else max(0,can["water"]-dry)
    # Keep room for existing crops, and for three verified actions per new plot.
    action_budget=max(0,(MAX_ACTIONS-dry-ripe-1)//3)
    cap=min(MAX_NEW,seed["count"],available_energy//6,max(0,(minutes-20-dry*10-ripe*10)//20),water,action_budget)
    # A previous uncertain action is a signal to expand more conservatively,
    # not permission to ignore a live crop or replay a tool action.
    if hint.get("unconfirmed_today",0)>0:
        cap=min(cap,2)
    if state.get("cognitiveVersion")==1 and seed.get("id")=="(O)770":cap=min(cap,1)
    return max(0,cap)


def build_plan(state,grid,plots,hint,maintain=False,model=agent.MODEL):
    anchor=tile_of(state)
    area=m.zones(plots,anchor)
    seed=None if maintain else m.select_seed(state)
    budget=expansion_budget(state,grid,plots,area,seed,anchor,hint)
    crops=sum(plots[t]["kind"]=="crop" for t in area)
    n,reason=m.suggest_policy(state,seed,budget,crops,model,memory_hint=hint)
    n=max(0,min(budget,n))
    if hint.get("unconfirmed_today",0):
        reason+=" | History: expansion limited to 2 after an unconfirmed action."
    patch=m.choose_patch(state,grid,plots,area,n) if n else []
    care={t for t in area if plots[t]["kind"]=="crop"} | set(patch)
    return m.Plan(anchor,frozenset(area),tuple(patch),frozenset(care),seed,m.date_of(state),reason)


def work_task(state,grid,plots,plan,planted,completed,refilled):
    if state["time"]>=WORK_STOP:
        return None,"Work cutoff 17:30; reserve time to return"
    task,reason=m.next_task(state,grid,plots,plan,planted,completed,refilled)
    if task and task.action in ("till","plant"):
        if m.as_minutes(WORK_STOP)-m.as_minutes(state["time"])<20:
            return None,"Too late to start another new plot"
    return task,reason


def boundary_edges(anchor):
    # A* may detour; explicitly forbid crossing outside authorized work radius.
    ax,ay=anchor
    edges=set()
    for x in range(ax-ZONE_LIMIT,ax+ZONE_LIMIT+1):
        for y in range(ay-ZONE_LIMIT,ay+ZONE_LIMIT+1):
            if manhattan((x,y),anchor)!=ZONE_LIMIT: continue
            for dx,dy in DIRECTIONS:
                nxt=(x+dx,y+dy)
                if manhattan(nxt,anchor)>ZONE_LIMIT:
                    edges.add(((x,y),nxt))
    return edges


class LongController(FarmController):
    def __init__(self,driver,armed,plan):
        super().__init__(driver,armed)
        self.deadline=time.monotonic()+MAX_RUNTIME
        self.work_deadline=time.monotonic()+WORK_RUNTIME
        self.daily_date=plan.date
        self.anchor=plan.anchor
        self.key=save_key(armed)
        self.returning=False
        self.boundary=boundary_edges(plan.anchor)
    def _limit(self,s,allow_busy=False):
        if save_key(s)!=self.key or m.date_of(s)!=self.daily_date:
            raise NavigationStop("Save or game date changed")
        if manhattan(tile_of(s),self.anchor)>ZONE_LIMIT:
            raise NavigationStop("Left approved local zone")
        if not allow_busy:
            if self.returning:
                if s["time"]>=RETURN_STOP or s["energy"]<RETURN_ENERGY:
                    raise NavigationStop("Return time/energy safety limit")
            elif s["time"]>=m.STOP_TIME or s["energy"]<m.energy_reserve(s):
                raise NavigationStop("Work time/energy safety limit")
        return s
    def current(self):
        return self._limit(super().current())
    def observe(self,allow_busy=False):
        return self._limit(super().observe(allow_busy),allow_busy)
    def go(self,goal,initial_blocked_edges=()):
        if manhattan(goal,self.anchor)>ZONE_LIMIT:
            return "Stopped: goal outside local zone"
        return super().go(goal,self.boundary | set(initial_blocked_edges))
    def act(self,target,action,seed=None):
        if self.returning:
            raise NavigationStop("Tool actions are forbidden during return")
        return super().act(target,action,seed)


def print_plan(plan,state,plots,hint):
    print("\nEXTENDED FARM PLAN v0.5")
    print(f"Y{state['year']} {state['season']} {state['day']} | {state['time']} | energy {state['energy']}")
    print("Memory:",json.dumps(hint,ensure_ascii=False))
    print("Policy:",plan.reason)
    print("Return anchor:",plan.anchor,"(starting tile, NOT the bed)")
    print(f"Approved crop zone: {m.ZONE_RADIUS} tiles; maximum movement radius {ZONE_LIMIT}")
    print("Seed:",plan.seed["name"] if plan.seed else "none")
    print(f"Approved new plots ({len(plan.new_tiles)}):",list(plan.new_tiles))
    print("Existing crops:",sum(plots[t]["kind"]=="crop" for t in plan.area))
    print(f"Limits: {MAX_ACTIONS} actions, {MAX_RUNTIME}s total, energy reserve {m.ENERGY_RESERVE}, work cutoff 17:30.")
    print("Prioritize harvest and water; refill if needed; then approved planting. Return to starting tile if safe.")


def run(state,grid,plots,plan,mem,hint,mode):
    print_plan(plan,state,plots,hint)
    audit.emit("farm_plan",state,{"anchor":plan.anchor,"area":sorted(plan.area),"new_tiles":plan.new_tiles,"care":sorted(plan.care),
        "seed":plan.seed,"reason":plan.reason,"memory":hint},full=True,action="farm")
    task,reason=work_task(state,grid,plots,plan,set(),set(),False)
    if task is None:
        print("No work:",reason)
        return {"status":"no_work","reason":reason}
    print("First action:",task.action,task.target)
    print("Observer selected plan; no approval needed. F9 stops." if audit.ACTIVE else "F8 approves the listed plan and return. Keep Stardew foreground. F9 stops ALL input.")
    import autonomy_context as ac
    driver=ac.ACTIVE.driver if ac.ACTIVE is not None else FarmDriver()
    armed=wait_for_arm(state,driver)
    if save_key(armed)!=mem.key or m.date_of(armed)!=plan.date or tile_of(armed)!=plan.anchor:
        raise NavigationStop("Save, date or starting tile changed while awaiting approval; preview again.")
    ctl=LongController(driver,armed,plan)
    run_id=mem.start(armed,mode,plan.anchor)
    planted=set()
    completed=set()
    refilled=False
    counts=dict.fromkeys(("till","plant","water","harvest","refill"),0)
    end="Maximum work actions reached"
    ret="not attempted"
    status="complete"
    can_return=True
    pending=None
    before=armed
    try:
        for i in range(MAX_ACTIONS):
            # Recheck permission even when the action/time limit means return.
            live=ctl.observe()
            current_plots=plots_from(live)
            mem.observe(live,current_plots)
            if time.monotonic()>=ctl.work_deadline:
                end="Reserved final seconds for return"
                break
            task,reason=work_task(live,Grid.parse(live),current_plots,plan,planted,completed,refilled)
            if task is None:
                end=reason
                break
            print(f"\n[{i+1}/{MAX_ACTIONS}] {task.action} {task.target} | {reason}",flush=True)
            if task.action=="return":
                outcome=ctl.go(task.target)
                if not outcome.startswith("arrived"):
                    raise NavigationStop(outcome)
                continue
            pending=task
            before=live
            audit.emit("action_before",live,{"target":task.target,"seed":task.seed,"reason":reason},full=True,action=task.action)
            ctl.act(task.target,task.action,task.seed)
            pending=None
            counts[task.action]+=1
            completed.add((task.action,task.target))
            if task.action=="plant":
                planted.add(task.target)
            if task.action=="refill":
                refilled=True
            # act() has already verified the actual result with SMAPI.
            mem.action(run_id,before,task,"confirmed")
            audit.emit("action_after",agent.read_state() or before,{"target":task.target},full=True,action=task.action,outcome="confirmed")
        if can_return and audit.ACTIVE:
            ret="not required in autonomous mode"
            live=ctl.observe()
            mem.observe(live,plots_from(live))
        elif can_return:
            ctl.returning=True
            print("\nRETURN TO START:",plan.anchor,flush=True)
            live=ctl.observe()
            mem.observe(live,plots_from(live))
            if tile_of(live)==plan.anchor:
                ret="arrived (already at anchor)"
            else:
                ret=ctl.go(plan.anchor)
            if not ret.startswith("arrived"):
                status="return incomplete"
            else:
                live=ctl.observe()
                mem.observe(live,plots_from(live))
    except (NavigationStop,OSError,ValueError,RuntimeError,KeyError,TypeError,sqlite3.Error,KeyboardInterrupt) as exc:
        # Never auto-return after cancellation, blocked movement, uncertain tool
        # result, stale state, focus loss or F9. No further input of any kind.
        status="stopped"
        end=str(exc) or "Keyboard interrupt"
        if pending is not None:
            audit.emit("action_after",agent.read_state() or before,{"target":pending.target,"reason":end},full=True,action=pending.action,outcome="unconfirmed")
            try: mem.action(run_id,before,pending,"unconfirmed",end)
            except sqlite3.Error: pass
        if ctl.returning:
            ret="stopped during return"
        else:
            ret="skipped (safety stop)"
    finally:
        print("\nEXTENDED SUMMARY",json.dumps(counts),flush=True)
        print("Stopped:",end,flush=True)
        print("Return:",ret,flush=True)
        try:
            mem.finish(run_id,status,counts,end,ret)
            print("Memory saved locally.",flush=True)
        except sqlite3.Error as exc:
            print("Memory write failed:",exc,flush=True)
        print("Press F9 in game to disarm.",flush=True)
    return {"status":status,"reason":end,"return":ret,"counts":counts}


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument("mode",choices=["auto","maintain","memory","preview"])
    parser.add_argument("--model",default=agent.MODEL)
    args=parser.parse_args()
    try:
        state,grid,plots=wait_farm()
        if state.get("bridgeVersion") not in (5,6,10):
            raise NavigationStop("Install and launch bridge v0.5 first.")
        with Memory(state) as mem:
            mem.observe(state,plots)
            if args.mode=="memory":
                mem.report(state)
                return 0
            if state["time"]>=WORK_STOP or state["energy"]<m.energy_reserve(state)+3:
                print("Too late or too little energy for work. No input.")
                return 0
            hint=mem.summary(state)
            plan=build_plan(state,grid,plots,hint,args.mode=="maintain",args.model)
            if args.mode=="preview":
                print_plan(plan,state,plots,hint)
                print("Preview only; no control.")
            else:
                run(state,grid,plots,plan,mem,hint,args.mode)
        return 0
    except (NavigationStop,OSError,ValueError,RuntimeError,KeyError,TypeError,sqlite3.Error) as exc:
        print("EXTENDED:",exc)
        return 1
    except KeyboardInterrupt:
        print("Stopped.")
        return 130

if __name__=="__main__":
    raise SystemExit(main())
