"""SQLite databázová vrstva s WAL režimem, neměnností dokladů a přípravou pro EET 2.0."""

from __future__ import annotations

import gzip
import hashlib
import hmac
import json
import os
import re
import secrets
import shutil
import sqlite3
from contextlib import contextmanager
from datetime import date, datetime, timezone
from pathlib import Path
from typing import Any, Iterator

from .config import (
    ALLOWED_VAT_RATES,
    BACKUP_DIR,
    BACKUP_RETENTION_DAYS,
    DB_PATH,
    DEFAULT_CATEGORIES,
    DEFAULT_PIN,
    DEFAULT_SETTINGS,
    LOCAL_TZ,
    VOUCHER_CATEGORY_ID,
    VOUCHER_CATEGORY_NAME,
)
from .vat import compute_receipt, kc_to_halere

SCHEMA_SQL = """
CREATE TABLE IF NOT EXISTS settings (
    key TEXT PRIMARY KEY,
    value TEXT NOT NULL,
    updated_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS categories (
    id INTEGER PRIMARY KEY CHECK (id BETWEEN 1 AND 4),
    name TEXT NOT NULL,
    vat_rate INTEGER NOT NULL CHECK (vat_rate IN (0, 12, 21)),
    color TEXT NOT NULL,
    sort_order INTEGER NOT NULL,
    updated_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS receipts (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    receipt_no TEXT NOT NULL UNIQUE,
    doc_type TEXT NOT NULL CHECK (doc_type IN ('SALE', 'STORNO')),
    storno_of_id INTEGER REFERENCES receipts(id),
    storno_reason TEXT,
    created_at_utc TEXT NOT NULL,
    created_at_local TEXT NOT NULL,
    business_date TEXT NOT NULL,
    payment_method TEXT NOT NULL CHECK (payment_method IN ('cash', 'card', 'bank_transfer')),
    terminal_status TEXT NOT NULL DEFAULT 'none',
    terminal_ref TEXT,
    subtotal_halere INTEGER NOT NULL,
    item_discount_halere INTEGER NOT NULL DEFAULT 0,
    cart_discount_type TEXT NOT NULL DEFAULT 'none',
    cart_discount_value INTEGER NOT NULL DEFAULT 0,
    cart_discount_halere INTEGER NOT NULL DEFAULT 0,
    total_discount_halere INTEGER NOT NULL DEFAULT 0,
    total_halere INTEGER NOT NULL,
    net_total_halere INTEGER NOT NULL,
    vat_total_halere INTEGER NOT NULL,
    cash_tendered_halere INTEGER,
    cash_change_halere INTEGER,
    voucher_redeemed_halere INTEGER NOT NULL DEFAULT 0,
    cash_paid_halere INTEGER NOT NULL DEFAULT 0,
    card_paid_halere INTEGER NOT NULL DEFAULT 0,
    shop_snapshot_json TEXT NOT NULL,
    payload_sha256 TEXT NOT NULL,
    client_request_id TEXT,
    payment_attempt_id INTEGER,
    card_auth_code TEXT,
    card_masked_pan TEXT,
    card_brand TEXT,
    card_aid TEXT,
    card_tid TEXT,
    order_id INTEGER
);

CREATE TABLE IF NOT EXISTS payment_attempts (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    attempt_uid TEXT NOT NULL UNIQUE,
    client_request_id TEXT,
    kind TEXT NOT NULL DEFAULT 'SALE' CHECK (kind IN ('SALE', 'REFUND')),
    amount_halere INTEGER NOT NULL,
    currency TEXT NOT NULL DEFAULT 'CZK',
    status TEXT NOT NULL DEFAULT 'CREATED' CHECK (status IN ('CREATED', 'PENDING', 'APPROVED', 'DECLINED', 'CANCELLED', 'UNVERIFIED')),
    cart_snapshot_json TEXT,
    receipt_id INTEGER REFERENCES receipts(id),
    auth_code TEXT,
    masked_pan TEXT,
    card_brand TEXT,
    aid TEXT,
    tid TEXT,
    terminal_ref TEXT,
    response_code TEXT,
    response_message TEXT,
    raw_request TEXT,
    raw_response TEXT,
    created_at_utc TEXT NOT NULL,
    updated_at_utc TEXT NOT NULL,
    completed_at_utc TEXT
);

CREATE INDEX IF NOT EXISTS idx_payment_attempts_status
    ON payment_attempts(status);

CREATE INDEX IF NOT EXISTS idx_payment_attempts_client_req
    ON payment_attempts(client_request_id);

CREATE UNIQUE INDEX IF NOT EXISTS idx_receipts_storno_of
    ON receipts(storno_of_id)
    WHERE storno_of_id IS NOT NULL;

CREATE INDEX IF NOT EXISTS idx_receipts_business_date
    ON receipts(business_date);

CREATE INDEX IF NOT EXISTS idx_receipts_created_at_utc
    ON receipts(created_at_utc);

CREATE TABLE IF NOT EXISTS receipt_items (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    receipt_id INTEGER NOT NULL REFERENCES receipts(id),
    category_id INTEGER NOT NULL,
    category_name TEXT NOT NULL,
    vat_rate INTEGER NOT NULL,
    quantity INTEGER NOT NULL,
    unit_price_halere INTEGER NOT NULL,
    subtotal_halere INTEGER NOT NULL,
    discount_type TEXT NOT NULL,
    discount_value INTEGER NOT NULL,
    discount_halere INTEGER NOT NULL,
    cart_discount_share_halere INTEGER NOT NULL DEFAULT 0,
    total_halere INTEGER NOT NULL,
    net_halere INTEGER NOT NULL,
    vat_halere INTEGER NOT NULL,
    custom_name TEXT
);

CREATE INDEX IF NOT EXISTS idx_receipt_items_receipt_id
    ON receipt_items(receipt_id);

CREATE TABLE IF NOT EXISTS receipt_vat_summary (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    receipt_id INTEGER NOT NULL REFERENCES receipts(id),
    vat_rate INTEGER NOT NULL,
    net_halere INTEGER NOT NULL,
    vat_halere INTEGER NOT NULL,
    gross_halere INTEGER NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_receipt_vat_receipt_id
    ON receipt_vat_summary(receipt_id);

CREATE TABLE IF NOT EXISTS z_reports (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    report_no TEXT NOT NULL UNIQUE,
    created_at_utc TEXT NOT NULL,
    created_at_local TEXT NOT NULL,
    period_start_utc TEXT,
    period_end_utc TEXT NOT NULL,
    first_receipt_id INTEGER,
    last_receipt_id INTEGER,
    sale_count INTEGER NOT NULL,
    storno_count INTEGER NOT NULL,
    cash_halere INTEGER NOT NULL,
    card_halere INTEGER NOT NULL,
    total_halere INTEGER NOT NULL,
    net_total_halere INTEGER NOT NULL,
    vat_total_halere INTEGER NOT NULL,
    summary_json TEXT NOT NULL,
    report_kind TEXT NOT NULL DEFAULT 'DAILY',
    period_key TEXT
);

CREATE TABLE IF NOT EXISTS print_log (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    doc_kind TEXT NOT NULL CHECK (doc_kind IN ('RECEIPT', 'X_REPORT', 'Z_REPORT', 'TEST')),
    ref_id INTEGER,
    printed_at_utc TEXT NOT NULL,
    is_copy INTEGER NOT NULL DEFAULT 0,
    driver TEXT NOT NULL,
    status TEXT NOT NULL,
    error_message TEXT,
    preview_text TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS eet_submissions (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    receipt_id INTEGER NOT NULL REFERENCES receipts(id),
    status TEXT NOT NULL DEFAULT 'PENDING' CHECK (status IN ('PENDING', 'DISABLED', 'SENT', 'ERROR')),
    fik TEXT,
    bkp TEXT,
    pkp TEXT,
    created_at_utc TEXT NOT NULL,
    sent_at_utc TEXT,
    response_json TEXT
);

CREATE INDEX IF NOT EXISTS idx_eet_receipt_id ON eet_submissions(receipt_id);

CREATE TABLE IF NOT EXISTS audit_log (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    created_at_utc TEXT NOT NULL,
    created_at_local TEXT NOT NULL,
    event_type TEXT NOT NULL,
    ref_id INTEGER,
    details_json TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS email_outbox (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    kind TEXT NOT NULL,
    label TEXT NOT NULL,
    dedup_key TEXT,
    recipients_json TEXT NOT NULL,
    subject TEXT NOT NULL,
    body_text TEXT NOT NULL,
    body_html TEXT,
    status TEXT NOT NULL DEFAULT 'PENDING' CHECK (status IN ('PENDING', 'SENT', 'CANCELLED')),
    attempt_count INTEGER NOT NULL DEFAULT 0,
    created_at_utc TEXT NOT NULL,
    next_retry_at_utc TEXT,
    sent_at_utc TEXT,
    last_error TEXT
);

CREATE INDEX IF NOT EXISTS idx_email_outbox_status_retry
    ON email_outbox(status, next_retry_at_utc);

CREATE UNIQUE INDEX IF NOT EXISTS idx_email_outbox_dedup
    ON email_outbox(dedup_key)
    WHERE dedup_key IS NOT NULL AND status = 'PENDING';

CREATE TABLE IF NOT EXISTS orders (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    remote_id INTEGER,
    order_code TEXT NOT NULL UNIQUE,
    bouquet_type TEXT NOT NULL,
    bouquet_label TEXT NOT NULL,
    size_code TEXT NOT NULL,
    size_label TEXT NOT NULL,
    size_dims TEXT NOT NULL DEFAULT '',
    color_code TEXT NOT NULL,
    color_label TEXT NOT NULL,
    bouquet_price_kc INTEGER NOT NULL,
    delivery_type TEXT NOT NULL DEFAULT 'pickup',
    delivery_zone TEXT,
    delivery_zone_label TEXT NOT NULL DEFAULT '',
    delivery_price_kc INTEGER NOT NULL DEFAULT 0,
    delivery_address TEXT NOT NULL DEFAULT '',
    total_price_kc INTEGER NOT NULL,
    pickup_date TEXT NOT NULL,
    pickup_time TEXT NOT NULL,
    customer_name TEXT NOT NULL,
    customer_phone TEXT NOT NULL,
    customer_email TEXT NOT NULL,
    note TEXT NOT NULL DEFAULT '',
    busy_level_at_order TEXT NOT NULL DEFAULT 'normal',
    response_estimate_text TEXT NOT NULL DEFAULT '',
    status TEXT NOT NULL DEFAULT 'NEW' CHECK (status IN ('NEW', 'ACCEPTED', 'REJECTED', 'COMPLETED')),
    staff_comment TEXT NOT NULL DEFAULT '',
    ack_email_sent INTEGER NOT NULL DEFAULT 0,
    receipt_id INTEGER REFERENCES receipts(id),
    created_at_utc TEXT NOT NULL,
    updated_at_utc TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_orders_status ON orders(status, id DESC);

-- Triggery zaručující neměnnost vystavených dokladů, položek, uzávěrek a audit logu (EET 2.0)
CREATE TRIGGER IF NOT EXISTS trg_receipts_no_update
BEFORE UPDATE ON receipts
BEGIN
    SELECT RAISE(ABORT, 'Vystavený doklad nelze měnit (použijte storno).');
END;

CREATE TRIGGER IF NOT EXISTS trg_receipts_no_delete
BEFORE DELETE ON receipts
BEGIN
    SELECT RAISE(ABORT, 'Vystavený doklad nelze smazat (použijte storno).');
END;

CREATE TRIGGER IF NOT EXISTS trg_receipt_items_no_update
BEFORE UPDATE ON receipt_items
BEGIN
    SELECT RAISE(ABORT, 'Položky vystaveného dokladu nelze měnit.');
END;

CREATE TRIGGER IF NOT EXISTS trg_receipt_items_no_delete
BEFORE DELETE ON receipt_items
BEGIN
    SELECT RAISE(ABORT, 'Položky vystaveného dokladu nelze smazat.');
END;

CREATE TRIGGER IF NOT EXISTS trg_receipt_vat_no_update
BEFORE UPDATE ON receipt_vat_summary
BEGIN
    SELECT RAISE(ABORT, 'DPH souhrn vystaveného dokladu nelze měnit.');
END;

CREATE TRIGGER IF NOT EXISTS trg_receipt_vat_no_delete
BEFORE DELETE ON receipt_vat_summary
BEGIN
    SELECT RAISE(ABORT, 'DPH souhrn vystaveného dokladu nelze smazat.');
END;

CREATE TRIGGER IF NOT EXISTS trg_z_reports_no_update
BEFORE UPDATE ON z_reports
BEGIN
    SELECT RAISE(ABORT, 'Z-uzávěrku nelze měnit.');
END;

CREATE TRIGGER IF NOT EXISTS trg_z_reports_no_delete
BEFORE DELETE ON z_reports
BEGIN
    SELECT RAISE(ABORT, 'Z-uzávěrku nelze smazat.');
END;

CREATE TRIGGER IF NOT EXISTS trg_audit_log_no_update
BEFORE UPDATE ON audit_log
BEGIN
    SELECT RAISE(ABORT, 'Auditní záznam nelze měnit.');
END;

CREATE TRIGGER IF NOT EXISTS trg_audit_log_no_delete
BEFORE DELETE ON audit_log
BEGIN
    SELECT RAISE(ABORT, 'Auditní záznam nelze smazat.');
END;
"""


def now_timestamps() -> tuple[str, str, str]:
    now_utc = datetime.now(timezone.utc)
    now_local = now_utc.astimezone(LOCAL_TZ)
    return (
        now_utc.isoformat(timespec="seconds"),
        now_local.isoformat(timespec="seconds"),
        now_local.strftime("%Y-%m-%d"),
    )


def hash_pin(pin: str, salt: str | None = None) -> tuple[str, str]:
    if salt is None:
        salt = secrets.token_hex(16)
    dk = hashlib.pbkdf2_hmac("sha256", pin.encode("utf-8"), salt.encode("utf-8"), 120_000)
    return dk.hex(), salt


def verify_pin_hash(pin: str, expected_hash: str, salt: str) -> bool:
    computed, _ = hash_pin(pin, salt)
    return hmac.compare_digest(computed, expected_hash)


def resolve_payment_split(row: Any) -> tuple[int, int, int]:
    """Vrátí (cash_paid_halere, card_paid_halere, voucher_redeemed_halere) i pro staré záznamy před migrací."""
    v = int(row["voucher_redeemed_halere"] or 0) if "voucher_redeemed_halere" in row.keys() else 0
    c = int(row["cash_paid_halere"] or 0) if "cash_paid_halere" in row.keys() else 0
    k = int(row["card_paid_halere"] or 0) if "card_paid_halere" in row.keys() else 0
    if v != 0 or c != 0 or k != 0:
        return c, k, v
    total = int(row["total_halere"] or 0)
    if row["payment_method"] == "cash":
        return total, 0, 0
    return 0, total, 0


class Database:
    def __init__(self, db_path: Path = DB_PATH, backup_dir: Path = BACKUP_DIR) -> None:
        self.db_path = Path(db_path)
        self.backup_dir = Path(backup_dir)
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self.backup_dir.mkdir(parents=True, exist_ok=True)
        self.init_db()

    def connect(self) -> sqlite3.Connection:
        conn = sqlite3.connect(str(self.db_path), timeout=10.0, isolation_level=None)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA journal_mode=WAL;")
        conn.execute("PRAGMA synchronous=FULL;")
        conn.execute("PRAGMA foreign_keys=ON;")
        conn.execute("PRAGMA busy_timeout=5000;")
        return conn

    @contextmanager
    def transaction(self) -> Iterator[sqlite3.Connection]:
        conn = self.connect()
        try:
            conn.execute("BEGIN IMMEDIATE;")
            yield conn
            if conn.in_transaction:
                conn.execute("COMMIT;")
        except Exception:
            if conn.in_transaction:
                conn.execute("ROLLBACK;")
            raise
        finally:
            conn.close()

    @contextmanager
    def read(self) -> Iterator[sqlite3.Connection]:
        conn = self.connect()
        try:
            yield conn
        finally:
            conn.close()

    def _migrate_receipts_check_constraint(self, conn: sqlite3.Connection) -> None:
        """Jednorázová bezpečná přestavba tabulky receipts pro rozšíření CHECK na 'bank_transfer'."""
        cols_list = [
            "id", "receipt_no", "doc_type", "storno_of_id", "storno_reason",
            "created_at_utc", "created_at_local", "business_date",
            "payment_method", "terminal_status", "terminal_ref",
            "subtotal_halere", "item_discount_halere",
            "cart_discount_type", "cart_discount_value", "cart_discount_halere",
            "total_discount_halere", "total_halere", "net_total_halere", "vat_total_halere",
            "cash_tendered_halere", "cash_change_halere",
            "voucher_redeemed_halere", "cash_paid_halere", "card_paid_halere",
            "shop_snapshot_json", "payload_sha256", "client_request_id",
            "payment_attempt_id", "card_auth_code", "card_masked_pan",
            "card_brand", "card_aid", "card_tid", "order_id",
        ]
        cols_csv = ", ".join(cols_list)
        conn.execute("PRAGMA foreign_keys = OFF;")
        conn.execute("PRAGMA legacy_alter_table = ON;")
        try:
            conn.execute("BEGIN IMMEDIATE;")
            conn.execute("DROP TRIGGER IF EXISTS trg_receipts_no_update;")
            conn.execute("DROP TRIGGER IF EXISTS trg_receipts_no_delete;")
            conn.execute("ALTER TABLE receipts RENAME TO receipts_legacy_migr;")
            conn.execute(
                """
                CREATE TABLE receipts (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    receipt_no TEXT NOT NULL UNIQUE,
                    doc_type TEXT NOT NULL CHECK (doc_type IN ('SALE', 'STORNO')),
                    storno_of_id INTEGER REFERENCES receipts(id),
                    storno_reason TEXT,
                    created_at_utc TEXT NOT NULL,
                    created_at_local TEXT NOT NULL,
                    business_date TEXT NOT NULL,
                    payment_method TEXT NOT NULL CHECK (payment_method IN ('cash', 'card', 'bank_transfer')),
                    terminal_status TEXT NOT NULL DEFAULT 'none',
                    terminal_ref TEXT,
                    subtotal_halere INTEGER NOT NULL,
                    item_discount_halere INTEGER NOT NULL DEFAULT 0,
                    cart_discount_type TEXT NOT NULL DEFAULT 'none',
                    cart_discount_value INTEGER NOT NULL DEFAULT 0,
                    cart_discount_halere INTEGER NOT NULL DEFAULT 0,
                    total_discount_halere INTEGER NOT NULL DEFAULT 0,
                    total_halere INTEGER NOT NULL,
                    net_total_halere INTEGER NOT NULL,
                    vat_total_halere INTEGER NOT NULL,
                    cash_tendered_halere INTEGER,
                    cash_change_halere INTEGER,
                    voucher_redeemed_halere INTEGER NOT NULL DEFAULT 0,
                    cash_paid_halere INTEGER NOT NULL DEFAULT 0,
                    card_paid_halere INTEGER NOT NULL DEFAULT 0,
                    shop_snapshot_json TEXT NOT NULL,
                    payload_sha256 TEXT NOT NULL,
                    client_request_id TEXT,
                    payment_attempt_id INTEGER,
                    card_auth_code TEXT,
                    card_masked_pan TEXT,
                    card_brand TEXT,
                    card_aid TEXT,
                    card_tid TEXT,
                    order_id INTEGER
                );
                """
            )
            conn.execute(f"INSERT INTO receipts ({cols_csv}) SELECT {cols_csv} FROM receipts_legacy_migr;")
            conn.execute("DROP TABLE receipts_legacy_migr;")
            conn.execute("CREATE UNIQUE INDEX IF NOT EXISTS idx_receipts_storno_of ON receipts(storno_of_id) WHERE storno_of_id IS NOT NULL;")
            conn.execute("CREATE INDEX IF NOT EXISTS idx_receipts_business_date ON receipts(business_date);")
            conn.execute("CREATE INDEX IF NOT EXISTS idx_receipts_created_at_utc ON receipts(created_at_utc);")
            conn.execute(
                """
                CREATE TRIGGER IF NOT EXISTS trg_receipts_no_update
                BEFORE UPDATE ON receipts
                BEGIN
                    SELECT RAISE(ABORT, 'Vystavený doklad nelze měnit (použijte storno).');
                END;
                """
            )
            conn.execute(
                """
                CREATE TRIGGER IF NOT EXISTS trg_receipts_no_delete
                BEFORE DELETE ON receipts
                BEGIN
                    SELECT RAISE(ABORT, 'Vystavený doklad nelze smazat (použijte storno).');
                END;
                """
            )
            conn.execute("COMMIT;")
        except Exception:
            if conn.in_transaction:
                conn.execute("ROLLBACK;")
            raise
        finally:
            conn.execute("PRAGMA legacy_alter_table = OFF;")
            conn.execute("PRAGMA foreign_keys = ON;")

    def _repair_legacy_receipts_fk(self, conn: sqlite3.Connection) -> None:
        """Opraví cizí klíče, které SQLite při dřívější migraci bez legacy_alter_table přepsal na receipts_legacy_migr."""
        broken = conn.execute(
            "SELECT name FROM sqlite_master WHERE sql LIKE '%receipts_legacy_migr%'"
        ).fetchall()
        if not broken:
            return
        conn.execute("PRAGMA foreign_keys = OFF;")
        conn.execute("PRAGMA writable_schema = ON;")
        try:
            conn.execute("BEGIN IMMEDIATE;")
            conn.execute(
                """
                UPDATE sqlite_master
                SET sql = replace(
                    replace(sql, 'REFERENCES "receipts_legacy_migr"', 'REFERENCES receipts'),
                    'REFERENCES receipts_legacy_migr',
                    'REFERENCES receipts'
                )
                WHERE sql LIKE '%receipts_legacy_migr%';
                """
            )
            conn.execute("COMMIT;")
        except Exception:
            if conn.in_transaction:
                conn.execute("ROLLBACK;")
            raise
        finally:
            conn.execute("PRAGMA writable_schema = RESET;")
            conn.execute("PRAGMA foreign_keys = ON;")

    def init_db(self) -> None:
        conn = self.connect()
        try:
            conn.executescript(SCHEMA_SQL)
            # Bezpečná migrace pro existující databázi bez client_request_id a sloupců poukazů
            cols = {r["name"] for r in conn.execute("PRAGMA table_info(receipts)").fetchall()}
            if "client_request_id" not in cols:
                conn.execute("ALTER TABLE receipts ADD COLUMN client_request_id TEXT;")
            if "voucher_redeemed_halere" not in cols:
                conn.execute("ALTER TABLE receipts ADD COLUMN voucher_redeemed_halere INTEGER NOT NULL DEFAULT 0;")
            if "cash_paid_halere" not in cols:
                conn.execute("ALTER TABLE receipts ADD COLUMN cash_paid_halere INTEGER NOT NULL DEFAULT 0;")
            if "card_paid_halere" not in cols:
                conn.execute("ALTER TABLE receipts ADD COLUMN card_paid_halere INTEGER NOT NULL DEFAULT 0;")
            for new_col, new_def in (
                ("payment_attempt_id", "INTEGER"),
                ("card_auth_code", "TEXT"),
                ("card_masked_pan", "TEXT"),
                ("card_brand", "TEXT"),
                ("card_aid", "TEXT"),
                ("card_tid", "TEXT"),
                ("order_id", "INTEGER"),
            ):
                if new_col not in cols:
                    conn.execute(f"ALTER TABLE receipts ADD COLUMN {new_col} {new_def};")
            # Bezpečná migrace CHECK constraintu payment_method (přidání 'bank_transfer' pro budoucí QR platby)
            tbl_row = conn.execute(
                "SELECT sql FROM sqlite_master WHERE type = 'table' AND name = 'receipts'"
            ).fetchone()
            if tbl_row and "bank_transfer" not in (tbl_row["sql"] or ""):
                self._migrate_receipts_check_constraint(conn)
            self._repair_legacy_receipts_fk(conn)
            conn.execute(
                "CREATE UNIQUE INDEX IF NOT EXISTS idx_receipts_client_req "
                "ON receipts(client_request_id) WHERE client_request_id IS NOT NULL;"
            )
            # Bezpečná migrace pro z_reports (report_kind, period_key)
            z_cols = {r["name"] for r in conn.execute("PRAGMA table_info(z_reports)").fetchall()}
            if "report_kind" not in z_cols:
                conn.execute("ALTER TABLE z_reports ADD COLUMN report_kind TEXT NOT NULL DEFAULT 'DAILY';")
            if "period_key" not in z_cols:
                conn.execute("ALTER TABLE z_reports ADD COLUMN period_key TEXT;")
            conn.execute(
                "CREATE UNIQUE INDEX IF NOT EXISTS idx_z_reports_kind_period "
                "ON z_reports(report_kind, period_key) WHERE period_key IS NOT NULL;"
            )
            # Bezpečná migrace pro receipt_items (custom_name)
            ri_cols = {r["name"] for r in conn.execute("PRAGMA table_info(receipt_items)").fetchall()}
            if "custom_name" not in ri_cols:
                conn.execute("ALTER TABLE receipt_items ADD COLUMN custom_name TEXT;")
            # Bezpečná migrace pro eet_submissions (EET 2.0 fronta + POK)
            eet_cols = {r["name"] for r in conn.execute("PRAGMA table_info(eet_submissions)").fetchall()}
            eet_migrations = [
                ("pok", "TEXT"),
                ("uuid_zpravy", "TEXT"),
                ("env", "TEXT"),
                ("attempt_count", "INTEGER NOT NULL DEFAULT 0"),
                ("next_retry_at_utc", "TEXT"),
                ("last_error", "TEXT"),
                ("http_status", "INTEGER"),
                ("transaction_id", "TEXT"),
                ("is_test", "INTEGER NOT NULL DEFAULT 0"),
            ]
            for col_name, col_def in eet_migrations:
                if col_name not in eet_cols:
                    conn.execute(f"ALTER TABLE eet_submissions ADD COLUMN {col_name} {col_def};")
            conn.execute(
                "CREATE INDEX IF NOT EXISTS idx_eet_status_retry "
                "ON eet_submissions(status, next_retry_at_utc);"
            )
        finally:
            conn.close()

        with self.transaction() as conn:
            utc_now, _, _ = now_timestamps()

            for key, value in DEFAULT_SETTINGS.items():
                conn.execute(
                    "INSERT OR IGNORE INTO settings(key, value, updated_at) VALUES (?, ?, ?)",
                    (key, value, utc_now),
                )

            # Výchozí PIN 1234 pokud ještě neexistuje
            existing_pin = conn.execute("SELECT value FROM settings WHERE key = 'pin_hash'").fetchone()
            if not existing_pin:
                p_hash, p_salt = hash_pin(DEFAULT_PIN)
                conn.execute(
                    "INSERT INTO settings(key, value, updated_at) VALUES ('pin_hash', ?, ?)",
                    (p_hash, utc_now),
                )
                conn.execute(
                    "INSERT INTO settings(key, value, updated_at) VALUES ('pin_salt', ?, ?)",
                    (p_salt, utc_now),
                )

            for cat in DEFAULT_CATEGORIES:
                conn.execute(
                    """
                    INSERT OR IGNORE INTO categories(id, name, vat_rate, color, sort_order, updated_at)
                    VALUES (?, ?, ?, ?, ?, ?)
                    """,
                    (cat["id"], cat["name"], cat["vat_rate"], cat["color"], cat["sort_order"], utc_now),
                )

    def _log_audit(self, conn: sqlite3.Connection, event_type: str, details: dict[str, Any], ref_id: int | None = None) -> None:
        utc_now, local_now, _ = now_timestamps()
        conn.execute(
            """
            INSERT INTO audit_log(created_at_utc, created_at_local, event_type, ref_id, details_json)
            VALUES (?, ?, ?, ?, ?)
            """,
            (utc_now, local_now, event_type, ref_id, json.dumps(details, ensure_ascii=False)),
        )

    def log_audit_event(self, event_type: str, details: dict[str, Any], ref_id: int | None = None) -> None:
        with self.transaction() as conn:
            self._log_audit(conn, event_type, details, ref_id)

    def get_all_settings(self) -> dict[str, str]:
        with self.read() as conn:
            rows = conn.execute("SELECT key, value FROM settings").fetchall()
            return {r["key"]: r["value"] for r in rows}

    def get_public_settings(self) -> dict[str, Any]:
        s = self.get_all_settings()
        return {
            "shop_name": s.get("shop_name", ""),
            "shop_owner": s.get("shop_owner", ""),
            "shop_premise": s.get("shop_premise", ""),
            "shop_address": s.get("shop_address", ""),
            "shop_phone": s.get("shop_phone", ""),
            "shop_ico": s.get("shop_ico", ""),
            "shop_dic": s.get("shop_dic", ""),
            "receipt_footer": s.get("receipt_footer", ""),
            "printer_mode": s.get("printer_mode", "mock"),
            "printer_device": s.get("printer_device", "/dev/epson-tm-t88v"),
            "printer_codepage": s.get("printer_codepage", "cp852"),
            "printer_width": int(s.get("printer_width", "42")),
            "drawer_pin": int(s.get("drawer_pin", "0")),
            "pin_protect_app": s.get("pin_protect_app", "0") == "1",
            "pin_protect_settings": s.get("pin_protect_settings", "1") == "1",
            "pin_protect_storno": s.get("pin_protect_storno", "1") == "1",
            "pin_protect_zreport": s.get("pin_protect_zreport", "0") == "1",
            "receipt_prefix": s.get("receipt_prefix", ""),
            "report_email_1": s.get("report_email_1", ""),
            "report_email_2": s.get("report_email_2", ""),
            "stats_email_enabled": s.get("stats_email_enabled", "1") == "1",
            "smtp_host": s.get("smtp_host", ""),
            "smtp_port": int(s.get("smtp_port", "465") or 465),
            "smtp_user": s.get("smtp_user", ""),
            "smtp_from": s.get("smtp_from", ""),
            "smtp_password_set": bool(s.get("smtp_password", "")),
            "screensaver_minutes": int(s.get("screensaver_minutes", "5") or 0),
            "battery_warn_percent": int(s.get("battery_warn_percent", "50") or 0),
            "show_post_sale_cash": s.get("show_post_sale_cash", "1") == "1",
            "show_post_sale_card": s.get("show_post_sale_card", "1") == "1",
            "post_sale_card_seconds": int(s.get("post_sale_card_seconds", "20") or 20),
            "eet_enabled": s.get("eet_enabled", "0") == "1",
            "eet_env": s.get("eet_env", "playground") or "playground",
            "eet_eic": s.get("eet_eic", ""),
            "eet_id_jednotky": s.get("eet_id_jednotky", "11") or "11",
            "eet_id_pokl": s.get("eet_id_pokl", "POKLADNA-1") or "POKLADNA-1",
            "eet_cert_path": s.get("eet_cert_path", ""),
            "eet_cert_password_set": bool(s.get("eet_cert_password", "")),
            "eet_auto_renew": s.get("eet_auto_renew", "1") == "1",
            "eet_renew_days_before": int(s.get("eet_renew_days_before", "21") or 21),
            "eet_last_renew_status": s.get("eet_last_renew_status", ""),
            "eet_last_renew_error": s.get("eet_last_renew_error", ""),
            "eet_last_renew_at": s.get("eet_last_renew_at", ""),
            "orders_beta_enabled": s.get("orders_beta_enabled", "1") == "1",
            "orders_cloud_url": s.get("orders_cloud_url", ""),
            "orders_api_token_set": bool(s.get("orders_api_token", "")),
            "orders_busy_level": s.get("orders_busy_level", "normal") or "normal",
            "orders_last_sync_at": s.get("orders_last_sync_at", ""),
            "orders_last_sync_error": s.get("orders_last_sync_error", ""),
            "wisp_router_token_set": bool(s.get("wisp_router_token", "")),
            "wisp_ap_1_ssid": s.get("wisp_ap_1_ssid", ""),
            "wisp_ap_1_psk_set": bool(s.get("wisp_ap_1_psk", "")),
            "wisp_ap_2_ssid": s.get("wisp_ap_2_ssid", ""),
            "wisp_ap_2_psk_set": bool(s.get("wisp_ap_2_psk", "")),
            "wisp_ap_3_ssid": s.get("wisp_ap_3_ssid", ""),
            "wisp_ap_3_psk_set": bool(s.get("wisp_ap_3_psk", "")),
            "wisp_ap_4_ssid": s.get("wisp_ap_4_ssid", ""),
            "wisp_ap_4_psk_set": bool(s.get("wisp_ap_4_psk", "")),
            "camera_enabled": s.get("camera_enabled", "0") == "1",
            "camera_host": s.get("camera_host", ""),
            "camera_onvif_port": int(s.get("camera_onvif_port", "2020") or 2020),
            "camera_rtsp_port": int(s.get("camera_rtsp_port", "554") or 554),
            "camera_user": s.get("camera_user", "admin") or "admin",
            "camera_password_set": bool(s.get("camera_password", "")),
            "camera_pre_roll_s": int(s.get("camera_pre_roll_s", "5") or 5),
            "camera_post_roll_s": int(s.get("camera_post_roll_s", "8") or 8),
            "camera_retention_days": int(s.get("camera_retention_days", "14") or 14),
            "camera_max_gb": int(s.get("camera_max_gb", "20") or 20),
        }

    def verify_pin(self, pin: str) -> bool:
        s = self.get_all_settings()
        expected = s.get("pin_hash", "")
        salt = s.get("pin_salt", "")
        if not expected or not salt:
            return False
        ok = verify_pin_hash(pin, expected, salt)
        if not ok:
            self.log_audit_event("PIN_FAILED", {"reason": "invalid_pin"})
        return ok

    def update_pin(self, new_pin: str) -> None:
        if not (new_pin.isdigit() and len(new_pin) == 4):
            raise ValueError("PIN musí mít přesně 4 číslice.")
        p_hash, p_salt = hash_pin(new_pin)
        utc_now, _, _ = now_timestamps()
        with self.transaction() as conn:
            conn.execute(
                "INSERT OR REPLACE INTO settings(key, value, updated_at) VALUES ('pin_hash', ?, ?)",
                (p_hash, utc_now),
            )
            conn.execute(
                "INSERT OR REPLACE INTO settings(key, value, updated_at) VALUES ('pin_salt', ?, ?)",
                (p_salt, utc_now),
            )
            self._log_audit(conn, "PIN_CHANGED", {})

    def get_categories(self) -> list[dict[str, Any]]:
        with self.read() as conn:
            rows = conn.execute(
                "SELECT id, name, vat_rate, color, sort_order FROM categories ORDER BY sort_order ASC"
            ).fetchall()
            return [dict(r) for r in rows]

    def update_settings_and_categories(self, settings_patch: dict[str, Any], categories: list[dict[str, Any]] | None) -> None:
        allowed_keys = {
            "shop_name",
            "shop_owner",
            "shop_premise",
            "shop_address",
            "shop_phone",
            "shop_ico",
            "shop_dic",
            "receipt_footer",
            "printer_mode",
            "printer_device",
            "printer_codepage",
            "printer_width",
            "drawer_pin",
            "pin_protect_app",
            "pin_protect_settings",
            "pin_protect_storno",
            "pin_protect_zreport",
            "receipt_prefix",
            "report_email_1",
            "report_email_2",
            "stats_email_enabled",
            "smtp_host",
            "smtp_port",
            "smtp_user",
            "smtp_password",
            "smtp_from",
            "screensaver_minutes",
            "battery_warn_percent",
            "show_post_sale_cash",
            "show_post_sale_card",
            "post_sale_card_seconds",
            "eet_enabled",
            "eet_env",
            "eet_eic",
            "eet_id_jednotky",
            "eet_id_pokl",
            "eet_cert_path",
            "eet_cert_password",
            "eet_auto_renew",
            "eet_renew_days_before",
            "orders_beta_enabled",
            "orders_cloud_url",
            "orders_api_token",
            "orders_busy_level",
            "wisp_ap_1_ssid",
            "wisp_ap_1_psk",
            "wisp_ap_2_ssid",
            "wisp_ap_2_psk",
            "wisp_ap_3_ssid",
            "wisp_ap_3_psk",
            "wisp_ap_4_ssid",
            "wisp_ap_4_psk",
            "camera_enabled",
            "camera_host",
            "camera_onvif_port",
            "camera_rtsp_port",
            "camera_user",
            "camera_password",
            "camera_pre_roll_s",
            "camera_post_roll_s",
            "camera_retention_days",
            "camera_max_gb",
        }
        secret_keys = {
            "smtp_password",
            "eet_cert_password",
            "orders_api_token",
            "wisp_ap_1_psk",
            "wisp_ap_2_psk",
            "wisp_ap_3_psk",
            "wisp_ap_4_psk",
            "camera_password",
        }
        utc_now, _, _ = now_timestamps()
        with self.transaction() as conn:
            for key, raw_val in settings_patch.items():
                if key not in allowed_keys:
                    continue
                if key in secret_keys and str(raw_val).strip() == "":
                    # Prázdné pole hesla zachová stávající uložené heslo
                    continue
                if isinstance(raw_val, bool):
                    val = "1" if raw_val else "0"
                else:
                    val = str(raw_val).strip()
                if key.startswith("wisp_ap_"):
                    val = val.replace("\t", "").replace("\r", "").replace("\n", "")
                if key == "printer_mode" and val not in ("mock", "epson_usb"):
                    raise ValueError("Neplatný režim tiskárny.")
                if key == "printer_device" and not re.fullmatch(r"/dev/(epson-tm-t88v|usb/lp\d+)", val):
                    raise ValueError("Nepovolená cesta tiskárny (povoleno jen /dev/epson-tm-t88v nebo /dev/usb/lpX).")
                if key == "eet_env" and val not in ("playground", "production"):
                    raise ValueError("Neplatné EET prostředí (povoleno playground nebo production).")
                if key == "eet_id_jednotky" and (not val.isdigit() or int(val) <= 0):
                    raise ValueError("ID evidenční jednotky musí být kladné celé číslo.")
                conn.execute(
                    "INSERT OR REPLACE INTO settings(key, value, updated_at) VALUES (?, ?, ?)",
                    (key, val, utc_now),
                )
            for idx in range(1, 5):
                sk = f"wisp_ap_{idx}_ssid"
                if sk in settings_patch and str(settings_patch[sk]).strip() == "":
                    conn.execute(
                        "INSERT OR REPLACE INTO settings(key, value, updated_at) VALUES (?, ?, ?)",
                        (f"wisp_ap_{idx}_psk", "", utc_now),
                    )

            if categories is not None:
                if len(categories) != 4:
                    raise ValueError("Musí být zadány přesně 4 druhy zboží.")
                for cat in categories:
                    cid = int(cat["id"])
                    name = str(cat["name"]).strip()
                    vat_rate = int(cat["vat_rate"])
                    color = str(cat.get("color", "#1F5C43")).strip()
                    if cid < 1 or cid > 4:
                        raise ValueError("ID druhu zboží musí být 1 až 4.")
                    if not name:
                        raise ValueError("Název druhu zboží nesmí být prázdný.")
                    if vat_rate not in ALLOWED_VAT_RATES:
                        raise ValueError(f"Nepovolená sazba DPH: {vat_rate} %.")
                    conn.execute(
                        """
                        UPDATE categories
                        SET name = ?, vat_rate = ?, color = ?, updated_at = ?
                        WHERE id = ?
                        """,
                        (name, vat_rate, color, utc_now, cid),
                    )

            self._log_audit(conn, "SETTINGS_UPDATED", {"keys": sorted(settings_patch.keys())})

    def _next_receipt_no(self, conn: sqlite3.Connection, business_date: str, prefix: str) -> str:
        year = business_date[:4]
        month = business_date[5:7]
        year_like = f"{prefix}{year}%" if prefix else f"{year}%"
        row = conn.execute(
            """
            SELECT receipt_no FROM receipts
            WHERE receipt_no LIKE ?
            ORDER BY id DESC LIMIT 1
            """,
            (year_like,),
        ).fetchone()
        if not row:
            seq = 1
        else:
            tail = row["receipt_no"].split("-")[-1]
            seq = int(tail) + 1
        full_prefix = f"{prefix}{year}{month}-" if prefix else f"{year}{month}-"
        return f"{full_prefix}{seq:06d}"

    def _next_z_report_no(self, conn: sqlite3.Connection, business_date: str) -> str:
        year = business_date[:4]
        month = business_date[5:7]
        row = conn.execute(
            "SELECT report_no FROM z_reports WHERE report_no LIKE ? ORDER BY id DESC LIMIT 1",
            (f"Z-{year}%",),
        ).fetchone()
        seq = 1 if not row else int(row["report_no"].split("-")[-1]) + 1
        return f"Z-{year}{month}-{seq:04d}"

    def create_sale_receipt(
        self,
        items_input: list[dict[str, Any]],
        payment_method: str,
        cart_discount_type: str = "none",
        cart_discount_value: int = 0,
        cash_tendered_kc: int | None = None,
        terminal_ref: str | None = None,
        client_request_id: str | None = None,
        voucher_redeemed_kc: int = 0,
        order_id: int | None = None,
    ) -> tuple[dict[str, Any], bool]:
        if payment_method not in ("cash", "card", "bank_transfer"):
            raise ValueError("Neplatný způsob platby.")
        if int(voucher_redeemed_kc or 0) < 0:
            raise ValueError("Hodnota uplatněného poukazu nemůže být záporná.")

        clean_req_id = (client_request_id or "").strip() or None

        with self.transaction() as conn:
            if clean_req_id:
                existing = conn.execute(
                    "SELECT id FROM receipts WHERE client_request_id = ?",
                    (clean_req_id,),
                ).fetchone()
                if existing:
                    return self.get_receipt(int(existing["id"])), False
            cats = {
                r["id"]: dict(r)
                for r in conn.execute("SELECT id, name, vat_rate FROM categories").fetchall()
            }
            enriched_items: list[dict[str, Any]] = []
            for item in items_input:
                cid = int(item["category_id"])
                if cid == VOUCHER_CATEGORY_ID:
                    cat = {"id": VOUCHER_CATEGORY_ID, "name": VOUCHER_CATEGORY_NAME, "vat_rate": 0}
                elif cid in cats:
                    cat = cats[cid]
                else:
                    raise ValueError(f"Neznámá kategorie zboží: {cid}")
                raw_custom = str(item.get("custom_name") or "").strip()
                custom_name = raw_custom if (raw_custom and raw_custom != cat["name"]) else None
                enriched_items.append(
                    {
                        "category_id": cid,
                        "category_name": cat["name"],
                        "vat_rate": cat["vat_rate"],
                        "quantity": int(item.get("quantity", 1)),
                        "unit_price_kc": int(item["unit_price_kc"]),
                        "discount_type": item.get("discount_type", "none"),
                        "discount_value": int(item.get("discount_value", 0)),
                        "custom_name": custom_name,
                        "is_outside_vat": cid == VOUCHER_CATEGORY_ID,
                    }
                )

            computed = compute_receipt(enriched_items, cart_discount_type, cart_discount_value)

            goods_total_h = sum(it.total_halere for it in computed.items if it.category_id != VOUCHER_CATEGORY_ID)
            voucher_redeemed_h = kc_to_halere(int(voucher_redeemed_kc or 0))
            if voucher_redeemed_h > 0:
                if goods_total_h <= 0:
                    raise ValueError("Poukaz nelze uplatnit na nákup dárkového poukazu.")
                if voucher_redeemed_h > goods_total_h:
                    raise ValueError("Uplatněný poukaz nesmí převýšit hodnotu zboží (na poukaz se nevrací).")

            remainder_h = computed.total_halere - voucher_redeemed_h

            cash_tendered_h: int | None = None
            cash_change_h: int | None = None
            cash_paid_h = 0
            card_paid_h = 0
            if remainder_h == 0:
                terminal_status = "none"
            elif payment_method == "cash":
                cash_paid_h = remainder_h
                if cash_tendered_kc is None:
                    cash_tendered_h = remainder_h
                    cash_change_h = 0
                else:
                    cash_tendered_h = kc_to_halere(int(cash_tendered_kc))
                    if cash_tendered_h < remainder_h:
                        raise ValueError("Přijatá hotovost je nižší než částka k doplatku.")
                    cash_change_h = cash_tendered_h - remainder_h
                terminal_status = "none"
            elif payment_method == "bank_transfer":
                terminal_status = "none"
            else:
                card_paid_h = remainder_h
                terminal_status = "manual"

            settings_map = {
                r["key"]: r["value"] for r in conn.execute("SELECT key, value FROM settings").fetchall()
            }
            shop_snapshot = {
                "shop_name": settings_map.get("shop_name", ""),
                "shop_owner": settings_map.get("shop_owner", ""),
                "shop_premise": settings_map.get("shop_premise", ""),
                "shop_address": settings_map.get("shop_address", ""),
                "shop_phone": settings_map.get("shop_phone", ""),
                "shop_ico": settings_map.get("shop_ico", ""),
                "shop_dic": settings_map.get("shop_dic", ""),
                "receipt_footer": settings_map.get("receipt_footer", ""),
            }

            utc_now, local_now, business_date = now_timestamps()
            receipt_no = self._next_receipt_no(conn, business_date, settings_map.get("receipt_prefix", ""))

            hash_payload = {
                "receipt_no": receipt_no,
                "doc_type": "SALE",
                "created_at_utc": utc_now,
                "payment_method": payment_method,
                "total_halere": computed.total_halere,
                "voucher_redeemed_halere": voucher_redeemed_h,
                "cash_paid_halere": cash_paid_h,
                "card_paid_halere": card_paid_h,
                "items": [
                    {
                        "category_id": it.category_id,
                        "vat_rate": it.vat_rate,
                        "qty": it.quantity,
                        "total_halere": it.total_halere,
                    }
                    for it in computed.items
                ],
            }
            payload_sha256 = hashlib.sha256(
                json.dumps(hash_payload, sort_keys=True, ensure_ascii=False).encode("utf-8")
            ).hexdigest()

            cur = conn.execute(
                """
                INSERT INTO receipts(
                    receipt_no, doc_type, storno_of_id, storno_reason,
                    created_at_utc, created_at_local, business_date,
                    payment_method, terminal_status, terminal_ref,
                    subtotal_halere, item_discount_halere,
                    cart_discount_type, cart_discount_value, cart_discount_halere,
                    total_discount_halere, total_halere, net_total_halere, vat_total_halere,
                    cash_tendered_halere, cash_change_halere,
                    voucher_redeemed_halere, cash_paid_halere, card_paid_halere,
                    shop_snapshot_json, payload_sha256, client_request_id, order_id
                ) VALUES (?, 'SALE', NULL, NULL, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    receipt_no,
                    utc_now,
                    local_now,
                    business_date,
                    payment_method,
                    terminal_status,
                    terminal_ref,
                    computed.subtotal_halere,
                    computed.item_discount_total_halere,
                    computed.cart_discount_type,
                    computed.cart_discount_value,
                    computed.cart_discount_halere,
                    computed.total_discount_halere,
                    computed.total_halere,
                    computed.net_total_halere,
                    computed.vat_total_halere,
                    cash_tendered_h,
                    cash_change_h,
                    voucher_redeemed_h,
                    cash_paid_h,
                    card_paid_h,
                    json.dumps(shop_snapshot, ensure_ascii=False),
                    payload_sha256,
                    clean_req_id,
                    int(order_id) if order_id is not None else None,
                ),
            )
            receipt_id = int(cur.lastrowid)
            if order_id is not None:
                conn.execute(
                    """
                    UPDATE orders
                    SET receipt_id = ?, status = CASE WHEN status = 'REJECTED' THEN status ELSE 'COMPLETED' END,
                        updated_at_utc = ?
                    WHERE id = ?
                    """,
                    (receipt_id, utc_now, int(order_id)),
                )

            for it in computed.items:
                conn.execute(
                    """
                    INSERT INTO receipt_items(
                        receipt_id, category_id, category_name, vat_rate,
                        quantity, unit_price_halere, subtotal_halere,
                        discount_type, discount_value, discount_halere,
                        cart_discount_share_halere, total_halere, net_halere, vat_halere, custom_name
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        receipt_id,
                        it.category_id,
                        it.category_name,
                        it.vat_rate,
                        it.quantity,
                        it.unit_price_halere,
                        it.subtotal_halere,
                        it.discount_type,
                        it.discount_value,
                        it.discount_halere,
                        it.cart_discount_share_halere,
                        it.total_halere,
                        it.net_halere,
                        it.vat_halere,
                        it.custom_name,
                    ),
                )

            for v in computed.vat_summary:
                conn.execute(
                    """
                    INSERT INTO receipt_vat_summary(receipt_id, vat_rate, net_halere, vat_halere, gross_halere)
                    VALUES (?, ?, ?, ?, ?)
                    """,
                    (receipt_id, v.vat_rate, v.net_halere, v.vat_halere, v.gross_halere),
                )

            eet_enabled = settings_map.get("eet_enabled", "0") == "1"
            eet_env = settings_map.get("eet_env", "playground") or "playground"
            # Do EET 2.0 se posílá jen reálně přijatá platba (hotovost / karta); čistý poukaz s doplatkem 0 Kč se neposílá
            eet_should_send = eet_enabled and (cash_paid_h + card_paid_h) != 0
            conn.execute(
                """
                INSERT INTO eet_submissions(receipt_id, status, env, created_at_utc, next_retry_at_utc)
                VALUES (?, ?, ?, ?, ?)
                """,
                (
                    receipt_id,
                    "PENDING" if eet_should_send else "DISABLED",
                    eet_env,
                    utc_now,
                    utc_now if eet_should_send else None,
                ),
            )

            self._log_audit(
                conn,
                "RECEIPT_CREATED",
                {
                    "receipt_no": receipt_no,
                    "payment_method": payment_method,
                    "total_halere": computed.total_halere,
                    "voucher_redeemed_halere": voucher_redeemed_h,
                    "cash_paid_halere": cash_paid_h,
                    "card_paid_halere": card_paid_h,
                },
                ref_id=receipt_id,
            )

        return self.get_receipt(receipt_id), True

    def create_storno_receipt(self, original_receipt_id: int, reason: str = "") -> dict[str, Any]:
        clean_reason = reason.strip() or "Storno dokladu"
        with self.transaction() as conn:
            orig = conn.execute("SELECT * FROM receipts WHERE id = ?", (original_receipt_id,)).fetchone()
            if not orig:
                raise LookupError("Původní doklad nebyl nalezen.")
            if orig["doc_type"] != "SALE":
                raise ValueError("Nelze stornovat storno doklad.")

            existing_storno = conn.execute(
                "SELECT id, receipt_no FROM receipts WHERE storno_of_id = ?",
                (original_receipt_id,),
            ).fetchone()
            if existing_storno:
                raise ValueError(f"Doklad již byl stornován dokladem {existing_storno['receipt_no']}.")

            orig_items = conn.execute(
                "SELECT * FROM receipt_items WHERE receipt_id = ? ORDER BY id ASC",
                (original_receipt_id,),
            ).fetchall()
            orig_vat = conn.execute(
                "SELECT * FROM receipt_vat_summary WHERE receipt_id = ? ORDER BY vat_rate DESC",
                (original_receipt_id,),
            ).fetchall()

            settings_map = {
                r["key"]: r["value"] for r in conn.execute("SELECT key, value FROM settings").fetchall()
            }
            utc_now, local_now, business_date = now_timestamps()
            receipt_no = self._next_receipt_no(conn, business_date, settings_map.get("receipt_prefix", ""))

            hash_payload = {
                "receipt_no": receipt_no,
                "doc_type": "STORNO",
                "storno_of_id": original_receipt_id,
                "created_at_utc": utc_now,
                "total_halere": -orig["total_halere"],
            }
            payload_sha256 = hashlib.sha256(
                json.dumps(hash_payload, sort_keys=True, ensure_ascii=False).encode("utf-8")
            ).hexdigest()

            orig_cash_paid, orig_card_paid, orig_voucher_red = resolve_payment_split(orig)

            cur = conn.execute(
                """
                INSERT INTO receipts(
                    receipt_no, doc_type, storno_of_id, storno_reason,
                    created_at_utc, created_at_local, business_date,
                    payment_method, terminal_status, terminal_ref,
                    subtotal_halere, item_discount_halere,
                    cart_discount_type, cart_discount_value, cart_discount_halere,
                    total_discount_halere, total_halere, net_total_halere, vat_total_halere,
                    cash_tendered_halere, cash_change_halere,
                    voucher_redeemed_halere, cash_paid_halere, card_paid_halere,
                    shop_snapshot_json, payload_sha256
                ) VALUES (?, 'STORNO', ?, ?, ?, ?, ?, ?, ?, NULL, ?, ?, ?, ?, ?, ?, ?, ?, ?, NULL, NULL, ?, ?, ?, ?, ?)
                """,
                (
                    receipt_no,
                    original_receipt_id,
                    clean_reason,
                    utc_now,
                    local_now,
                    business_date,
                    orig["payment_method"],
                    "none" if orig_card_paid == 0 else "manual_storno",
                    -orig["subtotal_halere"],
                    -orig["item_discount_halere"],
                    orig["cart_discount_type"],
                    orig["cart_discount_value"],
                    -orig["cart_discount_halere"],
                    -orig["total_discount_halere"],
                    -orig["total_halere"],
                    -orig["net_total_halere"],
                    -orig["vat_total_halere"],
                    -orig_voucher_red,
                    -orig_cash_paid,
                    -orig_card_paid,
                    orig["shop_snapshot_json"],
                    payload_sha256,
                ),
            )
            storno_id = int(cur.lastrowid)

            for it in orig_items:
                conn.execute(
                    """
                    INSERT INTO receipt_items(
                        receipt_id, category_id, category_name, vat_rate,
                        quantity, unit_price_halere, subtotal_halere,
                        discount_type, discount_value, discount_halere,
                        cart_discount_share_halere, total_halere, net_halere, vat_halere, custom_name
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        storno_id,
                        it["category_id"],
                        it["category_name"],
                        it["vat_rate"],
                        -it["quantity"],
                        it["unit_price_halere"],
                        -it["subtotal_halere"],
                        it["discount_type"],
                        it["discount_value"],
                        -it["discount_halere"],
                        -it["cart_discount_share_halere"],
                        -it["total_halere"],
                        -it["net_halere"],
                        -it["vat_halere"],
                        it["custom_name"],
                    ),
                )

            for v in orig_vat:
                conn.execute(
                    """
                    INSERT INTO receipt_vat_summary(receipt_id, vat_rate, net_halere, vat_halere, gross_halere)
                    VALUES (?, ?, ?, ?, ?)
                    """,
                    (storno_id, v["vat_rate"], -v["net_halere"], -v["vat_halere"], -v["gross_halere"]),
                )

            eet_enabled = settings_map.get("eet_enabled", "0") == "1"
            eet_env = settings_map.get("eet_env", "playground") or "playground"
            eet_should_send = eet_enabled and (orig_cash_paid + orig_card_paid) != 0
            conn.execute(
                """
                INSERT INTO eet_submissions(receipt_id, status, env, created_at_utc, next_retry_at_utc)
                VALUES (?, ?, ?, ?, ?)
                """,
                (
                    storno_id,
                    "PENDING" if eet_should_send else "DISABLED",
                    eet_env,
                    utc_now,
                    utc_now if eet_should_send else None,
                ),
            )

            self._log_audit(
                conn,
                "STORNO_CREATED",
                {
                    "receipt_no": receipt_no,
                    "storno_of_id": original_receipt_id,
                    "storno_of_no": orig["receipt_no"],
                    "reason": clean_reason,
                    "total_halere": -orig["total_halere"],
                },
                ref_id=storno_id,
            )

        return self.get_receipt(storno_id)

    def get_receipt(self, receipt_id: int) -> dict[str, Any]:
        with self.read() as conn:
            row = conn.execute(
                """
                SELECT r.*,
                       s.id AS storno_by_id,
                       s.receipt_no AS storno_by_no,
                       orig.receipt_no AS storno_of_no,
                       orig.created_at_local AS storno_of_created_local
                FROM receipts r
                LEFT JOIN receipts s ON s.storno_of_id = r.id
                LEFT JOIN receipts orig ON orig.id = r.storno_of_id
                WHERE r.id = ?
                """,
                (receipt_id,),
            ).fetchone()
            if not row:
                raise LookupError("Doklad nebyl nalezen.")

            items = [
                dict(r)
                for r in conn.execute(
                    "SELECT * FROM receipt_items WHERE receipt_id = ? ORDER BY id ASC",
                    (receipt_id,),
                ).fetchall()
            ]
            vat_summary = [
                dict(r)
                for r in conn.execute(
                    "SELECT vat_rate, net_halere, vat_halere, gross_halere FROM receipt_vat_summary WHERE receipt_id = ? ORDER BY vat_rate DESC",
                    (receipt_id,),
                ).fetchall()
            ]
            prints = [
                dict(r)
                for r in conn.execute(
                    "SELECT id, printed_at_utc, is_copy, driver, status FROM print_log WHERE doc_kind = 'RECEIPT' AND ref_id = ? ORDER BY id ASC",
                    (receipt_id,),
                ).fetchall()
            ]

            eet_row = conn.execute(
                """
                SELECT status, pok, uuid_zpravy, env, attempt_count, created_at_utc,
                       sent_at_utc, last_error, http_status, transaction_id, is_test
                FROM eet_submissions
                WHERE receipt_id = ?
                ORDER BY id DESC LIMIT 1
                """,
                (receipt_id,),
            ).fetchone()

            data = dict(row)
            c_paid, k_paid, v_red = resolve_payment_split(row)
            data["cash_paid_halere"] = c_paid
            data["card_paid_halere"] = k_paid
            data["voucher_redeemed_halere"] = v_red
            data["shop"] = json.loads(data.pop("shop_snapshot_json"))
            data["items"] = items
            data["vat_summary"] = vat_summary
            data["prints"] = prints
            data["is_stornoed"] = data["storno_by_id"] is not None
            data["eet"] = dict(eet_row) if eet_row else None
            return data

    def list_receipts(
        self,
        date_from: str | None = None,
        date_to: str | None = None,
        search: str | None = None,
        limit: int = 200,
    ) -> list[dict[str, Any]]:
        clauses: list[str] = []
        params: list[Any] = []
        if date_from:
            clauses.append("r.business_date >= ?")
            params.append(date_from)
        if date_to:
            clauses.append("r.business_date <= ?")
            params.append(date_to)
        if search:
            clauses.append("r.receipt_no LIKE ?")
            params.append(f"%{search.strip()}%")

        where_sql = f"WHERE {' AND '.join(clauses)}" if clauses else ""
        sql = f"""
            SELECT r.id, r.receipt_no, r.doc_type, r.storno_of_id, r.storno_reason,
                   r.created_at_local, r.business_date, r.payment_method,
                   r.total_halere, r.total_discount_halere,
                   r.voucher_redeemed_halere, r.cash_paid_halere, r.card_paid_halere,
                   s.id AS storno_by_id, s.receipt_no AS storno_by_no,
                   orig.receipt_no AS storno_of_no,
                   (SELECT COUNT(*) FROM receipt_items ri WHERE ri.receipt_id = r.id) AS item_count,
                   (SELECT GROUP_CONCAT(COALESCE(NULLIF(ri.custom_name, ''), ri.category_name), ', ') FROM receipt_items ri WHERE ri.receipt_id = r.id) AS items_preview,
                   e.status AS eet_status, e.pok AS eet_pok, e.last_error AS eet_error,
                   e.attempt_count AS eet_attempts, e.is_test AS eet_is_test
            FROM receipts r
            LEFT JOIN receipts s ON s.storno_of_id = r.id
            LEFT JOIN receipts orig ON orig.id = r.storno_of_id
            LEFT JOIN eet_submissions e ON e.id = (
                SELECT MAX(e2.id) FROM eet_submissions e2 WHERE e2.receipt_id = r.id
            )
            {where_sql}
            ORDER BY r.id DESC
            LIMIT ?
        """
        params.append(limit)
        with self.read() as conn:
            rows = conn.execute(sql, params).fetchall()
            result = []
            for r in rows:
                d = dict(r)
                c_paid, k_paid, v_red = resolve_payment_split(r)
                d["cash_paid_halere"] = c_paid
                d["card_paid_halere"] = k_paid
                d["voucher_redeemed_halere"] = v_red
                d["is_stornoed"] = d["storno_by_id"] is not None
                result.append(d)
            return result

    def compute_period_summary(
        self,
        date_from: str | None = None,
        date_to: str | None = None,
        after_receipt_id: int | None = None,
    ) -> dict[str, Any]:
        clauses: list[str] = []
        params: list[Any] = []
        if date_from:
            clauses.append("business_date >= ?")
            params.append(date_from)
        if date_to:
            clauses.append("business_date <= ?")
            params.append(date_to)
        if after_receipt_id is not None:
            clauses.append("id > ?")
            params.append(after_receipt_id)

        where_sql = f"WHERE {' AND '.join(clauses)}" if clauses else ""

        with self.read() as conn:
            agg = conn.execute(
                f"""
                SELECT
                    COUNT(*) AS doc_count,
                    SUM(CASE WHEN doc_type = 'SALE' THEN 1 ELSE 0 END) AS sale_count,
                    SUM(CASE WHEN doc_type = 'STORNO' THEN 1 ELSE 0 END) AS storno_count,
                    COALESCE(SUM(CASE WHEN doc_type = 'SALE' THEN total_halere ELSE 0 END), 0) AS sale_total_halere,
                    COALESCE(SUM(CASE WHEN doc_type = 'STORNO' THEN total_halere ELSE 0 END), 0) AS storno_total_halere,
                    COALESCE(SUM(CASE WHEN voucher_redeemed_halere != 0 OR cash_paid_halere != 0 OR card_paid_halere != 0 THEN cash_paid_halere WHEN payment_method = 'cash' THEN total_halere ELSE 0 END), 0) AS cash_halere,
                    COALESCE(SUM(CASE WHEN voucher_redeemed_halere != 0 OR cash_paid_halere != 0 OR card_paid_halere != 0 THEN card_paid_halere WHEN payment_method = 'card' THEN total_halere ELSE 0 END), 0) AS card_halere,
                    COALESCE(SUM(voucher_redeemed_halere), 0) AS voucher_redeemed_halere,
                    COALESCE(SUM(total_halere), 0) AS total_halere,
                    COALESCE(SUM(net_total_halere), 0) AS net_total_halere,
                    COALESCE(SUM(vat_total_halere), 0) AS vat_total_halere,
                    COALESCE(SUM(total_discount_halere), 0) AS discount_total_halere,
                    MIN(id) AS first_receipt_id,
                    MAX(id) AS last_receipt_id,
                    MIN(created_at_utc) AS first_created_utc,
                    MAX(created_at_utc) AS last_created_utc
                FROM receipts
                {where_sql}
                """,
                params,
            ).fetchone()

            vat_rows = conn.execute(
                f"""
                SELECT v.vat_rate,
                       COALESCE(SUM(v.net_halere), 0) AS net_halere,
                       COALESCE(SUM(v.vat_halere), 0) AS vat_halere,
                       COALESCE(SUM(v.gross_halere), 0) AS gross_halere
                FROM receipt_vat_summary v
                JOIN receipts r ON r.id = v.receipt_id
                {where_sql.replace('business_date', 'r.business_date').replace('id >', 'r.id >')}
                GROUP BY v.vat_rate
                ORDER BY v.vat_rate DESC
                """,
                params,
            ).fetchall()

            cat_rows = conn.execute(
                f"""
                SELECT ri.category_id,
                       ri.category_name,
                       ri.vat_rate,
                       COALESCE(SUM(ri.quantity), 0) AS quantity,
                       COALESCE(SUM(ri.total_halere), 0) AS total_halere
                FROM receipt_items ri
                JOIN receipts r ON r.id = ri.receipt_id
                {where_sql.replace('business_date', 'r.business_date').replace('id >', 'r.id >')}
                GROUP BY ri.category_id, ri.category_name, ri.vat_rate
                ORDER BY ri.category_id ASC
                """,
                params,
            ).fetchall()

            last_z = conn.execute("SELECT * FROM z_reports ORDER BY id DESC LIMIT 1").fetchone()

        cat_list = [dict(r) for r in cat_rows]
        voucher_sold_h = sum(int(c["total_halere"] or 0) for c in cat_list if int(c["category_id"]) == VOUCHER_CATEGORY_ID)
        gross_billed_h = int(agg["total_halere"] or 0)
        goods_total_h = gross_billed_h - voucher_sold_h
        cash_h = int(agg["cash_halere"] or 0)
        card_h = int(agg["card_halere"] or 0)
        received_total_h = cash_h + card_h

        return {
            "doc_count": int(agg["doc_count"] or 0),
            "sale_count": int(agg["sale_count"] or 0),
            "storno_count": int(agg["storno_count"] or 0),
            "sale_total_halere": int(agg["sale_total_halere"] or 0),
            "storno_total_halere": int(agg["storno_total_halere"] or 0),
            "cash_halere": cash_h,
            "card_halere": card_h,
            "received_total_halere": received_total_h,
            "voucher_redeemed_halere": int(agg["voucher_redeemed_halere"] or 0),
            "voucher_sold_halere": voucher_sold_h,
            "goods_total_halere": goods_total_h,
            "gross_billed_halere": gross_billed_h,
            "total_halere": goods_total_h,
            "net_total_halere": int(agg["net_total_halere"] or 0),
            "vat_total_halere": int(agg["vat_total_halere"] or 0),
            "discount_total_halere": int(agg["discount_total_halere"] or 0),
            "first_receipt_id": agg["first_receipt_id"],
            "last_receipt_id": agg["last_receipt_id"],
            "first_created_utc": agg["first_created_utc"],
            "last_created_utc": agg["last_created_utc"],
            "vat_summary": [dict(r) for r in vat_rows],
            "category_summary": cat_list,
            "last_z_report": dict(last_z) if last_z else None,
        }

    def get_open_shift_summary(self) -> dict[str, Any]:
        with self.read() as conn:
            last_z = conn.execute(
                "SELECT id, last_receipt_id, created_at_utc, report_no FROM z_reports WHERE report_kind = 'DAILY' ORDER BY id DESC LIMIT 1"
            ).fetchone()
        after_id = int(last_z["last_receipt_id"]) if (last_z and last_z["last_receipt_id"] is not None) else 0
        summary = self.compute_period_summary(after_receipt_id=after_id)
        summary["since_z_report_no"] = last_z["report_no"] if last_z else None
        summary["since_z_created_utc"] = last_z["created_at_utc"] if last_z else None
        return summary

    def create_z_report(self) -> dict[str, Any]:
        with self.transaction() as conn:
            last_z = conn.execute(
                "SELECT id, last_receipt_id, created_at_utc FROM z_reports WHERE report_kind = 'DAILY' ORDER BY id DESC LIMIT 1"
            ).fetchone()
            after_id = int(last_z["last_receipt_id"]) if (last_z and last_z["last_receipt_id"] is not None) else 0

            utc_now, local_now, business_date = now_timestamps()
            report_no = self._next_z_report_no(conn, business_date)

            agg = conn.execute(
                """
                SELECT
                    COUNT(*) AS doc_count,
                    SUM(CASE WHEN doc_type = 'SALE' THEN 1 ELSE 0 END) AS sale_count,
                    SUM(CASE WHEN doc_type = 'STORNO' THEN 1 ELSE 0 END) AS storno_count,
                    COALESCE(SUM(CASE WHEN doc_type = 'SALE' THEN total_halere ELSE 0 END), 0) AS sale_total_halere,
                    COALESCE(SUM(CASE WHEN doc_type = 'STORNO' THEN total_halere ELSE 0 END), 0) AS storno_total_halere,
                    COALESCE(SUM(CASE WHEN voucher_redeemed_halere != 0 OR cash_paid_halere != 0 OR card_paid_halere != 0 THEN cash_paid_halere WHEN payment_method = 'cash' THEN total_halere ELSE 0 END), 0) AS cash_halere,
                    COALESCE(SUM(CASE WHEN voucher_redeemed_halere != 0 OR cash_paid_halere != 0 OR card_paid_halere != 0 THEN card_paid_halere WHEN payment_method = 'card' THEN total_halere ELSE 0 END), 0) AS card_halere,
                    COALESCE(SUM(voucher_redeemed_halere), 0) AS voucher_redeemed_halere,
                    COALESCE(SUM(total_halere), 0) AS total_halere,
                    COALESCE(SUM(net_total_halere), 0) AS net_total_halere,
                    COALESCE(SUM(vat_total_halere), 0) AS vat_total_halere,
                    COALESCE(SUM(total_discount_halere), 0) AS discount_total_halere,
                    MIN(id) AS first_receipt_id,
                    MAX(id) AS last_receipt_id,
                    MIN(created_at_utc) AS first_created_utc
                FROM receipts
                WHERE id > ?
                """,
                (after_id,),
            ).fetchone()

            vat_rows = [
                dict(r)
                for r in conn.execute(
                    """
                    SELECT v.vat_rate,
                           COALESCE(SUM(v.net_halere), 0) AS net_halere,
                           COALESCE(SUM(v.vat_halere), 0) AS vat_halere,
                           COALESCE(SUM(v.gross_halere), 0) AS gross_halere
                    FROM receipt_vat_summary v
                    JOIN receipts r ON r.id = v.receipt_id
                    WHERE r.id > ?
                    GROUP BY v.vat_rate
                    ORDER BY v.vat_rate DESC
                    """,
                    (after_id,),
                ).fetchall()
            ]
            cat_rows = [
                dict(r)
                for r in conn.execute(
                    """
                    SELECT ri.category_id, ri.category_name, ri.vat_rate,
                           COALESCE(SUM(ri.quantity), 0) AS quantity,
                           COALESCE(SUM(ri.total_halere), 0) AS total_halere
                    FROM receipt_items ri
                    JOIN receipts r ON r.id = ri.receipt_id
                    WHERE r.id > ?
                    GROUP BY ri.category_id, ri.category_name, ri.vat_rate
                    ORDER BY ri.category_id ASC
                    """,
                    (after_id,),
                ).fetchall()
            ]

            period_start = last_z["created_at_utc"] if last_z else agg["first_created_utc"]
            last_receipt_id = agg["last_receipt_id"] if agg["last_receipt_id"] is not None else (last_z["last_receipt_id"] if last_z else None)
            voucher_sold_h = sum(int(c["total_halere"] or 0) for c in cat_rows if int(c["category_id"]) == VOUCHER_CATEGORY_ID)
            gross_billed_h = int(agg["total_halere"] or 0)
            goods_total_h = gross_billed_h - voucher_sold_h
            cash_h = int(agg["cash_halere"] or 0)
            card_h = int(agg["card_halere"] or 0)
            received_total_h = cash_h + card_h

            summary_payload = {
                "sale_total_halere": int(agg["sale_total_halere"] or 0),
                "storno_total_halere": int(agg["storno_total_halere"] or 0),
                "discount_total_halere": int(agg["discount_total_halere"] or 0),
                "voucher_redeemed_halere": int(agg["voucher_redeemed_halere"] or 0),
                "voucher_sold_halere": voucher_sold_h,
                "goods_total_halere": goods_total_h,
                "gross_billed_halere": gross_billed_h,
                "received_total_halere": received_total_h,
                "vat_summary": vat_rows,
                "category_summary": cat_rows,
            }

            cur = conn.execute(
                """
                INSERT INTO z_reports(
                    report_no, created_at_utc, created_at_local,
                    period_start_utc, period_end_utc,
                    first_receipt_id, last_receipt_id,
                    sale_count, storno_count,
                    cash_halere, card_halere, total_halere,
                    net_total_halere, vat_total_halere, summary_json
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    report_no,
                    utc_now,
                    local_now,
                    period_start,
                    utc_now,
                    agg["first_receipt_id"],
                    last_receipt_id,
                    int(agg["sale_count"] or 0),
                    int(agg["storno_count"] or 0),
                    cash_h,
                    card_h,
                    goods_total_h,
                    int(agg["net_total_halere"] or 0),
                    int(agg["vat_total_halere"] or 0),
                    json.dumps(summary_payload, ensure_ascii=False),
                ),
            )
            z_id = int(cur.lastrowid)
            self._log_audit(
                conn,
                "Z_REPORT_CREATED",
                {"report_no": report_no, "total_halere": goods_total_h, "received_total_halere": received_total_h},
                ref_id=z_id,
            )

        return self.get_z_report(z_id)

    def create_z_report_for_period(
        self,
        report_kind: str,
        period_key: str,
        date_from: str,
        date_to: str,
        skip_if_empty: bool = True,
    ) -> dict[str, Any] | None:
        """Vytvoří neměnnou denní ('DAILY') nebo měsíční ('MONTHLY') uzávěrku za dané období (idempotentně)."""
        if report_kind not in ("DAILY", "MONTHLY"):
            raise ValueError("Neplatný typ uzávěrky.")

        with self.transaction() as conn:
            existing = conn.execute(
                "SELECT id FROM z_reports WHERE report_kind = ? AND period_key = ?",
                (report_kind, period_key),
            ).fetchone()
            if existing:
                return None

            agg = conn.execute(
                """
                SELECT
                    COUNT(*) AS doc_count,
                    SUM(CASE WHEN doc_type = 'SALE' THEN 1 ELSE 0 END) AS sale_count,
                    SUM(CASE WHEN doc_type = 'STORNO' THEN 1 ELSE 0 END) AS storno_count,
                    COALESCE(SUM(CASE WHEN doc_type = 'SALE' THEN total_halere ELSE 0 END), 0) AS sale_total_halere,
                    COALESCE(SUM(CASE WHEN doc_type = 'STORNO' THEN total_halere ELSE 0 END), 0) AS storno_total_halere,
                    COALESCE(SUM(CASE WHEN voucher_redeemed_halere != 0 OR cash_paid_halere != 0 OR card_paid_halere != 0 THEN cash_paid_halere WHEN payment_method = 'cash' THEN total_halere ELSE 0 END), 0) AS cash_halere,
                    COALESCE(SUM(CASE WHEN voucher_redeemed_halere != 0 OR cash_paid_halere != 0 OR card_paid_halere != 0 THEN card_paid_halere WHEN payment_method = 'card' THEN total_halere ELSE 0 END), 0) AS card_halere,
                    COALESCE(SUM(voucher_redeemed_halere), 0) AS voucher_redeemed_halere,
                    COALESCE(SUM(total_halere), 0) AS total_halere,
                    COALESCE(SUM(net_total_halere), 0) AS net_total_halere,
                    COALESCE(SUM(vat_total_halere), 0) AS vat_total_halere,
                    COALESCE(SUM(total_discount_halere), 0) AS discount_total_halere,
                    MIN(id) AS first_receipt_id,
                    MAX(id) AS last_receipt_id,
                    MIN(created_at_utc) AS first_created_utc,
                    MAX(created_at_utc) AS last_created_utc
                FROM receipts
                WHERE business_date >= ? AND business_date <= ?
                """,
                (date_from, date_to),
            ).fetchone()

            if skip_if_empty and int(agg["doc_count"] or 0) == 0:
                return None

            vat_rows = [
                dict(r)
                for r in conn.execute(
                    """
                    SELECT v.vat_rate,
                           COALESCE(SUM(v.net_halere), 0) AS net_halere,
                           COALESCE(SUM(v.vat_halere), 0) AS vat_halere,
                           COALESCE(SUM(v.gross_halere), 0) AS gross_halere
                    FROM receipt_vat_summary v
                    JOIN receipts r ON r.id = v.receipt_id
                    WHERE r.business_date >= ? AND r.business_date <= ?
                    GROUP BY v.vat_rate
                    ORDER BY v.vat_rate DESC
                    """,
                    (date_from, date_to),
                ).fetchall()
            ]
            cat_rows = [
                dict(r)
                for r in conn.execute(
                    """
                    SELECT ri.category_id, ri.category_name, ri.vat_rate,
                           COALESCE(SUM(ri.quantity), 0) AS quantity,
                           COALESCE(SUM(ri.total_halere), 0) AS total_halere
                    FROM receipt_items ri
                    JOIN receipts r ON r.id = ri.receipt_id
                    WHERE r.business_date >= ? AND r.business_date <= ?
                    GROUP BY ri.category_id, ri.category_name, ri.vat_rate
                    ORDER BY ri.category_id ASC
                    """,
                    (date_from, date_to),
                ).fetchall()
            ]

            utc_now, local_now, _ = now_timestamps()
            if report_kind == "MONTHLY":
                report_no = f"ZM-{period_key}"
            else:
                report_no = self._next_z_report_no(conn, date_to)

            voucher_sold_h = sum(int(c["total_halere"] or 0) for c in cat_rows if int(c["category_id"]) == VOUCHER_CATEGORY_ID)
            gross_billed_h = int(agg["total_halere"] or 0)
            goods_total_h = gross_billed_h - voucher_sold_h
            cash_h = int(agg["cash_halere"] or 0)
            card_h = int(agg["card_halere"] or 0)
            received_total_h = cash_h + card_h

            summary_payload = {
                "sale_total_halere": int(agg["sale_total_halere"] or 0),
                "storno_total_halere": int(agg["storno_total_halere"] or 0),
                "discount_total_halere": int(agg["discount_total_halere"] or 0),
                "voucher_redeemed_halere": int(agg["voucher_redeemed_halere"] or 0),
                "voucher_sold_halere": voucher_sold_h,
                "goods_total_halere": goods_total_h,
                "gross_billed_halere": gross_billed_h,
                "received_total_halere": received_total_h,
                "vat_summary": vat_rows,
                "category_summary": cat_rows,
                "date_from": date_from,
                "date_to": date_to,
                "auto_generated": True,
            }

            cur = conn.execute(
                """
                INSERT INTO z_reports(
                    report_no, created_at_utc, created_at_local,
                    period_start_utc, period_end_utc,
                    first_receipt_id, last_receipt_id,
                    sale_count, storno_count,
                    cash_halere, card_halere, total_halere,
                    net_total_halere, vat_total_halere, summary_json,
                    report_kind, period_key
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    report_no,
                    utc_now,
                    local_now,
                    agg["first_created_utc"],
                    agg["last_created_utc"] or utc_now,
                    agg["first_receipt_id"],
                    agg["last_receipt_id"],
                    int(agg["sale_count"] or 0),
                    int(agg["storno_count"] or 0),
                    cash_h,
                    card_h,
                    goods_total_h,
                    int(agg["net_total_halere"] or 0),
                    int(agg["vat_total_halere"] or 0),
                    json.dumps(summary_payload, ensure_ascii=False),
                    report_kind,
                    period_key,
                ),
            )
            z_id = int(cur.lastrowid)
            self._log_audit(
                conn,
                f"AUTO_{report_kind}_Z_REPORT",
                {"report_no": report_no, "period_key": period_key, "total_halere": goods_total_h, "received_total_halere": received_total_h},
                ref_id=z_id,
            )

        return self.get_z_report(z_id)

    def run_scheduled_closures(self, today_str: str | None = None) -> dict[str, list[str]]:
        """Uzavře všechny neuzavřené minulé dny (denní Z) a minulé měsíce (měsíční Z)."""
        import calendar

        if today_str is None:
            _, _, today_str = now_timestamps()
        current_month = today_str[:7]  # YYYY-MM

        with self.read() as conn:
            past_days = [
                r["business_date"]
                for r in conn.execute(
                    "SELECT DISTINCT business_date FROM receipts WHERE business_date < ? ORDER BY business_date ASC",
                    (today_str,),
                ).fetchall()
            ]
            past_months = sorted({d[:7] for d in past_days if d[:7] < current_month})

        created_daily: list[str] = []
        for day in past_days:
            z = self.create_z_report_for_period("DAILY", day, day, day, skip_if_empty=True)
            if z:
                created_daily.append(z["report_no"])

        created_monthly: list[str] = []
        for ym in past_months:
            y, m = int(ym[:4]), int(ym[5:7])
            last_day = calendar.monthrange(y, m)[1]
            z = self.create_z_report_for_period(
                "MONTHLY", ym, f"{ym}-01", f"{ym}-{last_day:02d}", skip_if_empty=True
            )
            if z:
                created_monthly.append(z["report_no"])

        return {"daily": created_daily, "monthly": created_monthly}

    def get_z_report(self, z_id: int) -> dict[str, Any]:
        with self.read() as conn:
            row = conn.execute("SELECT * FROM z_reports WHERE id = ?", (z_id,)).fetchone()
            if not row:
                raise LookupError("Z-uzávěrka nebyla nalezena.")
            d = dict(row)
            extra = json.loads(d.pop("summary_json"))
            d.update(extra)
            return d

    def list_z_reports(
        self,
        date_from: str | None = None,
        date_to: str | None = None,
        limit: int = 100,
    ) -> list[dict[str, Any]]:
        clauses: list[str] = []
        params: list[Any] = []
        if date_from:
            # Porovnáme buď period_key (YYYY-MM-DD / YYYY-MM) nebo datum vytvoření
            clauses.append(
                "(COALESCE(period_key, substr(created_at_local, 1, 10)) >= ? "
                "OR (report_kind = 'MONTHLY' AND period_key = substr(?, 1, 7)))"
            )
            params.extend([date_from, date_from])
        if date_to:
            clauses.append(
                "(substr(COALESCE(period_key, substr(created_at_local, 1, 10)), 1, 10) <= ? "
                "OR (report_kind = 'MONTHLY' AND period_key <= substr(?, 1, 7)))"
            )
            params.extend([date_to, date_to])
        where_sql = f"WHERE {' AND '.join(clauses)}" if clauses else ""
        params.append(limit)
        with self.read() as conn:
            rows = conn.execute(
                f"SELECT * FROM z_reports {where_sql} ORDER BY id DESC LIMIT ?",
                params,
            ).fetchall()
            out = []
            for r in rows:
                d = dict(r)
                extra = json.loads(d.pop("summary_json"))
                d.update(extra)
                out.append(d)
            return out

    def log_print(
        self,
        doc_kind: str,
        ref_id: int | None,
        is_copy: bool,
        driver: str,
        status: str,
        preview_text: str,
        error_message: str | None = None,
    ) -> int:
        utc_now, _, _ = now_timestamps()
        with self.transaction() as conn:
            cur = conn.execute(
                """
                INSERT INTO print_log(doc_kind, ref_id, printed_at_utc, is_copy, driver, status, error_message, preview_text)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (doc_kind, ref_id, utc_now, 1 if is_copy else 0, driver, status, error_message, preview_text),
            )
            return int(cur.lastrowid)

    def export_receipts_rows(self, date_from: str | None = None, date_to: str | None = None) -> list[dict[str, Any]]:
        clauses: list[str] = []
        params: list[Any] = []
        if date_from:
            clauses.append("r.business_date >= ?")
            params.append(date_from)
        if date_to:
            clauses.append("r.business_date <= ?")
            params.append(date_to)
        where_sql = f"WHERE {' AND '.join(clauses)}" if clauses else ""

        with self.read() as conn:
            rows = conn.execute(
                f"""
                SELECT r.id, r.receipt_no, r.doc_type, r.created_at_local, r.business_date,
                       r.payment_method, r.total_halere, r.net_total_halere, r.vat_total_halere,
                       r.total_discount_halere, r.storno_reason,
                       r.voucher_redeemed_halere, r.cash_paid_halere, r.card_paid_halere,
                       (SELECT COALESCE(SUM(ri.total_halere), 0) FROM receipt_items ri WHERE ri.receipt_id = r.id AND ri.category_id = 5) AS voucher_sold_halere,
                       orig.receipt_no AS storno_of_no,
                       orig.business_date AS storno_of_date
                FROM receipts r
                LEFT JOIN receipts orig ON orig.id = r.storno_of_id
                {where_sql}
                ORDER BY r.id ASC
                """,
                params,
            ).fetchall()

            vat_map: dict[int, dict[int, dict[str, int]]] = {}
            if rows:
                ids = [r["id"] for r in rows]
                placeholders = ",".join("?" for _ in ids)
                for vr in conn.execute(
                    f"SELECT receipt_id, vat_rate, net_halere, vat_halere, gross_halere FROM receipt_vat_summary WHERE receipt_id IN ({placeholders})",
                    ids,
                ).fetchall():
                    vat_map.setdefault(vr["receipt_id"], {})[vr["vat_rate"]] = dict(vr)

            out: list[dict[str, Any]] = []
            for r in rows:
                d = dict(r)
                c_paid, k_paid, v_red = resolve_payment_split(r)
                d["cash_paid_halere"] = c_paid
                d["card_paid_halere"] = k_paid
                d["voucher_redeemed_halere"] = v_red
                d["voucher_sold_halere"] = int(r["voucher_sold_halere"] or 0)
                d["vat_by_rate"] = vat_map.get(r["id"], {})
                out.append(d)
            return out

    def create_backup(self, retention_days: int = BACKUP_RETENTION_DAYS) -> dict[str, Any]:
        self.backup_dir.mkdir(parents=True, exist_ok=True)
        _, local_now, _ = now_timestamps()
        stamp = local_now.replace(":", "-").replace("T", "_").split("+")[0]
        tmp_db = self.backup_dir / f".tmp_pokladna_{stamp}.db"
        target = self.backup_dir / f"pokladna_{stamp}.db.gz"

        src = self.connect()
        try:
            dst = sqlite3.connect(str(tmp_db))
            try:
                src.backup(dst)
                chk = dst.execute("PRAGMA quick_check;").fetchone()
                if not chk or str(chk[0]).lower() != "ok":
                    raise RuntimeError(f"Kontrola integrity zálohy selhala: {chk}")
            finally:
                dst.close()
        except Exception:
            tmp_db.unlink(missing_ok=True)
            raise
        finally:
            src.close()

        try:
            with tmp_db.open("rb") as f_in, gzip.open(target, "wb", compresslevel=6) as f_out:
                shutil.copyfileobj(f_in, f_out)
        finally:
            tmp_db.unlink(missing_ok=True)

        # Úklid starších záloh (.db i .db.gz)
        removed = 0
        if retention_days > 0:
            cutoff = datetime.now(timezone.utc).timestamp() - retention_days * 86400
            for pattern in ("pokladna_*.db.gz", "pokladna_*.db"):
                for path in self.backup_dir.glob(pattern):
                    if path != target and path.stat().st_mtime < cutoff:
                        path.unlink(missing_ok=True)
                        removed += 1

        size_bytes = target.stat().st_size
        self.log_audit_event("BACKUP_CREATED", {"file": target.name, "size_bytes": size_bytes, "removed_old": removed})
        return {"filename": target.name, "path": str(target), "size_bytes": size_bytes}

    def list_backups(self, limit: int = 20) -> list[dict[str, Any]]:
        if not self.backup_dir.exists():
            return []
        found = list(self.backup_dir.glob("pokladna_*.db.gz")) + list(self.backup_dir.glob("pokladna_*.db"))
        files = sorted(found, key=lambda p: p.stat().st_mtime, reverse=True)
        out = []
        for p in files[:limit]:
            st = p.stat()
            out.append(
                {
                    "filename": p.name,
                    "size_bytes": st.st_size,
                    "modified_at": datetime.fromtimestamp(st.st_mtime, tz=LOCAL_TZ).isoformat(timespec="seconds"),
                }
            )
        return out

    def get_wal_status(self) -> str:
        with self.read() as conn:
            row = conn.execute("PRAGMA journal_mode;").fetchone()
            return str(row[0]) if row else "unknown"

    def set_setting(self, key: str, value: str) -> None:
        utc_now, _, _ = now_timestamps()
        with self.transaction() as conn:
            conn.execute(
                "INSERT OR REPLACE INTO settings(key, value, updated_at) VALUES (?, ?, ?)",
                (key, str(value), utc_now),
            )

    def get_due_eet_submissions(self, limit: int = 20) -> list[dict[str, Any]]:
        utc_now, _, _ = now_timestamps()
        with self.read() as conn:
            rows = conn.execute(
                """
                SELECT e.id AS submission_id, e.receipt_id, e.status, e.attempt_count,
                       e.created_at_utc AS submission_created_utc,
                       r.receipt_no, r.doc_type, r.created_at_local, r.total_halere,
                       r.voucher_redeemed_halere, r.cash_paid_halere, r.card_paid_halere, r.payment_method
                FROM eet_submissions e
                JOIN receipts r ON r.id = e.receipt_id
                WHERE e.status = 'PENDING'
                  AND (e.next_retry_at_utc IS NULL OR e.next_retry_at_utc <= ?)
                ORDER BY e.id ASC
                LIMIT ?
                """,
                (utc_now, limit),
            ).fetchall()
            return [dict(r) for r in rows]

    def update_eet_submission(
        self,
        submission_id: int,
        *,
        status: str,
        env: str,
        attempt_count: int,
        uuid_zpravy: str | None = None,
        pok: str | None = None,
        sent_at_utc: str | None = None,
        next_retry_at_utc: str | None = None,
        last_error: str | None = None,
        http_status: int | None = None,
        transaction_id: str | None = None,
        is_test: bool = False,
        response_json: str | None = None,
    ) -> None:
        with self.transaction() as conn:
            conn.execute(
                """
                UPDATE eet_submissions
                SET status = ?,
                    env = ?,
                    attempt_count = ?,
                    uuid_zpravy = COALESCE(?, uuid_zpravy),
                    pok = COALESCE(?, pok),
                    sent_at_utc = COALESCE(?, sent_at_utc),
                    next_retry_at_utc = ?,
                    last_error = ?,
                    http_status = COALESCE(?, http_status),
                    transaction_id = COALESCE(?, transaction_id),
                    is_test = ?,
                    response_json = COALESCE(?, response_json)
                WHERE id = ?
                """,
                (
                    status,
                    env,
                    attempt_count,
                    uuid_zpravy,
                    pok,
                    sent_at_utc,
                    next_retry_at_utc,
                    last_error,
                    http_status,
                    transaction_id,
                    1 if is_test else 0,
                    response_json,
                    submission_id,
                ),
            )

    def requeue_eet_submission(self, receipt_id: int) -> dict[str, Any]:
        utc_now, _, _ = now_timestamps()
        with self.transaction() as conn:
            row = conn.execute(
                "SELECT id, status FROM eet_submissions WHERE receipt_id = ? ORDER BY id DESC LIMIT 1",
                (receipt_id,),
            ).fetchone()
            if not row:
                raise LookupError("Záznam EET pro tento doklad nebyl nalezen.")
            if row["status"] == "SENT":
                raise ValueError("Doklad již byl úspěšně odeslán do EET.")
            conn.execute(
                """
                UPDATE eet_submissions
                SET status = 'PENDING',
                    next_retry_at_utc = ?,
                    last_error = NULL
                WHERE id = ?
                """,
                (utc_now, int(row["id"])),
            )
            self._log_audit(conn, "EET_REQUEUED", {"receipt_id": receipt_id, "submission_id": int(row["id"])}, ref_id=receipt_id)
            return {"submission_id": int(row["id"]), "receipt_id": receipt_id, "status": "PENDING"}

    def get_eet_queue_stats(self) -> dict[str, Any]:
        with self.read() as conn:
            row = conn.execute(
                """
                SELECT
                    SUM(CASE WHEN status = 'PENDING' THEN 1 ELSE 0 END) AS pending_count,
                    SUM(CASE WHEN status = 'ERROR' THEN 1 ELSE 0 END) AS error_count,
                    SUM(CASE WHEN status = 'SENT' THEN 1 ELSE 0 END) AS sent_count,
                    MIN(CASE WHEN status IN ('PENDING', 'ERROR') THEN created_at_utc ELSE NULL END) AS oldest_unsent_utc
                FROM eet_submissions
                """
            ).fetchone()
            return {
                "pending_count": int(row["pending_count"] or 0),
                "error_count": int(row["error_count"] or 0),
                "sent_count": int(row["sent_count"] or 0),
                "oldest_unsent_utc": row["oldest_unsent_utc"],
            }

    # ==================== E-MAIL OUTBOX FRONTA ====================

    def enqueue_email(
        self,
        *,
        kind: str,
        label: str,
        recipients: list[str],
        subject: str,
        body_text: str,
        body_html: str | None = None,
        dedup_key: str | None = None,
        initial_error: str | None = None,
        next_retry_at_utc: str | None = None,
        attempt_count: int = 0,
    ) -> dict[str, Any]:
        utc_now, _, _ = now_timestamps()
        clean_dedup = (dedup_key or "").strip() or None
        clean_rcpt = [str(r).strip() for r in recipients if str(r).strip()]
        with self.transaction() as conn:
            if clean_dedup:
                existing = conn.execute(
                    "SELECT * FROM email_outbox WHERE dedup_key = ? AND status = 'PENDING' LIMIT 1",
                    (clean_dedup,),
                ).fetchone()
                if existing:
                    d = dict(existing)
                    d["recipients"] = json.loads(d.pop("recipients_json"))
                    return d
            cur = conn.execute(
                """
                INSERT INTO email_outbox(
                    kind, label, dedup_key, recipients_json, subject, body_text, body_html,
                    status, attempt_count, created_at_utc, next_retry_at_utc, last_error
                ) VALUES (?, ?, ?, ?, ?, ?, ?, 'PENDING', ?, ?, ?, ?)
                """,
                (
                    kind,
                    label,
                    clean_dedup,
                    json.dumps(clean_rcpt, ensure_ascii=False),
                    subject,
                    body_text,
                    body_html,
                    int(attempt_count),
                    utc_now,
                    next_retry_at_utc or utc_now,
                    (initial_error or "")[:500] or None,
                ),
            )
            row_id = int(cur.lastrowid)
            self._log_audit(
                conn,
                "EMAIL_OUTBOX_ENQUEUED",
                {"outbox_id": row_id, "kind": kind, "label": label, "recipients": clean_rcpt, "error": (initial_error or "")[:200]},
                ref_id=row_id,
            )
            row = conn.execute("SELECT * FROM email_outbox WHERE id = ?", (row_id,)).fetchone()
            d = dict(row)
            d["recipients"] = json.loads(d.pop("recipients_json"))
            return d

    def get_due_outbox_emails(self, limit: int = 10) -> list[dict[str, Any]]:
        utc_now, _, _ = now_timestamps()
        with self.read() as conn:
            rows = conn.execute(
                """
                SELECT * FROM email_outbox
                WHERE status = 'PENDING'
                  AND (next_retry_at_utc IS NULL OR next_retry_at_utc <= ?)
                ORDER BY id ASC
                LIMIT ?
                """,
                (utc_now, limit),
            ).fetchall()
            out = []
            for r in rows:
                d = dict(r)
                d["recipients"] = json.loads(d.pop("recipients_json"))
                out.append(d)
            return out

    def list_pending_outbox_emails(self, limit: int = 50) -> list[dict[str, Any]]:
        with self.read() as conn:
            rows = conn.execute(
                """
                SELECT id, kind, label, recipients_json, subject, status,
                       attempt_count, created_at_utc, next_retry_at_utc, last_error
                FROM email_outbox
                WHERE status = 'PENDING'
                ORDER BY id ASC
                LIMIT ?
                """,
                (limit,),
            ).fetchall()
            out = []
            for r in rows:
                d = dict(r)
                d["recipients"] = json.loads(d.pop("recipients_json"))
                out.append(d)
            return out

    def mark_outbox_email_sent(self, outbox_id: int, attempt_count: int) -> None:
        utc_now, _, _ = now_timestamps()
        with self.transaction() as conn:
            conn.execute(
                """
                UPDATE email_outbox
                SET status = 'SENT',
                    attempt_count = ?,
                    sent_at_utc = ?,
                    next_retry_at_utc = NULL,
                    last_error = NULL
                WHERE id = ?
                """,
                (int(attempt_count), utc_now, int(outbox_id)),
            )
            self._log_audit(conn, "EMAIL_OUTBOX_SENT", {"outbox_id": int(outbox_id), "attempts": int(attempt_count)}, ref_id=int(outbox_id))

    def mark_outbox_email_retry(
        self,
        outbox_id: int,
        attempt_count: int,
        next_retry_at_utc: str,
        last_error: str,
    ) -> None:
        with self.transaction() as conn:
            conn.execute(
                """
                UPDATE email_outbox
                SET attempt_count = ?,
                    next_retry_at_utc = ?,
                    last_error = ?
                WHERE id = ?
                """,
                (int(attempt_count), next_retry_at_utc, str(last_error)[:500], int(outbox_id)),
            )

    def force_retry_all_outbox(self) -> int:
        utc_now, _, _ = now_timestamps()
        with self.transaction() as conn:
            cur = conn.execute(
                "UPDATE email_outbox SET next_retry_at_utc = ? WHERE status = 'PENDING'",
                (utc_now,),
            )
            return int(cur.rowcount or 0)

    def cancel_outbox_email(self, outbox_id: int) -> bool:
        with self.transaction() as conn:
            cur = conn.execute(
                "UPDATE email_outbox SET status = 'CANCELLED', next_retry_at_utc = NULL WHERE id = ? AND status = 'PENDING'",
                (int(outbox_id),),
            )
            if cur.rowcount:
                self._log_audit(conn, "EMAIL_OUTBOX_CANCELLED", {"outbox_id": int(outbox_id)}, ref_id=int(outbox_id))
                return True
            return False

    def compute_period_stats(self, date_from: str, date_to: str) -> dict[str, Any]:
        """Detailní manažerská statistika za období [date_from, date_to] (YYYY-MM-DD)."""
        summary = self.compute_period_summary(date_from=date_from, date_to=date_to)
        with self.read() as conn:
            extra = conn.execute(
                """
                SELECT
                    SUM(CASE
                        WHEN cash_paid_halere > 0 THEN 1
                        WHEN cash_paid_halere < 0 THEN -1
                        WHEN voucher_redeemed_halere = 0 AND cash_paid_halere = 0 AND card_paid_halere = 0 AND payment_method = 'cash' AND doc_type = 'SALE' THEN 1
                        WHEN voucher_redeemed_halere = 0 AND cash_paid_halere = 0 AND card_paid_halere = 0 AND payment_method = 'cash' AND doc_type = 'STORNO' THEN -1
                        ELSE 0 END) AS cash_count,
                    SUM(CASE
                        WHEN card_paid_halere > 0 THEN 1
                        WHEN card_paid_halere < 0 THEN -1
                        WHEN voucher_redeemed_halere = 0 AND cash_paid_halere = 0 AND card_paid_halere = 0 AND payment_method = 'card' AND doc_type = 'SALE' THEN 1
                        WHEN voucher_redeemed_halere = 0 AND cash_paid_halere = 0 AND card_paid_halere = 0 AND payment_method = 'card' AND doc_type = 'STORNO' THEN -1
                        ELSE 0 END) AS card_count,
                    SUM(CASE
                        WHEN voucher_redeemed_halere > 0 THEN 1
                        WHEN voucher_redeemed_halere < 0 THEN -1
                        ELSE 0 END) AS voucher_redeemed_count,
                    MAX(CASE WHEN doc_type = 'SALE' THEN
                        total_halere - COALESCE((SELECT SUM(ri.total_halere) FROM receipt_items ri WHERE ri.receipt_id = receipts.id AND ri.category_id = 5), 0)
                    ELSE NULL END) AS max_sale_halere
                FROM receipts
                WHERE business_date >= ? AND business_date <= ?
                """,
                (date_from, date_to),
            ).fetchone()

            day_rows = conn.execute(
                """
                SELECT
                    r.business_date,
                    COALESCE(SUM(r.total_halere - COALESCE((SELECT SUM(ri.total_halere) FROM receipt_items ri WHERE ri.receipt_id = r.id AND ri.category_id = 5), 0)), 0) AS total_halere,
                    SUM(CASE WHEN r.doc_type = 'SALE' THEN 1 ELSE 0 END) AS sale_count,
                    SUM(CASE WHEN r.doc_type = 'STORNO' THEN 1 ELSE 0 END) AS storno_count
                FROM receipts r
                WHERE r.business_date >= ? AND r.business_date <= ?
                GROUP BY r.business_date
                ORDER BY r.business_date ASC
                """,
                (date_from, date_to),
            ).fetchall()

            hour_rows = conn.execute(
                """
                SELECT
                    CAST(substr(r.created_at_local, 12, 2) AS INTEGER) AS hour,
                    COALESCE(SUM(r.total_halere - COALESCE((SELECT SUM(ri.total_halere) FROM receipt_items ri WHERE ri.receipt_id = r.id AND ri.category_id = 5), 0)), 0) AS total_halere,
                    SUM(CASE WHEN r.doc_type = 'SALE' THEN 1 ELSE 0 END) AS sale_count
                FROM receipts r
                WHERE r.business_date >= ? AND r.business_date <= ?
                GROUP BY hour
                ORDER BY hour ASC
                """,
                (date_from, date_to),
            ).fetchall()

            cat_defs = {
                int(r["id"]): dict(r)
                for r in conn.execute(
                    "SELECT id, name, vat_rate, color, sort_order FROM categories ORDER BY sort_order ASC"
                ).fetchall()
            }

            cat_agg_rows = conn.execute(
                """
                SELECT
                    ri.category_id,
                    COALESCE(SUM(ri.quantity), 0) AS quantity,
                    COALESCE(SUM(ri.total_halere), 0) AS total_halere
                FROM receipt_items ri
                JOIN receipts r ON r.id = ri.receipt_id
                WHERE r.business_date >= ? AND r.business_date <= ?
                GROUP BY ri.category_id
                """,
                (date_from, date_to),
            ).fetchall()

        cat_agg = {int(r["category_id"]): dict(r) for r in cat_agg_rows}
        total_h = int(summary["total_halere"])
        sale_count = int(summary["sale_count"])
        storno_count = int(summary["storno_count"])
        net_sales = max(sale_count - storno_count, 0)
        avg_basket_h = round(total_h / net_sales) if net_sales > 0 else 0

        categories: list[dict[str, Any]] = []
        for cid, cdef in cat_defs.items():
            agg = cat_agg.get(cid, {})
            ctot = int(agg.get("total_halere", 0) or 0)
            cqty = int(agg.get("quantity", 0) or 0)
            share_pct = round((ctot / total_h) * 100.0, 1) if total_h > 0 else 0.0
            avg_unit_h = round(ctot / cqty) if cqty > 0 else 0
            categories.append(
                {
                    "id": cid,
                    "name": cdef["name"],
                    "color": cdef["color"],
                    "vat_rate": int(cdef["vat_rate"]),
                    "quantity": cqty,
                    "total_halere": ctot,
                    "share_pct": share_pct,
                    "avg_unit_halere": avg_unit_h,
                }
            )

        weekday_names = ["Po", "Út", "St", "Čt", "Pá", "So", "Ne"]
        weekday_buckets = [
            {"weekday": i, "label": weekday_names[i], "total_halere": 0, "sale_count": 0, "active_days": 0}
            for i in range(7)
        ]
        month_buckets: dict[str, dict[str, Any]] = {}
        by_day: list[dict[str, Any]] = []

        for r in day_rows:
            d_str = r["business_date"]
            d_obj = date.fromisoformat(d_str)
            dtot = int(r["total_halere"] or 0)
            dsales = int(r["sale_count"] or 0)
            wd = d_obj.weekday()
            by_day.append(
                {
                    "date": d_str,
                    "day_num": d_obj.day,
                    "weekday": wd,
                    "weekday_label": weekday_names[wd],
                    "total_halere": dtot,
                    "sale_count": dsales,
                }
            )
            weekday_buckets[wd]["total_halere"] += dtot
            weekday_buckets[wd]["sale_count"] += dsales
            if dsales > 0 or dtot != 0:
                weekday_buckets[wd]["active_days"] += 1

            m_key = d_str[:7]
            if m_key not in month_buckets:
                month_buckets[m_key] = {
                    "month_key": m_key,
                    "month_num": d_obj.month,
                    "total_halere": 0,
                    "sale_count": 0,
                }
            month_buckets[m_key]["total_halere"] += dtot
            month_buckets[m_key]["sale_count"] += dsales

        for wb in weekday_buckets:
            wb["avg_day_halere"] = round(wb["total_halere"] / wb["active_days"]) if wb["active_days"] > 0 else 0

        active_days_list = [d for d in by_day if d["sale_count"] > 0 or d["total_halere"] != 0]
        active_days = len(active_days_list)
        avg_daily_h = round(total_h / active_days) if active_days > 0 else 0
        sorted_days = sorted(active_days_list, key=lambda x: x["total_halere"], reverse=True)
        best_day = sorted_days[0] if sorted_days else None
        worst_day = sorted_days[-1] if sorted_days else None
        top_days = sorted_days[:5]

        by_hour = [
            {
                "hour": int(r["hour"]),
                "total_halere": int(r["total_halere"] or 0),
                "sale_count": int(r["sale_count"] or 0),
            }
            for r in hour_rows
            if r["hour"] is not None
        ]

        return {
            "date_from": date_from,
            "date_to": date_to,
            "doc_count": int(summary["doc_count"]),
            "sale_count": sale_count,
            "storno_count": storno_count,
            "net_sale_count": net_sales,
            "sale_total_halere": int(summary["sale_total_halere"]),
            "storno_total_halere": int(summary["storno_total_halere"]),
            "cash_halere": int(summary["cash_halere"]),
            "card_halere": int(summary["card_halere"]),
            "received_total_halere": int(summary["received_total_halere"]),
            "voucher_sold_halere": int(summary["voucher_sold_halere"]),
            "voucher_redeemed_halere": int(summary["voucher_redeemed_halere"]),
            "voucher_redeemed_count": max(int(extra["voucher_redeemed_count"] or 0), 0),
            "goods_total_halere": int(summary["goods_total_halere"]),
            "cash_count": max(int(extra["cash_count"] or 0), 0),
            "card_count": max(int(extra["card_count"] or 0), 0),
            "total_halere": total_h,
            "net_total_halere": int(summary["net_total_halere"]),
            "vat_total_halere": int(summary["vat_total_halere"]),
            "avg_basket_halere": avg_basket_h,
            "max_sale_halere": int(extra["max_sale_halere"] or 0),
            "active_days": active_days,
            "avg_daily_halere": avg_daily_h,
            "best_day": best_day,
            "worst_day": worst_day,
            "top_days": top_days,
            "categories": categories,
            "by_day": by_day,
            "by_month": sorted(month_buckets.values(), key=lambda x: x["month_key"]),
            "by_weekday": weekday_buckets,
            "by_hour": by_hour,
            "vat_summary": summary["vat_summary"],
        }

    # --- Beta Online Objednávky ---

    def upsert_remote_order(self, data: dict[str, Any]) -> tuple[dict[str, Any], bool]:
        """Vloží novou objednávku ze cloudu; existující nepřepíše lokální stav obsluhy."""
        order_code = str(data.get("order_code") or "").strip()
        if not order_code:
            raise ValueError("Objednávka nemá order_code.")
        utc_now, _, _ = now_timestamps()
        with self.transaction() as conn:
            existing = conn.execute(
                "SELECT * FROM orders WHERE order_code = ?",
                (order_code,),
            ).fetchone()
            if existing:
                return dict(existing), False

            cur = conn.execute(
                """
                INSERT INTO orders(
                    remote_id, order_code,
                    bouquet_type, bouquet_label, size_code, size_label, size_dims,
                    color_code, color_label, bouquet_price_kc,
                    delivery_type, delivery_zone, delivery_zone_label, delivery_price_kc, delivery_address,
                    total_price_kc, pickup_date, pickup_time,
                    customer_name, customer_phone, customer_email, note,
                    busy_level_at_order, response_estimate_text,
                    status, staff_comment, ack_email_sent,
                    created_at_utc, updated_at_utc
                ) VALUES (
                    ?, ?,
                    ?, ?, ?, ?, ?,
                    ?, ?, ?,
                    ?, ?, ?, ?, ?,
                    ?, ?, ?,
                    ?, ?, ?, ?,
                    ?, ?,
                    ?, ?, 0,
                    ?, ?
                )
                """,
                (
                    int(data["id"]) if data.get("id") is not None else None,
                    order_code,
                    str(data.get("bouquet_type") or "kulata"),
                    str(data.get("bouquet_label") or "Kulatá kytice"),
                    str(data.get("size_code") or "M"),
                    str(data.get("size_label") or "Střední (M)"),
                    str(data.get("size_dims") or ""),
                    str(data.get("color_code") or "ruzova"),
                    str(data.get("color_label") or "Růžová & pastel"),
                    int(data.get("bouquet_price_kc") or 600),
                    str(data.get("delivery_type") or "pickup"),
                    data.get("delivery_zone"),
                    str(data.get("delivery_zone_label") or ""),
                    int(data.get("delivery_price_kc") or 0),
                    str(data.get("delivery_address") or ""),
                    int(data.get("total_price_kc") or 600),
                    str(data.get("pickup_date") or ""),
                    str(data.get("pickup_time") or ""),
                    str(data.get("customer_name") or ""),
                    str(data.get("customer_phone") or ""),
                    str(data.get("customer_email") or ""),
                    str(data.get("note") or ""),
                    str(data.get("busy_level_at_order") or "normal"),
                    str(data.get("response_estimate_text") or ""),
                    str(data.get("status") or "NEW") if str(data.get("status") or "NEW") in ("NEW", "ACCEPTED", "REJECTED", "COMPLETED") else "NEW",
                    str(data.get("staff_comment") or ""),
                    str(data.get("created_at_utc") or utc_now),
                    str(data.get("updated_at_utc") or utc_now),
                ),
            )
            new_id = int(cur.lastrowid)
            row = conn.execute("SELECT * FROM orders WHERE id = ?", (new_id,)).fetchone()
            self._log_audit(conn, "ORDER_RECEIVED", {"order_code": order_code, "total_price_kc": int(data.get("total_price_kc") or 0)}, ref_id=new_id)
            return dict(row), True

    def create_demo_order(self) -> dict[str, Any]:
        """Vytvoří lokální ukázkovou objednávku pro otestování zvuku, spořiče a tisku lístku."""
        utc_now, _, business_date = now_timestamps()
        with self.transaction() as conn:
            cnt = int(conn.execute("SELECT COUNT(*) AS c FROM orders").fetchone()["c"]) + 1
            order_code = f"DEMO-{cnt:03d}"
            while conn.execute("SELECT 1 FROM orders WHERE order_code = ?", (order_code,)).fetchone():
                cnt += 1
                order_code = f"DEMO-{cnt:03d}"
            cur = conn.execute(
                """
                INSERT INTO orders(
                    remote_id, order_code,
                    bouquet_type, bouquet_label, size_code, size_label, size_dims,
                    color_code, color_label, bouquet_price_kc,
                    delivery_type, delivery_zone, delivery_zone_label, delivery_price_kc, delivery_address,
                    total_price_kc, pickup_date, pickup_time,
                    customer_name, customer_phone, customer_email, note,
                    busy_level_at_order, response_estimate_text,
                    status, staff_comment, ack_email_sent,
                    created_at_utc, updated_at_utc
                ) VALUES (
                    NULL, ?,
                    'kulata', 'Kulatá kytice', 'M', 'Střední (M)', 'cca 30–35 cm',
                    'ruzova', 'Růžová & pastel', 600,
                    'pickup', NULL, '', 0, '',
                    600, ?, '15:00',
                    'Jana Nováková (TEST)', '777 123 456', '', 'Vzkaz na kartičku: Všechno nejlepší k narozeninám!',
                    'normal', 'obvykle do 1 hodiny',
                    'NEW', '', 1,
                    ?, ?
                )
                """,
                (order_code, business_date, utc_now, utc_now),
            )
            new_id = int(cur.lastrowid)
            row = conn.execute("SELECT * FROM orders WHERE id = ?", (new_id,)).fetchone()
            return dict(row)

    def list_orders(self, status: str | None = None, limit: int = 100) -> list[dict[str, Any]]:
        with self.read() as conn:
            if status and status in ("NEW", "ACCEPTED", "REJECTED", "COMPLETED"):
                rows = conn.execute(
                    "SELECT * FROM orders WHERE status = ? ORDER BY id DESC LIMIT ?",
                    (status, limit),
                ).fetchall()
            else:
                rows = conn.execute(
                    """
                    SELECT * FROM orders
                    ORDER BY
                        CASE status WHEN 'NEW' THEN 0 WHEN 'ACCEPTED' THEN 1 WHEN 'COMPLETED' THEN 2 ELSE 3 END ASC,
                        id DESC
                    LIMIT ?
                    """,
                    (limit,),
                ).fetchall()
            return [dict(r) for r in rows]

    def get_order(self, order_id: int) -> dict[str, Any]:
        with self.read() as conn:
            row = conn.execute("SELECT * FROM orders WHERE id = ?", (order_id,)).fetchone()
            if not row:
                raise LookupError(f"Objednávka #{order_id} neexistuje.")
            return dict(row)

    def count_new_orders(self) -> int:
        with self.read() as conn:
            row = conn.execute("SELECT COUNT(*) AS c FROM orders WHERE status = 'NEW'").fetchone()
            return int(row["c"]) if row else 0

    def update_order_status(self, order_id: int, status: str, staff_comment: str = "") -> dict[str, Any]:
        if status not in ("NEW", "ACCEPTED", "REJECTED", "COMPLETED"):
            raise ValueError("Neplatný stav objednávky.")
        utc_now, _, _ = now_timestamps()
        clean_comment = (staff_comment or "").strip()[:400]
        with self.transaction() as conn:
            row = conn.execute("SELECT * FROM orders WHERE id = ?", (order_id,)).fetchone()
            if not row:
                raise LookupError(f"Objednávka #{order_id} neexistuje.")
            conn.execute(
                "UPDATE orders SET status = ?, staff_comment = ?, updated_at_utc = ? WHERE id = ?",
                (status, clean_comment, utc_now, order_id),
            )
            self._log_audit(
                conn,
                f"ORDER_{status}",
                {"order_code": row["order_code"], "staff_comment": clean_comment},
                ref_id=order_id,
            )
            updated = conn.execute("SELECT * FROM orders WHERE id = ?", (order_id,)).fetchone()
            return dict(updated)

    def mark_order_ack_sent(self, order_id: int) -> None:
        with self.transaction() as conn:
            conn.execute("UPDATE orders SET ack_email_sent = 1 WHERE id = ?", (order_id,))
