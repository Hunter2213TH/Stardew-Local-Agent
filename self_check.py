"""Read-only portable release check; no game input, network, models or saves."""
from __future__ import annotations

import contextlib
import importlib
import json
import os
from pathlib import Path
import sqlite3
import sys
import tempfile
from unittest.mock import patch

import install_release
import release

ROOT = Path(__file__).resolve().parent


def main():
    print("Application health check (no game control, no network).")
    try:
        if (ROOT / install_release.MANIFEST).is_file():
            manifest = install_release.inventory(ROOT)
            if manifest["version"] != release.VERSION:
                raise ValueError("Release version mismatch")
            print("OK: managed payload hashes", len(manifest["files"]))
        for path in ROOT.glob("*.py"):
            compile(path.read_bytes(), str(path), "exec")
        print("OK: Python source compilation")
        with contextlib.closing(sqlite3.connect((ROOT / "data/wiki_facts.sqlite3").resolve().as_uri() + "?mode=ro", uri=True)) as db:
            if db.execute("PRAGMA quick_check").fetchone()[0] != "ok":
                raise ValueError("Wiki database integrity check failed")
            count = db.execute("SELECT COUNT(*) FROM facts").fetchone()[0]
        if count <= 0:
            raise ValueError("Knowledge database is empty")
        print("OK: local knowledge database;", count, "facts")
        manifest = json.loads((ROOT / "mod/manifest.json").read_text(encoding="utf-8"))
        if manifest["Version"] != release.BRIDGE_VERSION:
            raise ValueError("Bridge source version mismatch")
        print("OK: bridge source manifest", manifest["Version"])
        with tempfile.TemporaryDirectory(prefix="sla_health_") as tmp:
            with patch.dict(os.environ, {"LOCALAPPDATA": tmp, "APPDATA": tmp, "STARDEW_AGENT_MANAGED": "1"}):
                with patch("socket.create_connection",side_effect=OSError("Health check is offline")),patch(
                        "socket.socket.connect",side_effect=OSError("Health check is offline")):
                    for name in ("agent", "observer", "oneclick", "learning", "game_data", "launcher_menu"):
                        importlib.import_module(name)
        print("OK: core runtime imports")
        print("PASS: application is intact. This is not a live game or full regression test.")
        return 0
    except (OSError,ValueError,RuntimeError,sqlite3.Error,SyntaxError,ImportError,KeyError,TypeError) as e:
        print("FAILED:",e)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
