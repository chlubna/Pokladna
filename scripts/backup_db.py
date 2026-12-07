#!/usr/bin/env python3
"""Samostatný skript pro pravidelnou online zálohu SQLite databáze."""

from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from pokladna.db import Database


def main() -> int:
    db = Database()
    info = db.create_backup()
    print(f"Záloha vytvořena: {info['path']} ({info['size_bytes']} B)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
