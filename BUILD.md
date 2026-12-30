# Build instructions
1. On Windows, install a legitimate copy of Stardew Valley 1.6.15 and SMAPI >= 4.5.2. Install Python 3.12 (recommended; launcher accepts 3.10–3.15) and .NET SDK 8. The project targets net6.0 and references Pathoschild.Stardew.ModBuildConfig 4.4.0 from NuGet.
2. Extract the source tree. Open a terminal in its root. Set the actual game directory in the following example:

```powershell
$game = 'D:\SteamLibrary\steamapps\common\Stardew Valley'
dotnet build .\mod\StardewLocalAgent.csproj -c Release "-p:GamePath=$game"
```

This mirrors the build invocation in oneclick.py. ModBuildConfig handles game references and deployment according to its configuration. Check the build output and the game's Mods directory for the bridge manifest (UniqueID LocalAgent.StardewBridge). No precompiled bridge is included in the original player ZIP.
3. Alternatively, run RUN_AGENT.bat and follow the setup wizard, which offers to build/install the bridge if needed. Python code runs from source; Ollama is required for model inference.
4. Launch SMAPI and load a single-player save, then select Start AI. Use F9 to stop. Build and gameplay have not been independently executed for this review package.
