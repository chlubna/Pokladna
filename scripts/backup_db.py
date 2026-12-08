#!/usr/bin/env python3
"""Samostatný skript pro pravidelnou online zálohu SQLite databáze (+ upload přes rclone)."""

from __future__ import annotations

import shutil
import subprocess
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from pokladna.db import Database

RCLONE_REMOTE = "gdrive:Pokladna-Backups"
RCLONE_RETENTION_DAYS = 90


def sync_to_gdrive(backups_dir: Path) -> None:
    rclone_bin = shutil.which("rclone")
    if not rclone_bin:
        print("rclone není nainstalovaný – přeskakuji off-site upload.")
        return

    remotes = subprocess.run(
        [rclone_bin, "listremotes"],
        capture_output=True,
        text=True,
        timeout=15,
    )
    if remotes.returncode != 0 or "gdrive:" not in remotes.stdout.splitlines():
        print("rclone remote 'gdrive:' není nakonfigurován – přeskakuji off-site upload.")
        return

    copy_res = subprocess.run(
        [
            rclone_bin,
            "copy",
            str(backups_dir),
            RCLONE_REMOTE,
            "--include",
            "pokladna_*.db",
        ],
        capture_output=True,
        text=True,
        timeout=180,
    )
    if copy_res.returncode != 0:
        print(
            f"VAROVÁNÍ: Upload záloh na {RCLONE_REMOTE} selhal: {copy_res.stderr.strip()}",
            file=sys.stderr,
        )
        return

    print(f"Off-site zálohy synchronizovány do {RCLONE_REMOTE}/")

    del_res = subprocess.run(
        [
            rclone_bin,
            "delete",
            "--min-age",
            f"{RCLONE_RETENTION_DAYS}d",
            RCLONE_REMOTE,
        ],
        capture_output=True,
        text=True,
        timeout=60,
    )
    if del_res.returncode != 0:
        print(
            f"VAROVÁNÍ: Mazání starých záloh na {RCLONE_REMOTE} selhalo: {del_res.stderr.strip()}",
            file=sys.stderr,
        )


def main() -> int:
    db = Database()
    info = db.create_backup()
    backup_path = Path(info["path"])
    print(f"Záloha vytvořena: {backup_path} ({info['size_bytes']} B)")
    sync_to_gdrive(backup_path.parent)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
