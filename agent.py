"""Windows starter: observe, reason locally, and execute one bounded movement."""
from __future__ import annotations

import argparse
import ctypes
import json
import hashlib
import threading
import math
import os
from pathlib import Path
import sqlite3
from contextlib import closing
import sys
import time
import urllib.request
from dataclasses import dataclass

MODEL = "qwen2.5:7b-instruct"
MOVES = {"up": (0x11, 0, -1), "down": (0x1F, 0, 1),
         "left": (0x1E, -1, 0), "right": (0x20, 1, 0)}
DATA_DIR = Path(os.environ.get("LOCALAPPDATA", Path.home())) / "StardewLocalAgent"
STATE_PATH = DATA_DIR / "state.json"
MAX_STATE_AGE = 1.5
_STATE_LOCK=threading.Lock()
_LAST_PUBLICATION=-1
SAMPLE = {"schema": 1, "ready": True, "location": "Farm", "tileX": 20,
          "tileY": 15, "season": "spring", "day": 1, "year": 1,
          "time": 600, "energy": 270, "health": 100, "money": 500,
          "inventory": [{"name": "Parsnip Seeds", "count": 15}]}
SCHEMA = {
    "type": "object",
    "properties": {
        "action": {"type": "string", "enum": [*MOVES, "stop"]},
        "goal": {"type": "string", "maxLength": 100},
        "reason": {"type": "string", "maxLength": 150}
    },
    "required": ["action", "goal", "reason"],
    "additionalProperties": False
}


def unix_ms():
    return time.time_ns() // 1_000_000


def _read_snapshot(path):
    # On Windows, allow the mod's atomic rename even while we read.
    if os.name != "nt":
        return path.read_text(encoding="utf-8-sig")
    import msvcrt
    from ctypes import wintypes as w
    kernel = ctypes.WinDLL("kernel32", use_last_error=True)
    create = kernel.CreateFileW
    create.argtypes = [w.LPCWSTR, w.DWORD, w.DWORD, ctypes.c_void_p, w.DWORD, w.DWORD, w.HANDLE]
    create.restype = w.HANDLE
    kernel.CloseHandle.argtypes = [w.HANDLE]
    handle = create(str(path), 0x80000000, 0x7, None, 3, 0x80, None)
    if handle == ctypes.c_void_p(-1).value or handle is None:
        raise OSError(ctypes.get_last_error(), "Could not open state")
    try:
        fd = msvcrt.open_osfhandle(handle, os.O_RDONLY)
    except Exception:
        kernel.CloseHandle(handle)
        raise
    with os.fdopen(fd, "r", encoding="utf-8-sig") as f:
        return f.read()


def _decode_state(raw, framed=False):
    if framed:
        header, sep, payload=raw.partition("\n")
        if not sep or not header.startswith("SLA3 ") or len(header)!=69:
            raise ValueError("Incomplete shared state")
        if hashlib.sha256(payload.encode("utf-8")).hexdigest()!=header[5:].lower():
            raise ValueError("Shared state checksum mismatch")
        raw=payload
    state=json.loads(raw)
    if not isinstance(state,dict) or state.get("schema")!=1 or type(state.get("publishedAt")) is not int:
        raise ValueError("Invalid state schema")
    if framed and state.get("transportVersion")!=3:
        raise ValueError("Invalid shared state version")
    return state


def latest_snapshot(path=None, *, now=None, allow_stale=False):
    """Select the newest valid complete snapshot, not an in-progress write.
    Legacy explicit paths remain supported for manual tools/diagnostics.
    """
    path=STATE_PATH if path is None else Path(path)
    stamp=unix_ms() if now is None else now
    paths=[(path.with_name("state.0.sla"),True),(path.with_name("state.1.sla"),True),(path,False)]
    valid=[]
    for candidate,framed in paths:
        try:
            state=_decode_state(_read_snapshot(candidate),framed)
            age=(stamp-state["publishedAt"])/1000
            if age>=-.5 and (allow_stale or age<=MAX_STATE_AGE):
                valid.append(state)
        except (OSError,ValueError,KeyError,TypeError,UnicodeError):
            continue
    return max(valid,key=lambda q:(q["publishedAt"],q.get("transportVersion",0)),default=None)


def read_state(path=None, *, now=None):
    global _LAST_PUBLICATION
    if path is not None:return latest_snapshot(path,now=now)
    # A read may span a rotating state buffer update. Serialize concurrent
    # AI/heartbeat reads so an older read cannot finish after a newer one.
    with _STATE_LOCK:
        # Explicit historical-time tests and non-Windows use unchanged file path.
        from state_bus import BUS
        state=BUS.snapshot(unix_ms()) if now is None and os.name=="nt" else None
        if state is None:
            state=latest_snapshot(now=now)
            if state and now is None:BUS.bootstrap(state)
        if state is None or state["publishedAt"]<_LAST_PUBLICATION:return None
        _LAST_PUBLICATION=state["publishedAt"]
        return state


def write_request(path,payload):
    """Commit an atomic request, retry only filesystem sharing failures.
    One request identity, no retry after a successful replacement.
    """
    import uuid
    path=Path(path)
    path.parent.mkdir(parents=True,exist_ok=True)
    tmp=path.with_name(path.name+"."+uuid.uuid4().hex+".tmp")
    try:
        tmp.write_text(json.dumps(payload,ensure_ascii=False),encoding="utf-8")
        for i in range(5):
            try:
                os.replace(tmp,path)
                return
            except PermissionError:
                if i==4:raise
                time.sleep(.015*(i+1))
    finally:
        try:tmp.unlink(missing_ok=True)
        except OSError:pass


def is_armed(state, session, after_ms, *, now=None, location=None):
    """Permission comes only from the mod, not from the model."""
    try:
        timestamp = unix_ms() if now is None else now
        return bool(
            state and state.get("ready") is True and state["session"] == session
            and state["armedSince"] >= after_ms and state["armedUntil"] > timestamp
            and (location is None or state["location"] == location)
            and all(isinstance(state[k], (int, float)) and math.isfinite(state[k])
                    for k in ("x", "y"))
        )
    except (KeyError, TypeError, ValueError):
        return False


def log_event(action, outcome, state=None, detail=""):
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    import audit
    with closing(sqlite3.connect(audit.memory_db(DATA_DIR / "memory.sqlite3"))) as db, db:
        db.execute("""CREATE TABLE IF NOT EXISTS events (
            timestamp_ms INTEGER, action TEXT, outcome TEXT,
            location TEXT, day INTEGER, time INTEGER, detail TEXT
        )""")
        db.execute("INSERT INTO events VALUES (?, ?, ?, ?, ?, ?, ?)",
                   (unix_ms(), action, outcome, (state or {}).get("location"),
                    (state or {}).get("day"), (state or {}).get("time"), str(detail)[:500]))


def validate_plan(value):
    if not isinstance(value, dict) or set(value) != {"action", "goal", "reason"}:
        raise ValueError("Model response has unexpected fields.")
    if not isinstance(value["action"], str) or value["action"] not in (*MOVES, "stop"):
        raise ValueError("Model action is not allowed.")
    if not isinstance(value["goal"], str) or not isinstance(value["reason"], str):
        raise ValueError("Model text fields are invalid.")
    if len(value["goal"]) > 100 or len(value["reason"]) > 150:
        raise ValueError("Model text exceeds limits.")
    return value


def ask_model(state, model=MODEL):
    fields = ("location", "tileX", "tileY", "season", "day", "year",
              "time", "energy", "health", "money", "inventory")
    observation = {k: state.get(k) for k in fields}
    payload = {
        "model": model, "stream": False, "format": SCHEMA, "keep_alive": "15m",
        "options": {"temperature": 0.1, "num_ctx": 2048, "num_predict": 160},
        "messages": [
            {"role": "system", "content":
             "You are a Stardew Valley local agent. This is a movement test, not a full player. "
             "Choose ONE cardinal move up/down/left/right for a one-tile exploration trial, "
             "or stop if health or energy is low. No terrain map is provided, so never claim "
             "the path is clear. Do not invent inventory or map objects. Return short JSON only."},
            {"role": "user", "content": json.dumps(observation, ensure_ascii=False)}
        ]
    }
    request = urllib.request.Request("http://127.0.0.1:11434/api/chat",
                                     data=json.dumps(payload).encode(),
                                     headers={"Content-Type": "application/json"})
    started = time.monotonic()
    # Disable proxy forwarding: inference must stay on this PC.
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    with opener.open(request, timeout=120) as response:
        result = json.load(response)
    plan = validate_plan(json.loads(result["message"]["content"]))
    print("Planner latency: %.2fs" % (time.monotonic() - started))
    if result.get("eval_duration", 0):
        print("Generation: %.1f tokens/s" %
              (result.get("eval_count", 0) / (result["eval_duration"] / 1e9)))
    return plan


class WindowsInput:
    """Only send WASD scan codes, only when the foreground process is Stardew."""
    def __init__(self):
        if os.name != "nt":
            raise RuntimeError("Movement is supported on Windows only.")
        from ctypes import wintypes as w
        self.user32 = ctypes.WinDLL("user32", use_last_error=True)
        self.kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
        self.user32.GetForegroundWindow.argtypes = []
        self.user32.GetForegroundWindow.restype = w.HWND
        self._verified_window = None
        self._focus_local = threading.local()
        self.user32.GetWindowThreadProcessId.argtypes = [w.HWND, ctypes.POINTER(w.DWORD)]
        self.user32.GetWindowThreadProcessId.restype = w.DWORD
        self.kernel32.OpenProcess.argtypes = [w.DWORD, w.BOOL, w.DWORD]
        self.kernel32.OpenProcess.restype = w.HANDLE
        self.kernel32.QueryFullProcessImageNameW.argtypes = [
            w.HANDLE, w.DWORD, w.LPWSTR, ctypes.POINTER(w.DWORD)]
        self.kernel32.QueryFullProcessImageNameW.restype = w.BOOL
        self.kernel32.CloseHandle.argtypes = [w.HANDLE]
        self.user32.GetWindowTextW.argtypes = [w.HWND, w.LPWSTR, ctypes.c_int]
        self.user32.GetWindowTextW.restype = ctypes.c_int
        extra = ctypes.c_size_t

        class MouseInput(ctypes.Structure):
            _fields_ = [("dx", w.LONG), ("dy", w.LONG), ("data", w.DWORD),
                        ("flags", w.DWORD), ("time", w.DWORD), ("extra", extra)]

        class KeyInput(ctypes.Structure):
            _fields_ = [("vk", w.WORD), ("scan", w.WORD), ("flags", w.DWORD),
                        ("time", w.DWORD), ("extra", extra)]

        class HardwareInput(ctypes.Structure):
            _fields_ = [("msg", w.DWORD), ("low", w.WORD), ("high", w.WORD)]

        class Union(ctypes.Union):
            _fields_ = [("mouse", MouseInput), ("key", KeyInput), ("hardware", HardwareInput)]

        class Input(ctypes.Structure):
            _anonymous_ = ("u",)
            _fields_ = [("kind", w.DWORD), ("u", Union)]

        self.Input, self.KeyInput = Input, KeyInput
        self.user32.SendInput.argtypes = [w.UINT, ctypes.POINTER(Input), ctypes.c_int]
        self.user32.SendInput.restype = w.UINT

    def _pid_of(self, hwnd):
        from ctypes import wintypes as w
        pid = w.DWORD()
        return pid.value if self.user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid)) else 0

    def _process_path(self, pid):
        from ctypes import wintypes as w
        handle = self.kernel32.OpenProcess(0x1000, False, pid)
        if not handle:
            return None
        try:
            path = ctypes.create_unicode_buffer(32768)
            length = w.DWORD(len(path))
            if not self.kernel32.QueryFullProcessImageNameW(handle, 0, path, ctypes.byref(length)):
                return None
            return Path(path.value)
        finally:
            self.kernel32.CloseHandle(handle)

    def bind_verified_window(self, hwnd, game_dir):
        """Verify install + HWND + PID once; later checks need no new process handle."""
        pid = self._pid_of(hwnd)
        path = self._process_path(pid) if pid else None
        if (path is None or path.name.casefold() not in {"stardew valley.exe", "stardewmoddingapi.exe"}
                or os.path.normcase(str(path.parent)) != os.path.normcase(str(game_dir))
                or self._pid_of(hwnd) != pid or self.user32.GetForegroundWindow() != hwnd):
            self._verified_window = None
            return False
        self._verified_window = (hwnd, pid)
        return True

    def focus_detail(self):
        """Last check on this thread, not a new query that might mask the failure."""
        info=getattr(self._focus_local,"detail",{}).copy()
        # Identify the process responsible for focus loss only when writing
        # diagnostics, never on every movement tick. Record basename, not path.
        if info.get("ok") is False and info.get("foreground_pid"):
            try:
                path=self._process_path(info["foreground_pid"])
                if path is not None:info["foreground_process"]=path.name
            except (OSError,ValueError):pass
        return info

    def foreground(self):
        hwnd = self.user32.GetForegroundWindow()
        expected = self._verified_window
        pid = self._pid_of(hwnd) if hwnd else 0
        def finish(ok, reason):
            self._focus_local.detail = {"ok": ok, "reason": reason, "foreground_hwnd": int(hwnd or 0),
                                        "foreground_pid": int(pid or 0), "expected_hwnd": int(expected[0]) if expected else None,
                                        "expected_pid": expected[1] if expected else None}
            return ok
        if not hwnd:
            return finish(False, "Windows returned no foreground window")
        if not pid:
            return finish(False, "Foreground window PID unavailable")
        if expected:
            # Never accept another window, even one with the same title or executable.
            if (hwnd, pid) != expected:
                return finish(False, "Foreground window or PID changed")
            if self.user32.GetForegroundWindow() != hwnd:
                return finish(False, "Foreground changed during verification")
            return finish(True, "Verified game window")
        title = ctypes.create_unicode_buffer(512)
        self.user32.GetWindowTextW(hwnd, title, len(title))
        if "stardew valley" not in title.value.casefold():
            return finish(False, "Foreground title is not Stardew Valley")
        path = self._process_path(pid)
        if path is None:
            return finish(False, "Cannot query foreground process")
        if path.name.casefold() not in {"stardew valley.exe", "stardewmoddingapi.exe"}:
            return finish(False, "Foreground process is not Stardew")
        if self.user32.GetForegroundWindow() != hwnd:
            return finish(False, "Foreground changed during verification")
        return finish(True, "Verified Stardew executable")

    def send(self, scan, *, release=False):
        # Release is always allowed so held keys can never remain stuck after focus loss.
        if not release and not self.foreground():
            raise RuntimeError("Game not foreground: refusing new keyboard input")
        event = self.Input()
        event.kind = 1
        event.key = self.KeyInput(0, scan, 0x0008 | (0x0002 if release else 0), 0, 0)
        if self.user32.SendInput(1, ctypes.byref(event), ctypes.sizeof(event)) != 1:
            raise OSError("SendInput failed; check game privilege and focus.")


def await_state(timeout=60.0):
    deadline = time.monotonic() + timeout
    print("Waiting for a loaded single-player save (60s)...", flush=True)
    while time.monotonic() < deadline:
        state = read_state()
        if state and state.get("ready") and state.get("location"):
            return state
        time.sleep(0.2)
    raise RuntimeError("No ready snapshot. Check SMAPI bridge, close menus and load a save.")


def walk_one_tile(direction, driver, expectation):
    """One bounded, feedback-controlled trial. No harvesting, combat or menus."""
    scan, dx, dy = MOVES[direction]
    # Model planning can take time. Require a NEW physical arm after planning.
    after = unix_ms()
    print("Switch to game, stand in an EMPTY area, press F9 then F8. F9 stops.", flush=True)
    deadline = time.monotonic() + 60
    state = None
    while time.monotonic() < deadline:
        candidate = read_state()
        if candidate and (candidate.get("session") != expectation["session"]
                          or candidate.get("location") != expectation["location"]):
            return "location/session changed; cancelled"
        if is_armed(candidate, expectation["session"], after,
                    location=expectation["location"]) and driver.foreground():
            state = candidate
            break
        time.sleep(0.1)
    if state is None:
        return "not armed; cancelled"

    start_x, start_y = state["x"], state["y"]
    if math.hypot(start_x - expectation["x"], start_y - expectation["y"]) > 96:
        return "position changed since planning; cancelled"
    deadline = time.monotonic() + 4
    progress = 0.0
    last_progress_time = time.monotonic()

    def permitted(current):
        return (is_armed(current, state["session"], after, location=state["location"])
                and driver.foreground())

    while time.monotonic() < deadline:
        current = read_state()
        if not permitted(current):
            return "stopped (F9, focus, menu, stale state or map change)"
        moved = (current["x"] - start_x) * dx + (current["y"] - start_y) * dy
        sideways = abs((current["x"] - start_x) * dy - (current["y"] - start_y) * dx)
        if sideways > 24 or moved < -12:
            return "unexpected movement; stopped"
        if moved >= 56:  # target approximately one 64px tile
            return f"movement confirmed (+{moved:.0f}px)"
        if moved > progress + 2:
            progress, last_progress_time = moved, time.monotonic()
        elif time.monotonic() - last_progress_time > 1.1:
            return "blocked or no movement; stopped"
        # Short key holds; never leave a key held across model calls.
        if not permitted(read_state()):
            return "permission lost; stopped"
        driver.send(scan)
        try:
            until = time.monotonic() + 0.11
            while time.monotonic() < until:
                if not permitted(read_state()):
                    return "permission lost; stopped"
                time.sleep(0.025)
        finally:
            driver.send(scan, release=True)
        time.sleep(0.10)
    return "time limit; stopped"


def watch():
    previous = None
    while True:
        state = read_state()
        if state:
            summary = {k: state.get(k) for k in
                       ("ready", "location", "tileX", "tileY", "time", "energy",
                        "health", "money", "inventory", "armedUntil")}
            if summary != previous:
                print(json.dumps(summary, ensure_ascii=False), flush=True)
                previous = summary
        elif previous != "waiting":
            print("Waiting for fresh state...", flush=True)
            previous = "waiting"
        time.sleep(0.2)


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("mode", choices=["watch", "think", "model-test", "walk", "pilot"])
    parser.add_argument("--direction", choices=MOVES, default="right")
    parser.add_argument("--model", default=MODEL)
    args = parser.parse_args()
    try:
        if args.mode == "watch":
            watch()
        elif args.mode == "model-test":
            print(json.dumps(ask_model(SAMPLE, args.model), indent=2, ensure_ascii=False))
        elif args.mode == "think":
            state = await_state()
            plan = ask_model(state, args.model)
            print(json.dumps(plan, indent=2, ensure_ascii=False))
            log_event(plan["action"], "advice_only", state, plan["reason"])
        else:
            driver = WindowsInput()
            state = await_state()
            direction = args.direction
            if args.mode == "pilot":
                plan = ask_model(state, args.model)
                print(json.dumps(plan, indent=2, ensure_ascii=False), flush=True)
                direction = plan["action"]
            if direction == "stop":
                outcome = "planner chose to stop"
            elif not all(k in state for k in ("session", "x", "y", "location")):
                outcome = "missing state; stopped"
            else:
                outcome = walk_one_tile(direction, driver, state)
            print(outcome, flush=True)
            log_event(direction, outcome, state)
        return 0
    except KeyboardInterrupt:
        print("\nStopped.")
        return 130
    except (ValueError, OSError, RuntimeError, KeyError, TypeError) as exc:
        print("ERROR:", exc, file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
