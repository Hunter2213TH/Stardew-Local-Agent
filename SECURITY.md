# Security and privacy review notes
This is experimental Windows game automation software, not a security-certified product.

- RUN_AGENT.bat detects Python and offers installation via winget (Python.Python.3.12). launcher_menu.py offers .NET SDK 8 and Ollama via winget, and retrieves SMAPI release information from the official Pathoschild GitHub repository. Setup prompts for consent; brain_config.json also has auto_download enabled by default, which should be reviewed for runtime behavior.
- oneclick.py invokes dotnet build and communicates with Ollama at 127.0.0.1:11434. inference.py restricts its chat request URL to the local endpoint. learning.py supports optional Wiki research. Initial dependencies and models require internet access.
- install_release.py installs under %LOCALAPPDATA%\StardewLocalAgent\App and can invoke PowerShell to create an optional desktop shortcut. launcher_menu.py uses PowerShell for DLL version inspection. The C# bridge includes named-pipe state transport and game automation.
- Settings and AI memory are stored locally under %LOCALAPPDATA%\StardewLocalAgent. Research logs are stored under Documents\StardewLocalAgent\ResearchLogs. The original README states no automatic log upload; this is not an independently verified guarantee. Logs may contain names, paths or save identifiers. Back up saves; autonomous play changes game state.
- release_manifest.json checks file consistency, not publisher authenticity. Do not disable antivirus or bypass Nexus quarantine. Report suspected issues to the maintainer via the Nexus mod page.

Review scope: archive inventory, manifest hashes and selected source files; no full security audit, antivirus scan, Windows execution or network monitoring performed.
