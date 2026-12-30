"""AI-only runtime supervisor; game launch and bridge build are explicit menu operations."""
from __future__ import annotations
import gameplay_routines
import game_install
import release
import contextlib
import csv
import ctypes
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import threading
import time
import urllib.request
import uuid
import agent
import autonomy_context as ac
import observer,brain,logpaths
from farming import FarmDriver
from navigation import NavigationStop
import autonomy_context
import inference

ROOT=Path(__file__).resolve().parent
GAME_DIR=game_install.current()
DATA=agent.DATA_DIR
SAVE_ROOT=Path(os.getenv("APPDATA",str(Path.home())))/"StardewValley"/"Saves"
PIN=DATA/"oneclick_save.json"
REQUEST=DATA/"startup_load.json"
LOCK=DATA/"oneclick.lock"
LAUNCH_LOG=DATA/"launcher.log"
MOD_ID="LocalAgent.StardewBridge"
BUILD_VERSION=(2,6,0)
GAME_EXES={"stardew valley.exe","stardewmoddingapi.exe"}
NO_WINDOW=getattr(subprocess,"CREATE_NO_WINDOW",0)
NEW_CONSOLE=getattr(subprocess,"CREATE_NEW_CONSOLE",0)
DETACHED=getattr(subprocess,"DETACHED_PROCESS",0)|getattr(subprocess,"CREATE_NEW_PROCESS_GROUP",0)
MODEL=agent.MODEL
_OLLAMA_START_LOCK=threading.Lock()
_OLLAMA_PROCESS=None
class StartupStopped(RuntimeError):pass

def say(message):
    print(message,flush=True)
    try:
        DATA.mkdir(parents=True,exist_ok=True)
        log=logpaths.diagnostics_root()
        log.mkdir(parents=True,exist_ok=True)
        with (log/"launcher.txt").open("a",encoding="utf-8") as f:f.write(time.strftime("%Y-%m-%d %H:%M:%S")+" "+str(message)+"\n")
    except OSError as exc:print("Launcher log unavailable:",exc,flush=True)

def save_id(name):
    if not isinstance(name,str) or not name or name in (".","..") or re.search(r'[\\/:*?"<>|\x00-\x1f]',name):return None
    match=re.fullmatch(r".+_([0-9]{1,24})",name)
    return str(int(match.group(1))) if match and int(match.group(1)) else None

def save_folders(root=SAVE_ROOT):
    if not root.is_dir():return []
    return [p.name for p in root.iterdir() if save_id(p.name) and p.is_dir() and not p.is_symlink() and (p/p.name).is_file() and (p/"SaveGameInfo").is_file()]

def valid_saves(root=SAVE_ROOT):
    out={}
    for name in save_folders(root):
        p=root/name
        key=save_id(p.name)
        if key and p.is_dir() and not p.is_symlink() and (p/p.name).is_file() and (p/"SaveGameInfo").is_file():
            # Reject duplicate identifiers; don't guess between copies.
            if key in out:out[key]=None
            else:out[key]=p.name
    return {k:v for k,v in out.items() if v is not None}

def select_save(root=SAVE_ROOT,pin=PIN,previous=None):
    """Pinned session, then prior observed save, then a unique save only."""
    saves=valid_saves(root)
    try:
        p=json.loads(pin.read_text(encoding="utf-8-sig"))
        name=p.get("folder")
        key=save_id(name)
        if key and p.get("saveKey")==key and saves.get(key)==name:return name
        # An explicit but unavailable pin must never silently switch to another save.
        return None
    except FileNotFoundError:pass
    except (OSError,ValueError,TypeError,AttributeError):return None
    key=(previous or {}).get("saveKey")
    if isinstance(key,str):return saves.get(key)
    if len(saves)==1 and len(save_folders(root))==1:return next(iter(saves.values()))
    return None

def remember(s,root=SAVE_ROOT,pin=PIN):
    key=s.get("saveKey")
    name=valid_saves(root).get(key)
    if name:ac.atomic(pin,{"saveKey":key,"folder":name})
    return name

def previous_state():
    # Last known snapshot may be stale. It is used only to select a save folder,
    # never as authorization for game control.
    return agent.latest_snapshot(allow_stale=True)


def version_tuple(v):
    if not isinstance(v,str):return ()
    match=re.match(r"^v?(\d+)\.(\d+)\.(\d+)(?:$|[.+\-\s])",v.strip())
    return tuple(map(int,match.groups())) if match else ()

def installed_bridge(game_dir=GAME_DIR):
    mods=game_dir/"Mods"
    found=[]
    if mods.is_dir():
        for f in mods.glob("*/manifest.json"):
            try:
                d=json.loads(f.read_text(encoding="utf-8-sig"))
                if d.get("UniqueID")==MOD_ID:
                    dll=d.get("EntryDll","")
                    if dll and Path(dll).name==dll and (f.parent/dll).is_file():
                        found.append((version_tuple(d.get("Version")),f.parent))
            except (OSError,ValueError,TypeError,AttributeError):pass
    if len(found)>1:raise StartupStopped("Duplicate Stardew Local Agent mods found. Remove duplicate installations manually.")
    return found[0] if found else ((),None)

def dotnet_exe():
    found=shutil.which("dotnet")
    if found:
        return found
    fallback=Path(os.environ.get("ProgramFiles", "")) / "dotnet" / "dotnet.exe"
    return str(fallback) if fallback.is_file() else None


def build_bridge(game_dir=GAME_DIR,cancel=lambda:None,*,force=False):
    version,_=installed_bridge(game_dir)
    if version>BUILD_VERSION:
        if force:raise StartupStopped("A newer bridge is installed. Refusing to overwrite it with an older version.")
        say("Newer bridge already installed.")
        return
    if version==BUILD_VERSION and not force:
        say("SMAPI bridge already installed.")
        return
    cancel()
    if processes()&GAME_EXES:
        raise StartupStopped("Close Stardew Valley and SMAPI before building the bridge.")
    dotnet=dotnet_exe()
    if not dotnet:raise StartupStopped(".NET SDK not found. Install the same .NET SDK used for V1.0.")
    say("Building and installing the bridge (game remains closed)...")
    BUILD_LOG=logpaths.diagnostics_root()/"bridge_build.txt"
    BUILD_LOG.parent.mkdir(parents=True,exist_ok=True)
    say("Build output: "+str(BUILD_LOG))
    with BUILD_LOG.open("w",encoding="utf-8") as out:
        proc=subprocess.Popen([dotnet,"build",str(ROOT/"mod"/"StardewLocalAgent.csproj"),"-c","Release",f"-p:GamePath={game_dir}"]+(["--no-incremental"] if force else []),
                 cwd=ROOT,stdout=out,stderr=subprocess.STDOUT,creationflags=NO_WINDOW)
        try:
            deadline=time.monotonic()+240
            while proc.poll() is None:
                cancel()
                if time.monotonic()>deadline:raise StartupStopped("Bridge build timed out; see bridge_build.txt")
                time.sleep(.3)
        except BaseException:
            try:
                proc.terminate()
                proc.wait(timeout=5)
            except (OSError,subprocess.TimeoutExpired):pass
            raise
    if proc.returncode!=0:
        try:print("\n".join(BUILD_LOG.read_text(encoding="utf-8",errors="replace").splitlines()[-35:]),flush=True)
        except OSError:pass
        raise StartupStopped("BUILD FAILED. Send the contents of "+str(BUILD_LOG))
    version,_=installed_bridge(game_dir)
    if version<BUILD_VERSION:raise StartupStopped("Build finished but the updated bridge was not found in Mods. See "+str(BUILD_LOG))
    say("Bridge installation complete.")

def local_tags():
    try:
        opener=urllib.request.build_opener(urllib.request.ProxyHandler({}))
        with opener.open("http://127.0.0.1:11434/api/tags",timeout=1.5) as response:
            data=json.load(response)
        if not isinstance(data,dict) or not isinstance(data.get("models"),list):return None
        return {m.get("name") or m.get("model") for m in data["models"] if isinstance(m,dict)}
    except (OSError,ValueError,TypeError,KeyError):return None

def ollama_exe():
    exe=shutil.which("ollama") or shutil.which("ollama.exe")
    if exe:return exe
    paths=[Path(os.getenv("LOCALAPPDATA",""))/"Programs"/"Ollama"/"ollama.exe",
           Path(os.getenv("ProgramFiles",""))/"Ollama"/"ollama.exe"]
    return str(next((p for p in paths if p.is_file()),"")) or None

def ensure_ollama(cancel=lambda:None,require_base=True):
    global _OLLAMA_PROCESS
    cancel()
    with _OLLAMA_START_LOCK:
        tags=local_tags()
        if tags is None:
            exe=ollama_exe()
            if not exe:raise StartupStopped("Ollama executable not found.")
            # Do not create another server when an existing managed process is
            # still starting or busy. No new terminal for the server or runner.
            if _OLLAMA_PROCESS is None or _OLLAMA_PROCESS.poll() is not None:
                # If an independent Ollama server is already running, give it
                # a chance to recover instead of starting duplicate servers.
                existing=processes()
                if not ({"ollama.exe","ollama app.exe"} & existing):
                    say("Starting one local Ollama service (no new console)...")
                    root=logpaths.diagnostics_root()
                    root.mkdir(parents=True,exist_ok=True)
                    with (root/"ollama_start.txt").open("a",encoding="utf-8") as out:
                        _OLLAMA_PROCESS=subprocess.Popen([exe,"serve"],stdout=out,stderr=subprocess.STDOUT,stdin=subprocess.DEVNULL,
                                                         cwd=ROOT,creationflags=NO_WINDOW)
                else:say("Existing Ollama process detected; waiting for its API.")
            deadline=time.monotonic()+35
            while tags is None and time.monotonic()<deadline:
                cancel()
                time.sleep(.5)
                tags=local_tags()
        cancel()
        if tags is None:raise StartupStopped("Ollama local API unavailable; see Documents/StardewLocalAgent/Diagnostics/ollama_start.txt")
        brain.ACTIVE.availability(tags)
        if require_base and MODEL not in tags:raise StartupStopped(f"Required local model {MODEL} not installed. No automatic download here; use Choose AI models.")
        say("Ollama ready: "+", ".join(sorted(tags)))
        return tags

def ollama_json(path,payload=None,timeout=10):
    req=urllib.request.Request("http://127.0.0.1:11434"+path,
        data=None if payload is None else json.dumps(payload).encode(),
        headers={"Content-Type":"application/json"})
    with urllib.request.build_opener(urllib.request.ProxyHandler({})).open(req,timeout=timeout) as reply:
        return json.load(reply)

def pull_model(name):
    """Show download progress in the existing launcher; no ollama CLI console."""
    req=urllib.request.Request("http://127.0.0.1:11434/api/pull",data=json.dumps({"model":name,"stream":True}).encode(),
                               headers={"Content-Type":"application/json"})
    last=None
    with urllib.request.build_opener(urllib.request.ProxyHandler({})).open(req,timeout=120) as reply:
        for line in reply:
            row=json.loads(line)
            if row.get("error"):raise RuntimeError(row["error"])
            status=row.get("status","")
            if row.get("total",0)>0:
                status+=f" {100*row.get('completed',0)/row['total']:.0f}%"
            if status!=last:
                print("Ollama:",status,flush=True)
                last=status
            if row.get("status")=="success":return True
    return False

def warm_fast():
    """Warm only the fast role; never compete with a live inference."""
    tags=brain.ACTIVE.installed()
    if not tags:return False
    spec=brain.select("tactical_plan")
    if spec.model not in tags or not observer.MODEL_LOCK.acquire(blocking=False):return False
    try:
        models=ollama_json("/api/ps",timeout=3).get("models",[])
        if any((m.get("name") or m.get("model"))==spec.model for m in models):return False
        reply=ollama_json("/api/generate",{"model":spec.model,"prompt":"","stream":False,"keep_alive":-1,
                                            "options":{"num_ctx":spec.context}},timeout=45)
        if reply.get("error"):raise RuntimeError(reply["error"])
        say("Fast model ready in the existing AI console: "+spec.model)
        return True
    finally:observer.MODEL_LOCK.release()


def open_game_only(game_dir=GAME_DIR):
    """Explicit Open Game command: no build, model start, saved game load or AI."""
    exe=game_dir/"StardewModdingAPI.exe"
    if processes()&GAME_EXES:
        say("Stardew Valley or SMAPI is already running. Not opening a duplicate.")
        return None
    if not exe.is_file():raise StartupStopped("SMAPI not found at "+str(game_dir))
    # A Windows console process gets a distinct console from the menu and AI.
    proc=subprocess.Popen([str(exe)],cwd=game_dir,creationflags=NEW_CONSOLE)
    say("SMAPI opened in its own console. Load a save; select Start AI separately.")
    return proc

def processes():
    """If process enumeration fails, abort rather than launch a second game."""
    try:
        out=subprocess.run(["tasklist.exe","/FO","CSV","/NH"],capture_output=True,text=True,
                           errors="replace",timeout=10,creationflags=NO_WINDOW,check=True)
        return {row[0].casefold() for row in csv.reader(out.stdout.splitlines()) if row}
    except (OSError,subprocess.SubprocessError) as exc:
        raise StartupStopped("Cannot check running game processes: "+str(exc)) from exc

def find_game_window(driver,game_dir=GAME_DIR):
    """Find the single visible Stardew window from the configured install."""
    from ctypes import wintypes as w
    u=driver.user32
    k=driver.kernel32
    callback_type=ctypes.WINFUNCTYPE(w.BOOL,w.HWND,w.LPARAM)
    u.EnumWindows.argtypes=[callback_type,w.LPARAM]
    u.EnumWindows.restype=w.BOOL
    u.IsWindowVisible.argtypes=[w.HWND]
    u.IsWindowVisible.restype=w.BOOL
    result=[]
    @callback_type
    def visit(hwnd,_):
        if not u.IsWindowVisible(hwnd):return True
        title=ctypes.create_unicode_buffer(512)
        u.GetWindowTextW(hwnd,title,len(title))
        if "stardew valley" not in title.value.casefold():return True
        pid=w.DWORD()
        u.GetWindowThreadProcessId(hwnd,ctypes.byref(pid))
        h=k.OpenProcess(0x1000,False,pid.value)
        if not h:return True
        try:
            path=ctypes.create_unicode_buffer(32768)
            size=w.DWORD(len(path))
            if k.QueryFullProcessImageNameW(h,0,path,ctypes.byref(size)):
                exe=Path(path.value)
                if exe.name.casefold() in GAME_EXES and os.path.normcase(str(exe.parent))==os.path.normcase(str(game_dir)):
                    result.append(hwnd)
        finally:k.CloseHandle(h)
        return True
    u.EnumWindows(visit,0)
    if len(result)>1:raise StartupStopped("Multiple Stardew windows found. Close all but the intended game.")
    return result[0] if result else None

def focus_game(driver,game_dir=GAME_DIR):
    from ctypes import wintypes as w
    hwnd=find_game_window(driver,game_dir)
    if not hwnd:return False
    if driver.user32.GetForegroundWindow()==hwnd:return True
    u=driver.user32
    u.IsIconic.argtypes=[w.HWND]
    u.IsIconic.restype=w.BOOL
    u.ShowWindow.argtypes=[w.HWND,ctypes.c_int]
    u.ShowWindow.restype=w.BOOL
    u.SetForegroundWindow.argtypes=[w.HWND]
    u.SetForegroundWindow.restype=w.BOOL
    if u.IsIconic(hwnd):u.ShowWindow(hwnd,9)
    u.SetForegroundWindow(hwnd)
    return u.GetForegroundWindow()==hwnd

class Cancel:
    """F9 also cancels pending startup before the observer holds a lease."""
    def __init__(self,driver):
        self.driver=driver
        self.started=agent.unix_ms()
        self.stop=threading.Event()
        self.thread=None
    def start(self):
        def loop():
            u=self.driver.user32
            u.GetAsyncKeyState.argtypes=[ctypes.c_int]
            u.GetAsyncKeyState.restype=ctypes.c_short
            # No keyboard hooks, no logging of keys; observe F9 only.
            u.GetAsyncKeyState(0x78) # discard historical low-bit transition
            while not self.stop.is_set():
                if u.GetAsyncKeyState(0x78)&0x8001:
                    self.stop.set()
                    return
                self.stop.wait(.03)
        self.thread=threading.Thread(target=loop,daemon=True)
        self.thread.start()
    def check(self,s=None):
        timestamp=(s or {}).get("emergencyStopAt",0)
        if isinstance(timestamp,(int,float)) and timestamp>=self.started:self.stop.set()
        if self.stop.is_set():
            raise StartupStopped("F9: launcher stopped; automatic reconnect disabled.")
    def close(self):
        self.stop.set()
        if self.thread:self.thread.join(timeout=.2)

@contextlib.contextmanager
def single_launcher(path=LOCK):
    import msvcrt
    path.parent.mkdir(parents=True,exist_ok=True)
    with path.open("a+b") as f:
        if f.tell()==0:
            f.write(b"0")
            f.flush()
        f.seek(0)
        try:msvcrt.locking(f.fileno(),msvcrt.LK_NBLCK,1)
        except OSError:raise StartupStopped("One-click launcher is already running.")
        try:yield
        finally:
            try:REQUEST.unlink(missing_ok=True)
            except OSError:pass
            f.seek(0)
            try:msvcrt.locking(f.fileno(),msvcrt.LK_UNLCK,1)
            except OSError:pass

def request_load(s,folder,started=None):
    if s.get("launcherVersion")!=1 or not s.get("titleReady") or not save_id(folder) or not s.get("session"):
        return None
    ident=uuid.uuid4().hex
    ac.atomic(REQUEST,{"id":ident,"session":s["session"],"folder":folder,"startedAt":started if started is not None else agent.unix_ms(),"expiresAt":agent.unix_ms()+12000})
    return ident

def wait_for_ready(driver,game_dir,folder,cancel,*,timeout=300,read=agent.read_state,focus=focus_game):
    end=time.monotonic()+timeout
    sent=None
    load_attempt=False
    last_message=""
    next_focus=0.0
    while time.monotonic()<end:
        s=read()
        cancel.check(s)
        if s and s.get("autonomyRun"):raise StartupStopped("An observer is already running. F9 stops it.")
        if s and s.get("ready") and s.get("observerVersion")!=1:
            raise StartupStopped("Loaded game has the old bridge. Close the game, then use Build Mod in RUN_AGENT.bat.")
        if s and s.get("ready") and s.get("observerVersion")==1:
            # Current loaded save is authoritative unless this launch requested an exact save.
            if sent and save_id(folder)!=s.get("saveKey"):
                raise StartupStopped("A different save was loaded; no AI input sent. Run again on the intended save.")
            if focus(driver,game_dir):
                latest=read()
                cancel.check(latest)
                if latest and latest.get("ready") and latest.get("observerVersion")==1 and not latest.get("autonomyRun") and latest.get("session")==s.get("session") and latest.get("saveKey")==s.get("saveKey"):
                    return latest
        if s and s.get("ready") and last_message!="waiting_focus":
            say("Waiting for Stardew window to become foreground (Windows may require one click on the game).")
            last_message="waiting_focus"
        now=time.monotonic()
        if now>=next_focus:
            focus(driver,game_dir)
            next_focus=now+3
        if s and s.get("titleReady") and folder and not load_attempt and s.get("launcherVersion")==1:
            # Wait for the actual game window, then ask the bridge once.
            if focus(driver,game_dir):
                cancel.check(s)
                sent=request_load(s,folder,getattr(cancel,"started",None))
                load_attempt=bool(sent)
                if sent:say("Loading remembered save: "+folder)
        status=(s or {}).get("startupLoadStatus") or {}
        if sent and status.get("id")==sent and status.get("phase")=="rejected":
            if last_message!="load_failed":
                say("Auto-load was refused by the game bridge. Select the intended save manually once: "+str(status.get("reason","")))
                last_message="load_failed"
            # Keep pin verification on manual fallback; don't request again.
        if s and not s.get("saveKey") and not sent:
            msg="Choose your intended single-player save once. AI will start automatically." if not folder or s.get("launcherVersion")!=1 else "Waiting for game title screen..."
            if msg!=last_message:
                say(msg)
                last_message=msg
        time.sleep(.25)
    raise StartupStopped("No ready Observer save/game window. If game is at title, load your intended save. If using an older bridge, close game and use Build Mod in RUN_AGENT.bat.")

class Supervisor:
    """Keep one launcher alive; resume only the same save with a new lease."""
    def __init__(self,driver,cancel,game_dir=GAME_DIR):
        self.driver=driver
        self.cancel=cancel
        self.game_dir=game_dir
        self.recovery=observer.Recovery()
        self.folder=select_save(previous=previous_state())
        self.expected=None
        self.title_requests={}
        self.next_process_check=0
        self.game_present=None
        self.next_focus=0
        self.initial_focus=True
        self.status=None
        self.delay=1
        self.next_attempt=0
        self.model_thread=None
    def report(self,message):
        if self.status!=message:
            say(message)
            self.status=message
    def pause(self,seconds):
        # F9 also interrupts retry/backoff waits.
        self.cancel.stop.wait(seconds)
        self.cancel.check()
    def model_monitor(self):
        last=None
        misses=0
        while not self.cancel.stop.is_set():
            try:
                tags=local_tags()
                if tags is None:
                    misses+=1
                    if misses<3:
                        self.cancel.stop.wait(2)
                        continue
                    tags=ensure_ollama(self.cancel.check,require_base=False)
                misses=0
                brain.ACTIVE.availability(tags)
                message="Ollama roles: "+str(brain.describe())
                if last!=message:
                    say(message)
                    last=message
                # Fast model is kept resident by its foreground requests. Do
                # not start an uninterruptible prewarm during an active lease.
                if autonomy_context.ACTIVE is None and not inference.learning_active():warm_fast()
            except (OSError,RuntimeError,ValueError,subprocess.SubprocessError) as exc:
                message="Ollama reconnect pending: "+str(exc)
                if last!=message:
                    say(message)
                    last=message
            self.cancel.stop.wait(5)
    def ensure_game(self):
        """Observe the game, never launch/build it from the AI process."""
        self.cancel.check(agent.read_state())
        now=time.monotonic()
        if now<self.next_process_check:return self.game_present
        self.next_process_check=now+5
        present=bool(processes()&GAME_EXES)
        if not present:
            self.initial_focus=True
            self.next_focus=0
            self.report("Waiting for game. Use Open Game (SMAPI) in the launcher. AI will reconnect automatically.")
        self.game_present=present
        return present
    def candidate(self,s):
        self.cancel.check(s)
        if not s:
            self.report("Waiting for fresh game bridge state. Reconnecting automatically...")
            return None
        if s.get("autonomyRun"):
            self.report("Waiting for previous bridge lease to expire (no overlapping control).")
            return None
        required={
            "launcherVersion":1,
            "observerVersion":1,
            "journeyVersion":2,
            "transportVersion":3,
            "menuVersion":2,
            "estateVersion":1,
            "dailyVersion":1,
            "betaVersion":1,
            "hotfixVersion":1,
            "dialogueFixVersion":1,
            "modularVersion":1,
            "repairVersion":1,
            "reflexVersion":1,
            "navigationVersion":2,
            "goalVersion":1,
            "farmFirstVersion":1,
            "strategyVersion":1,
            "cognitiveVersion":1,
            "projectVersion":1,
            "missionVersion":1,
            "cognitiveV2Version":1,
            "taskV21Version":1,
            "nativeTaskVersion":1,
            "coordinationVersion":1,
            "realtimeVersion":1,"decisionVersion":1,
        }
        if any(s.get(k)!=v for k,v in required.items()):
            self.report("Waiting for bridge 2.6.0 Beta. Stop AI with F9, close the game, select Build Mod, then Open Game and Start AI.")
            return None
        if self.expected and s.get("saveKey") and s.get("saveKey")!=self.expected:
            self.report("Different save loaded. Waiting for the original save; no AI input sent.")
            return None
        if self.initial_focus and time.monotonic()>=self.next_focus:
            # Bring the game forward at startup / actual relaunch only.
            # After a live session, Alt-Tab never steals focus.
            self.next_focus=time.monotonic()+3
            focus_game(self.driver,self.game_dir)
        hwnd=find_game_window(self.driver,self.game_dir)
        if not hwnd or self.driver.user32.GetForegroundWindow()!=hwnd:
            self.report("Paused: Stardew is not foreground. Return to the game to resume automatically.")
            return None
        if not self.driver.bind_verified_window(hwnd,self.game_dir) or not self.driver.foreground():
            self.report("Waiting for the verified foreground Stardew window.")
            return None
        self.initial_focus=False
        if s.get("titleReady"):
            folder=self.folder
            if folder and s.get("session") not in self.title_requests:
                self.cancel.check(s)
                ident=request_load(s,folder,self.cancel.started)
                if ident:
                    self.title_requests[s["session"]]=ident
                    self.report("Loading remembered save: "+folder)
            status=s.get("startupLoadStatus") or {}
            if status.get("id") and status.get("id")==self.title_requests.get(s.get("session")) and status.get("phase")=="rejected":
                self.report("Automatic save load refused. Select the intended save once; launcher stays open.")
            elif not folder:self.report("Choose the intended single-player save once; launcher stays open.")
            return None
        if not observer.resumable_state(s):
            self.report("Waiting for game loading, animation or unsupported menu to finish. Reconnect will be automatic.")
            return None
        # If we asked for a particular save at title, do not take another.
        if self.title_requests and self.folder and save_id(self.folder)!=s.get("saveKey"):
            self.report("Wrong save after auto-load. Waiting for the intended save.")
            return None
        if s.get("health",0)<=0 or not s.get("saveKey"):
            self.report("Waiting for a healthy loaded single-player save.")
            return None
        observer.journey.set_catalog(s)
        if not observer.journey.allowed_location(s.get("location","")):
            self.report("Temporary festival scene: leave the festival once; AI will resume automatically." if gameplay_routines.temporary_scene(s) else "Location not supported by this agent; waiting for a supported location.")
            return None
        return s
    def run(self):
        self.model_thread=threading.Thread(target=self.model_monitor,daemon=True)
        self.model_thread.start()
        import learning
        study_thread=threading.Thread(target=learning.monitor,args=(self.cancel.stop,),daemon=True)
        study_thread.start()
        strategist_thread=threading.Thread(target=learning.strategist_monitor,args=(self.cancel.stop,),daemon=True)
        strategist_thread.start()
        reason="Launcher stopped"
        try:
            while True:
                self.cancel.check(agent.read_state())
                if self.recovery.log and self.recovery.log.failed:
                    self.report("Research log failed. No input will be sent. F9 to stop; check disk and launcher.log.")
                    self.pause(2)
                    continue
                try:
                    if self.ensure_game() is False:
                        self.pause(.5)
                        continue
                    s=self.candidate(agent.read_state())
                    if not s or time.monotonic()<self.next_attempt:
                        self.pause(.5)
                        continue
                    if self.expected is None:
                        self.expected=s["saveKey"]
                        self.folder=remember(s)
                        if self.folder:say("Remembered save: "+self.folder)
                    self.initial_focus=False
                    self.cancel.check(s)
                    self.report("Connected. AI in control; F9 stops all automatic reconnects.")
                    started=time.monotonic()
                    result=observer.experiment(initial_state=s,driver=self.driver,start_guard=self.cancel.check,recovery=self.recovery)
                    self.cancel.check(agent.read_state())
                    if result=="User stopped process":
                        reason=result
                        break
                    # Do not infer that bridge revocation itself means an F9
                    # press: the matching bridge publishes emergencyStopAt.
                    if time.monotonic()-started>60:self.delay=1
                    self.report("AI paused: "+str(result)+". Reconnecting automatically...")
                    self.next_attempt=time.monotonic()+self.delay
                    self.delay=min(30,self.delay*2)
                except Exception as exc:
                    self.cancel.check(agent.read_state())
                    self.report("Retry pending: "+str(exc))
                    self.next_attempt=time.monotonic()+self.delay
                    self.delay=min(30,self.delay*2)
                    self.pause(min(self.delay,5))
        except StartupStopped as exc:
            if not self.cancel.stop.is_set():raise
            reason=str(exc)
        except KeyboardInterrupt:
            reason="User stopped process"
        finally:
            self.cancel.stop.set()
            inference.preempt_background(5)
            strategist_thread.join(timeout=2)
            # The CPU collector may still be reading a large event log. Give
            # it a bounded chance to observe cancellation before returning.
            study_thread.join(timeout=2)
            try:self.recovery.finish(reason)
            except (OSError,ValueError) as exc:say("Research log finalization failed: "+str(exc))
            for path in (REQUEST,):
                try:path.unlink(missing_ok=True)
                except OSError:pass
            if self.model_thread:self.model_thread.join(timeout=2)
            say(reason)
        return 0

def main():
    if os.name!="nt":
        print("This one-click launcher is for your Windows PC.",flush=True)
        return 1
    cancel=None
    try:
        DATA.mkdir(parents=True,exist_ok=True)
        with single_launcher():
            driver=FarmDriver()
            cancel=Cancel(driver)
            cancel.start()
            try:ctypes.windll.kernel32.SetConsoleTitleW("Stardew Local Agent 2.7.0 Beta - AI Console")
            except (AttributeError,OSError):pass
            say("Stardew Local Agent V2.7.0 Beta | AI only | Waiting for SMAPI | F9 emergency stop")
            say("This AI never launches the game or builds the mod. Use the main launcher separately.")
            return Supervisor(driver,cancel).run()
    except (NavigationStop,OSError,ValueError,RuntimeError,subprocess.SubprocessError) as exc:
        say("LAUNCHER ERROR: "+str(exc))
        return 1
    except KeyboardInterrupt:
        say("Launcher cancelled.")
        return 0
    finally:
        if cancel:cancel.close()

if __name__=="__main__":
    code=main()
    if code and "--console" in sys.argv:
        try:input("Press Enter to close the AI console...")
        except (EOFError,KeyboardInterrupt):pass
    raise SystemExit(code)
