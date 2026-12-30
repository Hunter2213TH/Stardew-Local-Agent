"""Stage a clean, manifest-checked player release next to prior versions.
No Git, no modification of user saves, logs, memory, or old source folders.
"""
from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path, PurePosixPath
import re
import shutil
import subprocess
import sys
import tempfile

import game_install
import release

ROOT = Path(__file__).resolve().parent
MANIFEST = "release_manifest.json"


def digest(path):
    with path.open("rb") as fp:
        return hashlib.file_digest(fp, "sha256").hexdigest() if hasattr(hashlib, "file_digest") else hashlib.sha256(fp.read()).hexdigest()


def inventory(root):
    doc = json.loads((root / MANIFEST).read_text(encoding="utf-8"))
    if doc.get("format") != 1 or not re.fullmatch(r"\d+\.\d+\.\d+", doc.get("version", "")):
        raise ValueError("Invalid release manifest")
    files = doc.get("files")
    if not isinstance(files, dict) or not 10 <= len(files) <= 400:
        raise ValueError("Invalid release inventory")
    for name, record in files.items():
        p = PurePosixPath(name)
        if (p.is_absolute() or not p.parts or p.as_posix() != name or
                ".." in p.parts or "\\" in name or ":" in name or name == MANIFEST or
                not isinstance(record, dict) or not re.fullmatch(r"[0-9a-f]{64}", record.get("sha256", ""))):
            raise ValueError("Unsafe release inventory entry")
        src = root / name
        if not src.resolve().is_relative_to(root.resolve()) or src.is_symlink() or not src.is_file():
            raise ValueError("Missing or unsafe file: " + name)
        if src.stat().st_size != record.get("size") or digest(src) != record["sha256"]:
            raise ValueError("Release file did not match manifest: " + name)
    required = {"RUN_AGENT.bat", "install_release.py", "launcher_menu.py", "mod/StardewLocalAgent.csproj",
                "mod/manifest.json", "data/wiki_facts.sqlite3", "release.py"}
    if not required <= files.keys():
        raise ValueError("Incomplete release manifest")
    return doc


def atomic_text(path, content):
    path.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile(mode="w", encoding="utf-8", dir=path.parent, delete=False, newline="") as fp:
        tmp = Path(fp.name)
        fp.write(content)
    try:
        os.replace(tmp, path)
    finally:
        tmp.unlink(missing_ok=True)


def install_payload(source, app):
    doc = inventory(source)
    version = doc["version"]
    app = app.resolve()
    versions = app / "versions"
    versions.mkdir(parents=True, exist_ok=True)
    dest = versions / version
    if not dest.resolve().is_relative_to(app):
        raise ValueError("Unsafe installation destination")
    pointer = app / "current.json"
    if pointer.exists():
        current = json.loads(pointer.read_text(encoding="utf-8"))
        old_version = current.get("version", "")
        if not re.fullmatch(r"\d+\.\d+\.\d+", old_version):
            raise ValueError("Invalid managed installation marker")
        if tuple(map(int, old_version.split("."))) > tuple(map(int, version.split("."))):
            newer = versions / old_version
            if inventory(newer)["version"] != old_version:
                raise ValueError("Newer installation does not match its marker")
            return newer
    elif (app / "RUN_AGENT.bat").exists():
        raise ValueError("Unmanaged launcher present. Choose another location; nothing overwritten.")
    if dest.exists():
        if inventory(dest) != doc:
            raise ValueError("Existing same-version installation differs; no files replaced.")
    else:
        # Staging is private; failure never leaves a partially installed version.
        stage = Path(tempfile.mkdtemp(prefix=".install-", dir=versions))
        try:
            for name in doc["files"]:
                out = stage / name
                out.parent.mkdir(parents=True, exist_ok=True)
                shutil.copy2(source / name, out)
            shutil.copy2(source / MANIFEST, stage / MANIFEST)
            if inventory(stage) != doc:
                raise ValueError("Copied release verification failed")
            stage.rename(dest)
        finally:
            if stage.exists():
                shutil.rmtree(stage)
    # Publish the stable launcher only after complete verification.
    atomic_text(pointer, json.dumps({"version": version}, indent=2))
    atomic_text(app / "RUN_AGENT.bat", '@echo off\r\ncall "%~dp0versions\\' + version + '\\RUN_AGENT.bat"\r\nexit /b %errorlevel%\r\n')
    return dest


def migrate_model_settings(root, legacy=None):
    dst = root / "Settings" / "brain_config.json"
    if dst.exists():
        return False
    # Read only the explicitly selected legacy config, not old source or memory.
    source = legacy if legacy is not None else ROOT / "brain_config.json"
    try:
        doc = json.loads(source.read_text(encoding="utf-8-sig"))
        if doc.get("profile") not in ("balanced", "strong", "compact"):
            raise ValueError("Unknown model profile")
    except (OSError, ValueError, AttributeError):
        doc = {"profile": "balanced", "auto_download": True, "structured_logs": False}
    clean = {"profile": doc["profile"], "auto_download": doc.get("auto_download", True) is True,
             "structured_logs": doc.get("structured_logs", False) is True}
    atomic_text(dst, json.dumps(clean, indent=2))
    return True


def desktop_shortcut(app):
    """Optional user-scoped shortcut; never overwrite an unrelated shortcut."""
    script = (
        "$desktop=[Environment]::GetFolderPath('DesktopDirectory'); "
        "if (-not (Test-Path -LiteralPath $desktop)) { exit 2 }; "
        "$path=Join-Path $desktop 'Stardew Local Agent.lnk'; "
        "$shell=New-Object -ComObject WScript.Shell; "
        "$shortcut=$shell.CreateShortcut($path); "
        "if ((Test-Path -LiteralPath $path) -and $shortcut.TargetPath -ne $env:SLA_LAUNCHER) { exit 3 }; "
        "$shortcut.TargetPath=$env:SLA_LAUNCHER; "
        "$shortcut.WorkingDirectory=Split-Path -Parent $env:SLA_LAUNCHER; $shortcut.Save()"
    )
    try:
        result = subprocess.run(["powershell.exe","-NoProfile","-Command",script],
                                env={**os.environ,"SLA_LAUNCHER":str(app/"RUN_AGENT.bat")},
                                timeout=20,check=False)
        return result.returncode==0
    except (OSError,subprocess.SubprocessError):
        return False


def main():
    if not (ROOT / MANIFEST).exists():
        # Developer checkout: no managed copy required.
        return subprocess.call([sys.executable, str(ROOT / "launcher_menu.py")], cwd=ROOT)
    if os.name != "nt":
        print("This player installer is for Windows.")
        return 1
    data = game_install.local_root()
    app = data / "App"
    try:
        doc = inventory(ROOT)
        if doc["version"] != release.VERSION:
            raise ValueError("Release version mismatch")
        expected = app / "versions" / doc["version"]
        first_install = not (app / "current.json").is_file()
        if ROOT.resolve() == expected.resolve():
            dest = ROOT
        else:
            if not expected.exists():
                print("Install/update Stardew Local Agent:", release.VERSION)
                print("Location:", app)
                print("No Git required. Existing saves, memory and old folders stay untouched.")
                if input("Install these application files? [y/N]: ").strip().lower() not in ("y", "yes"):
                    return 0
            dest = install_payload(ROOT, app)
        cfg = data / "Settings" / "brain_config.json"
        if not cfg.exists():
            legacy = Path(r"C:\StardewLocalAgent\brain_config.json")
            use_legacy = legacy.is_file() and input("Keep model settings from the old C:\\StardewLocalAgent? [y/N]: ").strip().lower() in ("y", "yes")
            migrate_model_settings(data, legacy if use_legacy else None)
        if first_install and input("Create a desktop shortcut? [y/N]: ").strip().lower() in ("y","yes"):
            print("Desktop shortcut created." if desktop_shortcut(app) else "Shortcut unavailable; use the installed launcher path below.")
        env = {**os.environ, "STARDEW_AGENT_MANAGED": "1", "PYTHONDONTWRITEBYTECODE": "1"}
        print("Installed launcher:", app / "RUN_AGENT.bat", flush=True)
        # No auto-launch of the game or AI. One guided setup if not completed.
        flags = ["--first-setup"] if first_install or not (data / "Settings" / "setup_complete.json").exists() else []
        return subprocess.call([sys.executable, str(dest / "launcher_menu.py"), *flags], cwd=dest, env=env)
    except (OSError, ValueError, RuntimeError, KeyError, TypeError) as exc:
        print("Setup paused:", exc)
        print("No existing game or memory files were removed. If this is a modified same-version App folder, keep a copy and use a clean release.")
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
