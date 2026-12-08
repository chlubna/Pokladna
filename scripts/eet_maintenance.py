#!/usr/bin/env python3
"""Denní údržba EET 2.0: doposlání fronty, kontrola 24h alertu a automatická obnova certifikátu."""

from __future__ import annotations

import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from pokladna.db import Database
from pokladna.eet.service import EetService


def main() -> int:
    db = Database()
    svc = EetService(db)
    queue_res = svc.process_queue_once(limit=100)
    maint_res = svc.check_alerts_and_maintenance()
    print(json.dumps({"queue": queue_res, "maintenance": maint_res}, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
