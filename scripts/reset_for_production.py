#!/usr/bin/env python3
"""Jednorázový skript pro čistý start před ostrým provozem v květinářství.

Vymaže veškeré zkušební transakční tabulky (doklady, položky, DPH souhrny,
Z-uzávěrky, tiskové logy, EET frontu, frontu online objednávek a auditní log)
a vynuluje jejich čítače.
Veškerá nastavení (`settings`), 4 kategorie (`categories`), PIN, SMTP, e-maily
i EET certifikát zůstanou nedotčené.

Pozn.: Pokud jsou zapnuté online objednávky (`β Objednávky`), je nutné před
znovu spuštěním služby vymazat testovací záznamy také v Cloudflare D1 databázi
`kvetinarstvi-orders` (`DELETE FROM orders;`), jinak se při dalším syncu
stáhnou zpět do pokladny.

Před vymazáním vždy vytvoří kompletní zálohu databáze.

Použití (na Debianu, ideálně při zastavené službě pokladna.service):
    sudo systemctl stop pokladna.service
    /opt/pokladna/venv/bin/python /opt/pokladna/app/scripts/reset_for_production.py --yes-wipe-test-data
    sudo systemctl start pokladna.service
"""

from __future__ import annotations

import argparse
import sqlite3
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from pokladna.db import Database

DELETE_TRIGGERS = (
    "trg_receipts_no_delete",
    "trg_receipt_items_no_delete",
    "trg_receipt_vat_no_delete",
    "trg_z_reports_no_delete",
    "trg_audit_log_no_delete",
)

TABLES_TO_WIPE = (
    "eet_submissions",
    "receipt_vat_summary",
    "receipt_items",
    "payment_attempts",
    "receipts",
    "z_reports",
    "print_log",
    "audit_log",
    "email_outbox",
    "orders",
)

TRANSIENT_SETTINGS_TO_RESET = (
    "stats_last_monthly_sent",
    "stats_last_yearly_sent",
    "eet_last_queue_alert_at",
    "eet_last_cert_alert_at",
    "gdrive_failed_since_utc",
    "gdrive_last_error",
    "gdrive_next_retry_at_utc",
    "orders_last_sync_at",
    "orders_last_sync_error",
)


def main() -> int:
    parser = argparse.ArgumentParser(description="Čistý start databáze pokladny před ostrým provozem.")
    parser.add_argument(
        "--yes-wipe-test-data",
        action="store_true",
        help="Potvrzení, že opravdu chcete smazat zkušební doklady a uzávěrky.",
    )
    args = parser.parse_args()

    if not args.yes_wipe_test_data:
        print(
            "CHYBA: Pro provedení čistého startu musíte přidat přepínač --yes-wipe-test-data.\n"
            "Doporučeno spouštět při zastavené službě: sudo systemctl stop pokladna.service",
            file=sys.stderr,
        )
        return 2

    db = Database()
    backup = db.create_backup()
    print(f"Bezpečnostní záloha vytvořena: {backup['path']} ({backup['size_bytes']} B)")

    conn = sqlite3.connect(str(db.db_path), timeout=30.0)
    try:
        conn.execute("PRAGMA foreign_keys = OFF;")
        with conn:
            for trg in DELETE_TRIGGERS:
                conn.execute(f"DROP TRIGGER IF EXISTS {trg};")
            for tbl in TABLES_TO_WIPE:
                deleted = conn.execute(f"DELETE FROM {tbl};").rowcount
                print(f"  Smazáno z {tbl}: {deleted} záznamů")
            placeholders = ",".join("?" for _ in TABLES_TO_WIPE)
            conn.execute(
                f"DELETE FROM sqlite_sequence WHERE name IN ({placeholders});",
                TABLES_TO_WIPE,
            )
            for key in TRANSIENT_SETTINGS_TO_RESET:
                conn.execute("UPDATE settings SET value = '' WHERE key = ?;", (key,))
                print(f"  Vynulován stavový klíč settings.{key}")
        conn.execute("VACUUM;")
    finally:
        conn.close()

    # Znovu inicializuje schéma včetně všech triggerů neměnnosti
    Database(db_path=db.db_path, backup_dir=db.backup_dir)
    print("Hotovo! Transakční data jsou čistá, triggery neměnnosti obnoveny, nastavení zachováno.")
    print("POZOR: Před startem vyčistěte také cloudovou D1 tabulku `orders` v Cloudflare (`kvetinarstvi-orders`), jinak se testovací objednávky stáhnou zpět!")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
