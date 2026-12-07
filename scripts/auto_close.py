#!/usr/bin/env python3
"""Automatická půlnoční denní a měsíční Z-uzávěrka."""

from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from pokladna.db import Database


def main() -> int:
    db = Database()
    result = db.run_scheduled_closures()
    print(f"Automatické uzávěrky dokončeny: denní={result['daily']}, měsíční={result['monthly']}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
