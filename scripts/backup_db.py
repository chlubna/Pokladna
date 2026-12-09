#!/usr/bin/env python3
"""Samostatný skript pro pravidelnou online zálohu SQLite databáze (+ upload přes rclone)."""

from __future__ import annotations

import shutil
import subprocess
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from pokladna.db import Database
from pokladna.outbox import RCLONE_REMOTE, sync_gdrive_backups


def main() -> int:
    db = Database()
    info = db.create_backup()
    backup_path = Path(info["path"])
    print(f"Záloha vytvořena: {backup_path} ({info['size_bytes']} B)")
    res = sync_gdrive_backups(db, backup_path.parent)
    if res.get("skipped"):
        print(f"Off-site upload přeskočen ({res.get('reason')}).")
    elif res.get("ok"):
        print(f"Off-site zálohy synchronizovány do {RCLONE_REMOTE}/")
    else:
        print(f"VAROVÁNÍ: Upload záloh na {RCLONE_REMOTE} selhal (zařazeno k opakování): {res.get('error')}", file=sys.stderr)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
