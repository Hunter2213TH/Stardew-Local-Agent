"""Local, guarded farm tasks. Uses ordinary game inputs, not direct crop edits."""
from __future__ import annotations
import argparse
import ctypes
import json
import math
import os
import time
import uuid
from pathlib import Path

import agent
import audit
from navigation import (Controller, Grid, NavigationStop, astar, manhattan,
                        tile_of, wait_for_arm, STATE_MAX_AGE)

REQUEST = agent.DATA_DIR / "farm_action.json"
HOTKEYS = tuple(range(0x02, 0x0E))
FARM_LIMIT = 4
MIN_ENERGY = 15


def plots_from(state, now=None):
    now = agent.unix_ms() if now is None else now
    f = state.get("farm")
    if (state.get("bridgeVersion") not in (3, 4, 5, 6, 10) or not isinstance(f, dict)
            or not f.get("available") or f.get("location") != state.get("location")
            or state.get("location") != "Farm"):
        raise NavigationStop("Farm data unavailable. Stand outside on the Farm using bridge v0.3. "
                             + str(state.get("farmError") or ""))
    if not -500 <= now - f["sampledAt"] <= 1100:
        raise NavigationStop("Farm observation is stale.")
    return {(p["x"], p["y"]): p for p in f["plots"]}


def item_at(state, slot):
    bar = state.get("toolbar", [])
    return bar[slot] if 0 <= slot < len(bar) else None


def find_tool(state, kind):
    return next((i for i in state["toolbar"] if i and i["kind"] == kind
                 and (kind != "watering_can" or i["water"] > 0)), None)


def watering_can_any(state):
    return next((i for i in state.get("toolbar", []) if i and i["kind"] == "watering_can"), None)


def eligible(plot, action):
    if not plot:
        return False
    kind = plot.get("kind")
    if action == "refill":
        return kind == "water_source"
    if action == "till":
        return kind == "diggable"
    if action == "plant":
        return kind == "tilled"
    if action == "water":
        return kind == "crop" and not plot["dead"] and not plot["watered"] and not plot["ready"]
    if action == "harvest":
        return kind == "crop" and not plot["dead"] and plot["ready"] and plot["harvest"] == "Grab"
    return False


def confirmed(action, plot, before_count, after_count, before_water=None, after_water=None):
    if action == "refill":
        return (before_water is not None and after_water is not None
                and after_water > before_water)
    if action == "till":
        return bool(plot and plot["kind"] == "tilled")
    if action == "plant":
        return bool(plot and plot["kind"] == "crop" and after_count < before_count)
    if action == "water":
        return bool(plot and plot["kind"] == "crop" and plot["watered"])
    if action == "harvest":
        return bool(plot and (plot["kind"] == "tilled"
                    or (plot["kind"] == "crop" and not plot["ready"] and not plot["dead"])))
    return False


def adjacent_path(grid, start, target, blocked_edges=()):
    paths = []
    for dx, dy in ((0, 1), (1, 0), (0, -1), (-1, 0)):
        stand = target[0]+dx, target[1]+dy
        if (stand != start and not grid.free(stand)):
            continue
        path = astar(grid, start, stand, blocked_edges)
        if path and len(path) <= 13:
            # Never step on the exact target crop just to reach the stand tile.
            if target in path[1:]:
                forbidden = {(n, target) for n in ((target[0]+1,target[1]),(target[0]-1,target[1]),
                    (target[0],target[1]+1),(target[0],target[1]-1))}
                path = astar(grid, start, stand, forbidden|set(blocked_edges))
            if path and len(path) <= 13:
                paths.append(path)
    return min(paths, key=len) if paths else None


def task_candidates(state, grid, plots):
    """Only water live dry immature crops and hand-harvest ripe ones."""
    start = tile_of(state)
    tasks = []
    for target, p in plots.items():
        for action, priority in (("harvest", 0), ("water", 1)):
            if not eligible(p, action):
                continue
            if action == "water" and not find_tool(state, "watering_can"):
                continue
            if action == "harvest" and not (find_tool(state, "hoe") or find_tool(state, "watering_can")):
                continue
            path = adjacent_path(grid, start, target)
            if path:
                tasks.append((priority, len(path)-1, target, action))
    return sorted(tasks)


def show(state, grid, plots):
    start = tile_of(state)
    print(f"Farm | current X Y: {start[0]} {start[1]} | energy {state['energy']}")
    print("      "+ "".join(str((grid.x+i)//10%10) for i in range(len(grid.rows[0]))))
    print("      "+ "".join(str((grid.x+i)%10) for i in range(len(grid.rows[0]))))
    for j, row in enumerate(grid.rows):
        line = []
        for i, cell in enumerate(row):
            t = grid.x+i, grid.y+j
            p = plots.get(t)
            symbol = cell
            if p:
                symbol = {"diggable":"d", "tilled":"T", "water_source":"~", "crop":"W" if p.get("watered") else "C"}[p["kind"]]
                if p.get("ready"):
                    symbol = "H"
                if p.get("dead"):
                    symbol = "!"
                if cell == "#" and p["kind"] == "diggable":
                    symbol = "#"
            line.append("@" if t == start else symbol)
        print(f"{grid.y+j:4d}  {''.join(line)}")
    print("@ player | d diggable | T tilled | C dry crop | W watered | H harvest ready | ! dead | ~ refill source")
    print("Refill API:", "available" if state.get("farm",{}).get("refillSupported") else "unavailable")
    print("Toolbar (1-12):")
    for i in state["toolbar"]:
        if i:
            print(f"  {i['slot']+1}: {i['name']} x{i['count']} [{i['kind']}]" +
                  (f" water={i['water']}" if i['kind']=="watering_can" else ""))
            if i["kind"]=="seed":
                info=i.get("seedInfo") or {}
                print("       crop data:", info if info.get("known") else "unknown (not selected by daily auto-plant)")
    print("Nearby planted crops:")
    for t, p in sorted(plots.items()):
        if p["kind"] == "crop":
            print(f"  {t}: {p['crop']} | watered={p['watered']} ready={p['ready']} harvest={p['harvest']} dead={p['dead']}")


class FarmDriver(agent.WindowsInput):
    """Windows input with a cursor target calibrated from SMAPI observations."""
    def __init__(self):
        super().__init__()
        from ctypes import wintypes as w
        self.w = w
        self.user32.GetClientRect.argtypes = [w.HWND, ctypes.POINTER(w.RECT)]
        self.user32.GetClientRect.restype = w.BOOL
        self.user32.ClientToScreen.argtypes = [w.HWND, ctypes.POINTER(w.POINT)]
        self.user32.ClientToScreen.restype = w.BOOL
        self.user32.SetCursorPos.argtypes = [ctypes.c_int, ctypes.c_int]
        self.user32.SetCursorPos.restype = w.BOOL

    def client_rect(self):
        if not self.foreground():
            raise NavigationStop("Farm input requires Stardew in foreground")
        hwnd = self.user32.GetForegroundWindow()
        rect, origin = self.w.RECT(), self.w.POINT(0, 0)
        if not self.user32.GetClientRect(hwnd, ctypes.byref(rect)) or not self.user32.ClientToScreen(hwnd, ctypes.byref(origin)):
            raise NavigationStop("Cannot read game window")
        return origin.x, origin.y, rect.right, rect.bottom

    def move_mouse(self, x, y):
        ox, oy, w, h = self.client_rect()
        if not (ox+8 <= x < ox+w-8 and oy+8 <= y < oy+h-8):
            raise NavigationStop("Cursor target is outside game client")
        if not self.user32.SetCursorPos(int(x), int(y)):
            raise NavigationStop("Cannot aim game cursor")


class FarmController(Controller):
    def observe(self, allow_busy=False):
        if time.monotonic() >= self.deadline:
            raise NavigationStop("Farm trial time limit")
        s = agent.read_state()
        if s and s.get("reflexVersion") and s.get("session")==self.session and s.get("location")==self.location and self.driver.foreground() and not allow_busy:
            import autonomy_context as ac,reflex
            ac.current(s,self.driver)
            reflex.checkpoint(s)
        if (not s or s.get("bridgeVersion") not in (3, 4, 5, 6, 10) or s.get("session") != self.session
                or s.get("location") != self.location or s.get("armedSince") != self.arm
                or s.get("armedUntil", 0) <= agent.unix_ms() or not self.driver.foreground()
                or agent.unix_ms()-s["publishedAt"] > STATE_MAX_AGE*1000
                or not (s.get("ready") or (allow_busy and s.get("farmBusy")))
                or s.get("health", 0) <= 0):
            raise NavigationStop("Farm stopped: permission, focus, menu, location or stale state")
        if not getattr(self,"refill_only",False) and s.get("energy", 0) < (12 if s.get("dailyVersion")==1 else MIN_ENERGY):
            raise NavigationStop("Farm stopped: conserving energy")
        import autonomy_context as ac
        ac.current(s,self.driver)
        plots_from(s)
        return s

    def stand_near(self, target):
        s = self.observe()
        path = adjacent_path(Grid.parse(s), tile_of(s), target)
        if s.get("navigationVersion",0)>=2:
            result=self.go_adjacent(target)
            if not result.startswith("arrived"):raise NavigationStop(result)
        elif not path:
            raise NavigationStop("No reachable adjacent standing tile")
        elif len(path) > 1:
            print("Walk to stand beside crop:", path[-1], flush=True)
            forbidden = {(n, target) for n in ((target[0]+1,target[1]),(target[0]-1,target[1]),
                                              (target[0],target[1]+1),(target[0],target[1]-1))}
            result = self.go(path[-1], forbidden)
            if not result.startswith("arrived"):
                raise NavigationStop(result)
        s = self.observe()
        if manhattan(tile_of(s), target) != 1:
            raise NavigationStop("Not beside target")
        # Center player for reliable adjacent cursor targeting.
        if not self.step(tile_of(s), tile_of(s)):
            raise NavigationStop("Could not center beside target")

    def select(self, item):
        s = self.observe()
        slot = item["slot"]
        if slot < 0 or slot >= 12:
            raise NavigationStop("Move tool into first 12 toolbar slots")
        if s.get("decisionVersion") == 1:
            import autonomy_context as ac
            if ac.ACTIVE is not None:
                if s["selectedSlot"] != slot:
                    from toolbar_policy import select
                    return select(self, s, item)
                if not item_at(s, slot) or item_at(s, slot)["id"] != item["id"]:
                    raise NavigationStop("Toolbar selection did not match")
                return
        if s["selectedSlot"] != slot:
            scan = HOTKEYS[slot]
            try:
                self.driver.send(scan)
                time.sleep(.055)
            finally:
                self.driver.send(scan, release=True)
            until = time.monotonic()+.85
            while time.monotonic() < until:
                s = self.observe()
                if s["selectedSlot"] == slot:
                    break
                time.sleep(.05)
        if s.get("missionVersion") and s["selectedSlot"]!=slot and item_at(s,slot) and item_at(s,slot)["id"]==item["id"]:
            # Retry only selection, not use/shipping. Verify exact current slot.
            try:
                self.driver.send(HOTKEYS[slot])
                time.sleep(.07)
            finally:self.driver.send(HOTKEYS[slot],release=True)
            until=time.monotonic()+1
            while time.monotonic()<until:
                s=self.observe()
                if s["selectedSlot"]==slot:break
                time.sleep(.05)
        if s["selectedSlot"] != slot or not item_at(s, slot) or item_at(s,slot)["id"] != item["id"]:
            raise NavigationStop("Toolbar selection did not match")

    def aim(self, target):
        ox, oy, w, h = self.driver.client_rect()
        if min(w,h) < 300:
            raise NavigationStop("Game window too small for cursor calibration")
        a = (ox+w//2-55, oy+h//2-55)
        b = (a[0]+110, a[1]+110)
        observations = []
        for screen in (a,b):
            self.observe()
            self.driver.move_mouse(*screen)
            time.sleep(.14)
            s = self.observe()
            observations.append((s["cursor"]["x"],s["cursor"]["y"]))
        scale = ((observations[1][0]-observations[0][0])/110,
                 (observations[1][1]-observations[0][1])/110)
        if not all(.25 <= f <= 4 for f in scale):
            raise NavigationStop(f"Cursor calibration failed: {scale}")
        world = target[0]*64+32,target[1]*64+32
        screen = tuple(round(b[i]+(world[i]-observations[1][i])/scale[i]) for i in (0,1))
        for _ in range(3):
            self.observe()
            self.driver.move_mouse(*screen)
            time.sleep(.14)
            s = self.observe()
            c = s["cursor"]
            if (c["tileX"],c["tileY"]) == target and (c["grabX"],c["grabY"]) == target:
                return
            screen = tuple(round(screen[i]+(world[i]-c[("x","y")[i]])/scale[i]) for i in (0,1))
        raise NavigationStop("Cursor tile and grab tile did not match; no action")

    def act(self, target, action, seed=None):
        self.stand_near(target)
        s = self.observe()
        before = plots_from(s).get(target)
        if not eligible(before,action):
            raise NavigationStop(f"Tile no longer eligible for {action}")
        if action=="till":
            item = find_tool(s,"hoe")
        elif action=="water":
            item = find_tool(s,"watering_can")
        elif action=="refill":
            item = watering_can_any(s)
        elif action=="harvest":
            item = find_tool(s,"hoe") or find_tool(s,"watering_can")
        else:
            item = item_at(s, seed["slot"]) if seed else None
            if not item or item["id"] != seed["id"] or item["kind"]!="seed" or item["count"] <= 0:
                raise NavigationStop("Approved seed stack is no longer available")
        if not item:
            raise NavigationStop(f"Required toolbar item unavailable for {action}")
        self.select(item)
        self.aim(target)
        s = self.observe()
        c = s["cursor"]
        if ((c["tileX"],c["tileY"]) != target or (c["grabX"],c["grabY"]) != target
            or not eligible(plots_from(s).get(target), action)):
            raise NavigationStop("Target changed before action")
        slot = item["slot"]
        before_item = item_at(s,slot)
        count = before_item["count"]
        before_water = before_item.get("water", -1)
        ident = uuid.uuid4().hex
        payload = {"id":ident,"session":self.session,"arm":self.arm,"action":action,
                   "x":target[0],"y":target[1],"slot":slot,"itemId":item["id"],
                   "expiresAt":agent.unix_ms()+1800}
        if hasattr(self,"daily_date"):
            payload.update({"daily":True,"year":self.daily_date[0],
                "season":self.daily_date[1],"day":self.daily_date[2]})
        audit.emit("native_input_before",s,payload,full=True,action=action)
        agent.write_request(REQUEST,payload)
        scan = 0x2D if action == "harvest" else 0x2E   # X or C
        print(f"{action} {target} using {item['name']}",flush=True)
        try:
            self.observe()
            try:
                self.driver.send(scan)
                time.sleep(.040)
            finally:
                self.driver.send(scan,release=True)
            until = time.monotonic()+2.85
            accepted = False
            while time.monotonic() < until:
                s = self.observe(allow_busy=True)
                ack = s.get("lastAction") or {}
                if ack.get("id") == ident:
                    if not ack.get("accepted"):
                        raise NavigationStop("SMAPI refused action: "+str(ack.get("reason")))
                    accepted = True
                after = plots_from(s).get(target)
                after_item = item_at(s,slot)
                after_count = after_item["count"] if after_item and after_item["id"]==item["id"] else 0
                after_water = after_item.get("water") if after_item and after_item["id"]==item["id"] else None
                if accepted and s.get("ready") and confirmed(action,after,count,after_count,before_water,after_water):
                    print(f"CONFIRMED {action} X={target[0]} Y={target[1]}",flush=True)
                    agent.log_event(action,"confirmed",s,str(target))
                    audit.emit("native_input_after",s,{"request_id":ident,"target":target,"action":action},full=True,action=action,outcome="confirmed")
                    return
                time.sleep(.06)
            raise NavigationStop(("Action accepted but result not confirmed" if accepted else "No matching SMAPI authorization")
                                 +"; no blind retry")
        finally:
            try:
                REQUEST.unlink(missing_ok=True)
            except OSError:
                pass


def wait_farm():
    end = time.monotonic()+60
    print("Waiting for Farm (outside house), bridge v0.3...",flush=True)
    issue="No ready farm"
    while time.monotonic()<end:
        s=agent.read_state()
        if s and s.get("ready"):
            try:
                return s,Grid.parse(s),plots_from(s)
            except NavigationStop as e:
                issue=str(e)
        time.sleep(.15)
    raise NavigationStop(issue)


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument("mode",choices=["inspect","prepare","tend","water"])
    args=parser.parse_args()
    try:
        s,g,p=wait_farm()
        show(s,g,p)
        if args.mode=="inspect":
            return 0
        seed=None
        if args.mode in ("prepare","water"):
            values=input("Target X Y: ").split()
            if len(values)!=2:
                raise NavigationStop("Enter two whole numbers")
            target=int(values[0]),int(values[1])
            plot=p.get(target)
            if not adjacent_path(g,tile_of(s),target):
                raise NavigationStop("No safe adjacent standing tile")
            if args.mode=="water":
                if not eligible(plot,"water") or not find_tool(s,"watering_can"):
                    raise NavigationStop("Choose a dry growing crop and filled watering can")
                plan=["water"]
            else:
                if not plot or plot["kind"] not in ("diggable","tilled") or (plot["kind"]=="diggable" and not g.free(target)):
                    raise NavigationStop("Choose a verified d or T tile")
                seed=item_at(s,int(input("Seed toolbar number 1-12 (one seed will be consumed): "))-1)
                if not seed or seed["kind"]!="seed" or seed["count"]<=0:
                    raise NavigationStop("Not a recognized crop seed")
                plan=(["till"] if plot["kind"]=="diggable" else [])+["plant","water"]
                if not find_tool(s,"watering_can") or ("till" in plan and not find_tool(s,"hoe")):
                    raise NavigationStop("Hoe or filled watering can unavailable")
            print(f"Approved tile {target}, actions {plan}; seed {seed['name'] if seed else 'none'}")
        else:
            candidates=task_candidates(s,g,p)
            if not candidates:
                print("No nearby accessible dry growing or hand-harvestable crops.")
                return 0
            print("Up to four nearby tasks; harvest before water:", candidates[:FARM_LIMIT])
        driver=FarmDriver()
        armed=wait_for_arm(s,driver)
        controller=FarmController(driver,armed)
        if args.mode!="tend":
            for action in plan:
                live=controller.observe()
                if action=="water" and plots_from(live).get(target,{}).get("watered"):
                    print("Already watered; no action.")
                    continue
                controller.act(target,action,seed)
        else:
            done=set()
            for _ in range(FARM_LIMIT):
                live=controller.observe()
                tasks=task_candidates(live,Grid.parse(live),plots_from(live))
                candidate=next((t for t in tasks if (t[2],t[3]) not in done),None)
                if not candidate:
                    break
                _,_,target,action=candidate
                controller.act(target,action)
                done.add((target,action))
        print("Farm trial completed. Press F9 in game to disarm.")
        return 0
    except KeyboardInterrupt:
        print("Stopped.")
        return 130
    except (NavigationStop,ValueError,OSError,RuntimeError,KeyError,TypeError) as e:
        print("FARM:",e)
        return 1


if __name__=="__main__":
    raise SystemExit(main())
