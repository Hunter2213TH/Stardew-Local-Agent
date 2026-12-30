STARDEW LOCAL AGENT 2.7.0 BETA — EASY SETUP

Experimental local autonomous AI for Stardew Valley single-player.
Target tested project configuration: Windows, Stardew Valley 1.6.15,
SMAPI >= 4.5.2, bridge source version 2.6.0.
This is a source installer, not a prebuilt SMAPI DLL. Real Windows install
and gameplay validation are still needed before a public release.

INSTALL
1. Back up your save. Stop any old agent with F9, close the game, SMAPI
   and the old launcher.
2. Extract the entire player ZIP to a new folder. Run RUN_AGENT.bat.
3. If Python is missing, approve official Python 3.12 via winget, or
   install Python manually from python.org and reopen the launcher.
4. Approve the managed local installation. No Git or previous release is
   required. Optionally migrate old model preferences and create a
   desktop shortcut. Your old folder, AI memory and game saves are kept.
5. Follow first-run setup. The wizard detects Steam libraries; if
   ambiguous, choose one or paste the real game installation folder.
   It checks SMAPI and the bridge, offers .NET SDK only if a build is
   needed, and offers Ollama and selected model downloads with consent.
6. On Setup complete, select 2 Open Game (SMAPI only), load a
   single-player save, then select 3 Start AI. Keep the game focused.
   F9 stops the agent. Game/SMAPI and AI use separate consoles.

Afterward, use the desktop shortcut or:
%LOCALAPPDATA%\StardewLocalAgent\App\RUN_AGENT.bat
Option 12 resumes setup/repair. Option 13 changes the game folder.
Option 9 checks application integrity; it is not the full developer suite.

MODEL PRESETS
Compact: Qwen2.5 3B shared between both roles (lower VRAM).
Balanced: Qwen2.5 7B strategist + 3B reflex.
Strong: Qwen3 8B strategist + Qwen2.5 3B reflex.
Actual memory and speed depend on the model and context. Downloads can
require several GB. No paid server is needed. Internet is needed for
initial missing dependencies, model downloads, and optional web study.

FILES & PRIVACY
Application: %LOCALAPPDATA%\StardewLocalAgent\App
Settings: %LOCALAPPDATA%\StardewLocalAgent\Settings
AI memory: %LOCALAPPDATA%\StardewLocalAgent (outside App)
Research logs: Windows Documents\StardewLocalAgent\ResearchLogs
Game saves: untouched by the installer. Backup before autonomous play.
No automatic log upload to the developer. Do not publish private logs
without checking save identifiers, character names and paths.
Updates install side by side, so no old source files are merged.
The manifest checks file consistency, not publisher authenticity. A
modified same-version app is not overwritten automatically.
To uninstall, exit everything first; remove only the App folder (and
the Desktop shortcut) if no longer needed, and locate the agent's own
SMAPI mod by UniqueID LocalAgent.StardewBridge and remove it separately.
Do not remove the whole data root unless you want to erase saved memory.

PROJECT CREDITS AND LIMITS
Requires your own legitimate Stardew Valley installation; SMAPI by
Pathoschild, local Ollama, and Python. No game assets, external model
weights, SMAPI installers, or third-party mod DLLs are bundled.
The structured reference records cite the Stardew Valley Wiki per row.
They are incomplete factual reference records, supplemented by installed
game data; no claim of a complete Wiki dump.
Project code was produced with substantial AI assistance. Disclose that
fact and check third-party licensing before public distribution.
Do not promise that all game/mod combinations, or all in-game actions,
are supported. Back up saves. This is experimental software.
