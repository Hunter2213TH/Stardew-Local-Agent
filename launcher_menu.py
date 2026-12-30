"""Windows menu; installs only after per-component confirmation."""
from __future__ import annotations
import json,os,shutil,subprocess,sys,tempfile,time,urllib.request,zipfile,hashlib,re
from pathlib import Path
import agent,brain,logpaths,oneclick,console_ui
import replay_audit
import world_model
import release,game_install,setup_assistant

COMPONENTS={"Python":"Python.Python.3.12",".NET SDK":"Microsoft.DotNet.SDK.8","Ollama":"Ollama.Ollama"}
def confirm(prompt):
    return input(prompt+" [y/N]: ").strip().lower() in ("y","yes","ใช่")
def command(args,timeout=15):
    try:return subprocess.run(args,capture_output=True,text=True,errors="replace",timeout=timeout,creationflags=oneclick.NO_WINDOW)
    except (OSError,subprocess.SubprocessError):return None
def dotnet_ok():
    exe=oneclick.dotnet_exe()
    r=command([exe,"--list-sdks"]) if exe else None
    return bool(r and r.returncode==0 and any(int(n)>=6 for n in re.findall(r"(?m)^(\d+)\.",r.stdout)))
def smapi_path():
    return oneclick.GAME_DIR/"StardewModdingAPI.exe"
def smapi_ok():
    return smapi_path().is_file() and (oneclick.GAME_DIR/"StardewModdingAPI.dll").is_file()
def status():
    return {"Python":sys.version_info>=(3,10),".NET SDK":dotnet_ok(),"Ollama":bool(oneclick.ollama_exe()),"SMAPI":smapi_ok()}
def winget_change(name,upgrade=False):
    if not confirm(("Update " if upgrade else "Install ")+name+" using official winget package "+COMPONENTS[name]+"?"):return False
    if not shutil.which("winget"):
        print("winget missing. Use Microsoft App Installer.")
        return False
    cmd=["winget","upgrade" if upgrade else "install","--id",COMPONENTS[name],"--exact","--source","winget","--accept-source-agreements","--accept-package-agreements"]
    return subprocess.run(cmd).returncode==0
def latest_smapi():
    req=urllib.request.Request("https://api.github.com/repos/Pathoschild/SMAPI/releases/latest",headers={"User-Agent":"StardewLocalAgent/1.2","Accept":"application/vnd.github+json"})
    with urllib.request.urlopen(req,timeout=20) as r:d=json.load(r)
    if d.get("draft") or d.get("prerelease"):raise ValueError("Not stable release")
    assets=[a for a in d.get("assets",[]) if a.get("name","").lower().endswith("installer.zip") and a.get("browser_download_url",
        "").startswith("https://github.com/Pathoschild/SMAPI/releases/download/")]
    if len(assets)!=1:raise ValueError("Official installer ZIP not identifiable")
    return d.get("tag_name"),assets[0]
def smapi_version():
    dll=oneclick.GAME_DIR/"StardewModdingAPI.dll"
    cmd=["powershell.exe","-NoProfile","-Command","(Get-Item -LiteralPath '"+str(dll).replace("'","''")+"').VersionInfo.ProductVersion"]
    r=command(cmd)
    return r.stdout.strip() if r and r.returncode==0 else "unknown"
def install_smapi(release=None):
    if not confirm("Install/update SMAPI using official Pathoschild release? Game must be closed."):return False
    if oneclick.processes()&oneclick.GAME_EXES:
        print("Close Stardew before updating SMAPI.")
        return False
    if not (oneclick.GAME_DIR/"Stardew Valley.exe").is_file():
        print("Game not found:",oneclick.GAME_DIR)
        return False
    version,asset=release or latest_smapi()
    print("Official SMAPI release:",version)
    size=asset.get("size",0)
    if type(size) is not int or not 0<size<150_000_000:raise ValueError("Unexpected installer size")
    with tempfile.TemporaryDirectory() as folder:
        root=Path(folder)
        archive=root/"smapi.zip"
        h=hashlib.sha256()
        total=0
        with urllib.request.urlopen(asset["browser_download_url"],timeout=60) as r,archive.open("wb") as f:
            while True:
                block=r.read(1024*1024)
                if not block:break
                total+=len(block)
                if total>size:raise ValueError("Installer size mismatch")
                h.update(block)
                f.write(block)
        if total!=size:raise ValueError("Installer size mismatch")
        digest=asset.get("digest")
        if digest and digest!="sha256:"+h.hexdigest():raise ValueError("Installer digest mismatch")
        with zipfile.ZipFile(archive) as z:
            if sum(i.file_size for i in z.infolist())>600_000_000:raise ValueError("Unexpected expanded size")
            for info in z.infolist():
                target=(root/info.filename).resolve()
                if not target.is_relative_to(root.resolve()) or ((info.external_attr>>16)&0o170000)==0o120000:raise ValueError("Unsafe ZIP entry")
            z.extractall(root)
        exes=list(root.rglob("SMAPI.Installer.exe"))
        if len(exes)!=1:raise ValueError("Windows installer not found")
        if subprocess.run([str(exes[0]),"--install","--game-path",str(oneclick.GAME_DIR),"--no-prompt"],cwd=exes[0].parent).returncode: return False
    return smapi_ok()
def dependencies(updates=False):
    print("\nGame directory:",oneclick.GAME_DIR)
    if not (oneclick.GAME_DIR/"Stardew Valley.exe").is_file():
        print("Game not found. Use option 13 to choose the game folder.")
        return False
    states=status()
    for name,ok in states.items():
        print(name,"OK" if ok else "MISSING")
        try:
            if not ok:
                if name=="SMAPI":install_smapi()
                elif name in COMPONENTS:winget_change(name)
            elif updates:
                if name=="SMAPI":
                    print("Installed SMAPI:",smapi_version())
                    rel=latest_smapi()
                    print("Latest stable SMAPI:",rel[0])
                    if oneclick.version_tuple(smapi_version())!=oneclick.version_tuple(str(rel[0]).lstrip("v")):install_smapi(rel)
                elif name in COMPONENTS:
                    r=command(["winget","list","--id",COMPONENTS[name],"--exact","--source","winget"],timeout=30)
                    if r:print(r.stdout or r.stderr)
                    winget_change(name,upgrade=True)
        except (OSError,ValueError,RuntimeError,subprocess.SubprocessError) as e:print(name,"check/install failed:",e)
    states=status()
    for name,ok in states.items():print("Verify",name,"OK" if ok else "MISSING")
    if not all(states.values()):print("If installed just now, reopen launcher if Windows PATH has not refreshed.")
    return all(states.values())
def models(allow_pull=True):
    oneclick.DATA.mkdir(parents=True,exist_ok=True)
    try:
        tags=oneclick.ensure_ollama(require_base=False)
        missing=brain.ACTIVE.missing()
        if missing and allow_pull:
            print("Selected models not installed:", ", ".join(missing))
            print("Downloads may require several GB of disk space and an internet connection.")
            if confirm("Download only the missing selected models using local Ollama?"):
                for name in missing:
                    print("Downloading:", name)
                    if not oneclick.pull_model(name):
                        print("Download incomplete. Resume later from the model menu.")
                        break
                brain.ACTIVE.availability(oneclick.local_tags())
        info=brain.describe()
        print(json.dumps(info,indent=2))
        if info.get("using_fallback"):
            print("Using an available local model rather than the selected missing model(s).")
        installed=brain.ACTIVE.installed() or set()
        return bool(installed & {brain.BASE, brain.FAST, brain.STRONG})
    except (OSError,RuntimeError,subprocess.SubprocessError,ValueError) as e:
        print("Model connection pending:",e)
        return False

def choose_models(download=True):
    print("1 Balanced: Qwen2.5 7B + 3B (recommended for 10 GB VRAM)\n"
          "2 Strong: Qwen3 8B + Qwen2.5 3B\n"
          "3 Compact: Qwen2.5 3B only (lower VRAM; both roles share a model)\n0 Back")
    c=input("> ").strip()
    if c not in ("1","2","3"):return False
    profile={"1":"balanced","2":"strong","3":"compact"}[c]
    cfg=brain.settings()
    cfg["profile"]=profile
    brain.CONFIG.parent.mkdir(parents=True,exist_ok=True)
    tmp=brain.CONFIG.with_suffix(".tmp")
    tmp.write_text(json.dumps(cfg,indent=2),encoding="utf-8")
    os.replace(tmp,brain.CONFIG)
    brain.ACTIVE=brain.Router(profile)
    if not download:return True
    if not oneclick.ollama_exe() and not winget_change("Ollama"):return False
    return models()

def quick_check():
    return subprocess.run([sys.executable,"-B",str(oneclick.ROOT/"self_check.py")],cwd=oneclick.ROOT).returncode==0

def reset_memory(root=None):
    base=Path(root or agent.DATA_DIR)
    paths=[base/n for n in ("Knowledge","ExperimentMemory","memory.sqlite3","memory.sqlite3-wal","memory.sqlite3-shm") if (base/n).exists()]
    if not paths:
        print("No AI memory found.")
        return None
    move=base/"MemoryBackups"/(time.strftime("%Y%m%d_%H%M%S")+"_"+str(time.time_ns())[-6:])
    move.mkdir(parents=True,exist_ok=False)
    for p in paths:shutil.move(str(p),str(move/p.name))
    return move
def memory_view():
    import game_data
    print("Wiki structured facts:",game_data.counts())
    health = game_data.catalog_health()
    print("Installed game SQLite:", health["tables"])
    print("Total Wiki records:", sum(game_data.counts().values()), "| Installed rows:", health["rows"])
    if health["missing_or_empty"]:
        print("Unavailable / empty installed tables:", ", ".join(health["missing_or_empty"]))
    if health["export_errors"]:
        print("Installed export errors:", health["export_errors"])
    if not health["rows"]:
        print("Load a save with SMAPI and start AI to index the installed-game catalog.")
    root=agent.DATA_DIR/"Knowledge"
    print("AI memory:",root,"\nExperiment DB:",agent.DATA_DIR/"ExperimentMemory")
    for p in sorted(root.glob("*/knowledge.json")):
        try:
            d=json.loads(p.read_text(encoding="utf-8-sig"))
            print(p.parent.name,"maps:",len(d.get("atlas",{})),"locations:",len(d.get("world_catalog",{})),"NPC clues:",
                len(d.get("npc_notes",{})),"NPC responses:",len(d.get("npc_responses",{})),"route cooldowns:",len(d.get("route_blocks",
                {})),"objects:",len(d.get("object_knowledge",{})),"plan:",d.get("long_plan"))
            strat=d.get("strategy",{})
            sect=d.get("sectors",{})
            print("  Active mission:",strat.get("mission"),"Active sector:",sect.get("active"),"Known sectors:",len(sect.get("rows",{})))
            cog=d.get("cognitive",{}).get("day",{})
            if cog:print("  LLM plan:",cog.get("plan"),"Reviews:",cog.get("reviews"),"Successful:",cog.get("model_success"),
                "Failed:",cog.get("model_fail"),"Bedtime:",cog.get("night"),"Progress:",cog.get("progress"))
            director=d.get("project_director",{})
            if director:
                print("  Project director:",director.get("active"),"Local mission:",director.get("local"))
                for ident,row in director.get("goals",{}).items():print("   ",ident,row.get("state"),"requires:",
                    row.get("requires"),"gold missing:",row.get("gold_missing"),"materials:",row.get("materials"),"quest to investigate:",
                    row.get("quest_to_investigate"),"placed:",row.get("placed"))
            if d.get("mission_runtime"):
                runtime=d["mission_runtime"]
                print("  Mission runtime:",runtime.get("active"),"review budgets:",runtime.get("normal_reviews"),runtime.get("recovery_reviews"),"last incident:",runtime.get("last_incident"))
            if d.get("task_v21"):
                v=d["task_v21"]
                print("  V2.1 tasks:",v.get("active"),"completed:",v.get("completed"),"deferred:",v.get("deferred"),"priorities:",v.get("order"),"festival:",v.get("festival"))
            if d.get("error_memory_v23"):print("  Observed failure evidence:",len(d["error_memory_v23"]),"recent:",list(d["error_memory_v23"].values())[-3:])
            if d.get("craft_v21"):print("  V2.1 crafting:",d["craft_v21"])
            if d.get("v2_runtime"):
                v=d["v2_runtime"]
                print("  V2 mission:",v.get("active"),"verified:",v.get("verified"),"failed:",v.get("failed"),"waits:",v.get("waits"),"wake:",v.get("wake"),"recent result:",v.get("recent",[])[-1:])
            print("  Long-term upgrade target:",strat.get("plan",{}).get("dependencies",{}).get("upgrade"),"Daily priorities:",strat.get("plan",{}).get("order"))
        except (ValueError,OSError) as e:print(p.name,e)
    tables=world_model.catalog().get("tables",{})
    print("Installed-game catalog:",{k:len(v) for k,v in tables.items() if isinstance(v,dict)})
    if root.exists() and confirm("Open memory folder?"):os.startfile(str(root))
def build_mod():
    """Build or rebuild without starting SMAPI or AI."""
    with oneclick.single_launcher():
        if oneclick.processes()&oneclick.GAME_EXES:
            print("Close Stardew Valley and SMAPI before Build Mod.")
            return False
        if not (oneclick.GAME_DIR/"Stardew Valley.exe").is_file():
            print("Game not found:",oneclick.GAME_DIR)
            return False
        if not dotnet_ok():
            if not winget_change(".NET SDK") or not dotnet_ok():
                print(".NET SDK not available. Reopen this launcher after installation.")
                return False
        if not smapi_ok():
            if not install_smapi() or not smapi_ok():
                print("SMAPI is required to build the bridge.")
                return False
        oneclick.build_bridge(oneclick.GAME_DIR,force=True)
        print("Build complete. Open Game and Start AI are separate steps.")
        return True

def open_game():
    """Open SMAPI only; do not build or start AI."""
    if oneclick.processes()&oneclick.GAME_EXES:
        print("Game/SMAPI is already running.")
        return None
    if not (oneclick.GAME_DIR/"Stardew Valley.exe").is_file():
        print("Game not found:",oneclick.GAME_DIR)
        return None
    if not smapi_ok():
        if not install_smapi() or not smapi_ok():return None
    ver,_=oneclick.installed_bridge(oneclick.GAME_DIR)
    if ver<oneclick.BUILD_VERSION:
        print("WARNING: Bridge 2.6.0 Beta not installed. Use Build Mod while the game is closed.")
    return oneclick.open_game_only(oneclick.GAME_DIR)

def start_ai_window(existing=None):
    """Start the Python controller in a separate console, not the game."""
    if existing is not None and existing.poll() is None:
        print("AI is already running. F9 stops it.")
        return existing
    if os.environ.get("STARDEW_AGENT_MANAGED")=="1":
        if not game_install.valid_game(oneclick.GAME_DIR):
            print("Game folder is not configured. Use option 12 or 13.")
            return None
        version,_=oneclick.installed_bridge(oneclick.GAME_DIR)
        if version!=oneclick.BUILD_VERSION:
            print("Compatible bridge not installed. Close game and use option 12.")
            return None
    if not oneclick.ollama_exe() and oneclick.local_tags() is None:
        if not winget_change("Ollama"):return None
    if not models():
        print("No supported local model ready. Use option 12 or 6.")
        return None
    proc=subprocess.Popen([sys.executable,"-u",str(oneclick.ROOT/"oneclick.py"),"--console"],
        cwd=oneclick.ROOT,creationflags=oneclick.NEW_CONSOLE)
    print("AI console opened. It waits for SMAPI and reconnects automatically. F9 stops AI.")
    return proc

def main():
    ai_process=None
    if "--first-setup" in sys.argv:
        try:
            setup_assistant.run(sys.modules[__name__])
        except (OSError,RuntimeError,ValueError,subprocess.SubprocessError) as e:
            print("Setup paused:",e)
        except KeyboardInterrupt:
            print("\nSetup paused; resume with option 12.")
        console_ui.pause()
    while True:
        console_ui.clear()
        print("=== STARDEW LOCAL AGENT 2.7.0 BETA | Easy Setup ===")
        print("1 Build Mod / Rebuild Bridge\n2 Open Game (SMAPI only)\n3 Start AI (separate console)\n"
              "4 Reset AI memory (backup first)\n5 Inspect AI memory\n6 Choose AI models / download missing\n"
              "7 Check dependencies / updates\n8 Open Research Logs (Documents)")
        print("9 Offline tests + observer coverage" if (oneclick.ROOT/"tests").is_dir() else "9 Application health check")
        print("10 Knowledge Center (learn, inspect, import)\n11 Analyze latest event log (read-only)\n"
              "12 First-time setup / repair\n13 Change game folder\n0 Exit launcher")
        try:choice=input("Select: ").strip()
        except (EOFError,KeyboardInterrupt):return 0
        console_ui.clear()
        try:
            if choice=="0":
                print("Closing menu only. Game and running AI are not closed; F9 stops AI.")
                return 0
            if choice=="1":build_mod()
            elif choice=="2":open_game()
            elif choice=="3":ai_process=start_ai_window(ai_process)
            elif choice=="4":
                if confirm("Move AI memory to backup? Game saves and research logs will NOT be changed."):
                    with oneclick.single_launcher():
                        snapshot=agent.read_state()
                        if snapshot and snapshot.get("autonomyRun"):print("Stop active AI with F9 first.")
                        else:print("Backup:",reset_memory())
            elif choice=="5":memory_view()
            elif choice=="6":choose_models()
            elif choice=="7":dependencies(updates=True)
            elif choice=="8":
                p=logpaths.research_root()
                p.mkdir(parents=True,exist_ok=True)
                os.startfile(str(p))
            elif choice=="10":
                import learning
                running=ai_process is not None and ai_process.poll() is None
                learning.menu(running)
            elif choice=="11":
                value=input("Log path (Enter = latest): ").strip().strip('"')
                replay_audit.main(["--table",value] if value else ["--table"])
            elif choice=="9":
                if (oneclick.ROOT/"tests").is_dir():
                    subprocess.run([sys.executable,"-u",str(oneclick.ROOT/"offline_tests.py"),"--coverage"],cwd=oneclick.ROOT)
                else:quick_check()
            elif choice=="12":
                setup_assistant.run(sys.modules[__name__])
            elif choice=="13":
                if oneclick.processes()&oneclick.GAME_EXES:print("Close game and SMAPI first.")
                else:
                    with oneclick.single_launcher():
                        setup_assistant.choose_game(sys.modules[__name__],change=True)
            else:print("Invalid menu choice.")
        except (OSError,RuntimeError,ValueError,subprocess.SubprocessError) as e:print("Operation unavailable:",e)
        except KeyboardInterrupt:print("\nCancelled, returning to menu.")
        if choice!="10":console_ui.pause()
if __name__=="__main__":raise SystemExit(main())
