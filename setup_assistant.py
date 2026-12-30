"""Resumable first-run wizard. All downloads and installs require consent."""
from __future__ import annotations

import json
from pathlib import Path
import sys

import game_install
import install_release


def choose_game(menu, *, change=False):
    saved = game_install.saved_path()
    if not change and saved is not None and game_install.valid_game(saved):
        menu.oneclick.GAME_DIR = saved
        print("Game:", saved)
        return True
    choices = game_install.discover()
    if not change and len(choices) == 1:
        selected = choices[0]
        print("Detected Stardew Valley:", selected)
        if menu.confirm("Use this game folder?"):
            menu.oneclick.GAME_DIR = game_install.save_path(selected)
            return True
    print("Choose the game folder. Copy its path from Steam > Manage > Browse local files.")
    for i, path in enumerate(choices, 1):
        print(f"  {i}. {path}")
    print("Enter a number, paste a full folder path, or press Enter to cancel.")
    while True:
        raw = input("Game folder: ").strip().strip('"')
        if not raw:
            return False
        selected = choices[int(raw)-1] if raw.isdecimal() and 1 <= int(raw) <= len(choices) else Path(raw)
        if game_install.valid_game(selected):
            menu.oneclick.GAME_DIR = game_install.save_path(selected)
            return True
        print("Folder not found or not Stardew Valley. Select the actual game folder.")


def minimum_smapi(menu):
    if not menu.smapi_ok():
        return False
    minimum = json.loads((menu.oneclick.ROOT / "mod" / "manifest.json").read_text(encoding="utf-8"))["MinimumApiVersion"]
    version = menu.oneclick.version_tuple(menu.smapi_version())
    return bool(version and version >= menu.oneclick.version_tuple(minimum))


def run(menu):
    print("=== FIRST-TIME SETUP / REPAIR ===")
    print("Close game/SMAPI and stop any older AI with F9. Setup never opens a save.")
    if menu.oneclick.processes() & menu.oneclick.GAME_EXES:
        print("Close the game and return using option 12.")
        return False
    if not choose_game(menu):
        return False
    with menu.oneclick.single_launcher():
        # The AI owns the same cross-process lock. Never update while it is armed.
        snapshot = menu.agent.read_state()
        if snapshot and snapshot.get("autonomyRun"):
            print("Stop the active AI with F9 first.")
            return False
        if not minimum_smapi(menu):
            if not menu.install_smapi() or not minimum_smapi(menu):
                print("SMAPI is missing, too old or its version could not be verified. Setup paused.")
                return False
        version, _ = menu.oneclick.installed_bridge(menu.oneclick.GAME_DIR)
        if version > menu.oneclick.BUILD_VERSION:
            print("Newer bridge installed; update the agent to a compatible release.")
            return False
        if version != menu.oneclick.BUILD_VERSION:
            if not menu.dotnet_ok():
                if not menu.winget_change(".NET SDK") or not menu.dotnet_ok():
                    print("Restart launcher after .NET install, then resume option 12.")
                    return False
            if not menu.confirm("Build and install the Stardew Local Agent bridge into this game?"):
                return False
            menu.oneclick.build_bridge(menu.oneclick.GAME_DIR)
        else:
            print("Matching SMAPI bridge already installed; no build required.")
        if not menu.oneclick.ollama_exe() and menu.oneclick.local_tags() is None:
            if not menu.winget_change("Ollama"):
                return False
        if menu.brain.CONFIG.exists():
            print("Current model profile:", menu.brain.settings()["profile"])
            if menu.confirm("Choose another model profile?"):
                menu.choose_models(download=False)
        if not menu.models():
            print("Model setup incomplete. Resume later with option 12 or Choose AI models.")
            return False
        # Read-only inspection of the installed application files and dataset.
        if not menu.quick_check():
            print("Application integrity check failed. Do not start AI.")
            return False
        marker = game_install.local_root() / "Settings" / "setup_complete.json"
        install_release.atomic_text(marker, json.dumps({"game_path": str(menu.oneclick.GAME_DIR),
                                                        "version": menu.release.VERSION}, indent=2))
    print("Setup complete. Select 2 to open the game, load a single-player save, then select 3 to start AI.")
    return True
