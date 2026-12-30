"""Discover the installed Windows game, never search or modify its saved games."""
from __future__ import annotations

import json
import os
from pathlib import Path
import re
import tempfile


def local_root():
    return Path(os.environ.get("LOCALAPPDATA", str(Path.home()))) / "StardewLocalAgent"


def settings_file():
    return local_root() / "Settings" / "game.json"


def valid_game(path):
    return (path / "Stardew Valley.exe").is_file() and (path / "Stardew Valley.dll").is_file()


def saved_path():
    try:
        data = json.loads(settings_file().read_text(encoding="utf-8-sig"))
        value = data.get("game_path")
        return Path(value) if isinstance(value, str) and Path(value).is_absolute() else None
    except (OSError, ValueError, AttributeError):
        return None


def save_path(path):
    path = Path(path).expanduser().resolve()
    if not valid_game(path):
        raise ValueError("Select the game folder containing Stardew Valley.exe and Stardew Valley.dll.")
    dst = settings_file()
    dst.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile(mode="w", encoding="utf-8", dir=dst.parent, delete=False) as fp:
        tmp = Path(fp.name)
        json.dump({"game_path": str(path)}, fp, indent=2)
    try:
        os.replace(tmp, dst)
    finally:
        tmp.unlink(missing_ok=True)
    return path


def parse_library_folders(text):
    # Both modern Steam libraryfolders.vdf and older numbered values.
    result = []
    for key, value in re.findall(r'"([^"\r\n]+)"\s*"((?:\\.|[^"\\])*)"', text):
        if key.casefold() == "path" or key.isdecimal() and ("\\\\" in value or "/" in value):
            result.append(Path(value.replace("\\\\", "\\")))
    return result


def registry_paths():
    steam, games = [], []
    if os.name != "nt":
        return steam, games
    import winreg
    for hive in (winreg.HKEY_CURRENT_USER, winreg.HKEY_LOCAL_MACHINE):
        for key, name in ((r"Software\Valve\Steam", "SteamPath"),
                          (r"Software\Valve\Steam", "InstallPath"),
                          (r"Software\WOW6432Node\Valve\Steam", "InstallPath")):
            try:
                with winreg.OpenKey(hive, key) as handle:
                    val, _ = winreg.QueryValueEx(handle, name)
                if isinstance(val, str) and val:
                    steam.append(Path(val))
            except OSError:
                pass
        for key in (r"Software\Microsoft\Windows\CurrentVersion\Uninstall",
                    r"Software\WOW6432Node\Microsoft\Windows\CurrentVersion\Uninstall"):
            try:
                with winreg.OpenKey(hive, key) as handle:
                    for i in range(winreg.QueryInfoKey(handle)[0]):
                        try:
                            with winreg.OpenKey(handle, winreg.EnumKey(handle, i)) as entry:
                                name, _ = winreg.QueryValueEx(entry, "DisplayName")
                                if isinstance(name, str) and name.casefold().startswith("stardew valley"):
                                    val, _ = winreg.QueryValueEx(entry, "InstallLocation")
                                    if isinstance(val, str) and val:
                                        games.append(Path(val))
                        except OSError:
                            continue
            except OSError:
                pass
    return steam, games


def discover(steam_roots=None, extra_games=None):
    if steam_roots is None:
        steam_roots, registry_games = registry_paths()
        extra_games = list(extra_games or []) + registry_games
        for env in ("ProgramFiles(x86)", "ProgramFiles"):
            if os.environ.get(env):
                steam_roots.append(Path(os.environ[env]) / "Steam")
    libraries = list(steam_roots)
    for steam in steam_roots:
        try:
            libraries += parse_library_folders((steam / "steamapps" / "libraryfolders.vdf").read_text(encoding="utf-8-sig", errors="replace"))
        except OSError:
            pass
    candidates = list(extra_games or [])
    for lib in libraries:
        common = lib / "steamapps" / "common"
        candidates.append(common / "Stardew Valley")
        try:
            text = (lib / "steamapps" / "appmanifest_413150.acf").read_text(encoding="utf-8-sig", errors="replace")
            match = re.search(r'"installdir"\s*"([^"\\/]+)"', text, re.I)
            if match and match.group(1) not in (".", ".."):
                candidates.append(common / match.group(1))
        except OSError:
            pass
    result = {}
    for candidate in candidates:
        try:
            p = Path(candidate).resolve()
            if valid_game(p):
                result.setdefault(os.path.normcase(str(p)), p)
        except OSError:
            continue
    return sorted(result.values(), key=lambda p: str(p).casefold())


def current():
    # An unavailable explicitly configured folder never silently changes games.
    saved = saved_path()
    if saved is not None:
        return saved
    choices = discover()
    return choices[0] if len(choices) == 1 else local_root() / "UnconfiguredGame"
