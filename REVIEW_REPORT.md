# Original player archive review
SHA-256: `ca7b17e2b2063f29e43df7a1f4a797fe2523cd0e47c411710d6fa0c0f5f23986`

135 entries: 90 Python, 32 C#, 5 text, 5 JSON, 1 BAT, 1 SQLite database, 1 C# project. No DLL, EXE or nested ZIP entries. ZIP CRC checks passed. All 134 manifest-listed SHA-256 hashes matched. Common files between the player and private developer archives were byte-identical. The private archive contains additional tests, fixtures and GitHistory.bundle; these were intentionally excluded from the proposed public repository to avoid publishing private history or logs.

Possible quarantine triggers include the BAT launcher, installer subprocesses, PowerShell shortcut/version commands and game automation. The actual reason is unknown; only Nexus can confirm. No runtime code has been modified. No malware-free claim is made.
