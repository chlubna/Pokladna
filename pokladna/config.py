"""Konfigurace cest a výchozích hodnot aplikace Pokladna."""

from __future__ import annotations

import os
from pathlib import Path
from zoneinfo import ZoneInfo

BASE_DIR = Path(os.environ.get("POKLADNA_BASE_DIR", "/opt/pokladna"))
APP_DIR = Path(os.environ.get("POKLADNA_APP_DIR", str(Path(__file__).resolve().parent.parent)))
DATA_DIR = Path(os.environ.get("POKLADNA_DATA_DIR", str(BASE_DIR / "data")))
CAMERA_DIR = Path(os.environ.get("POKLADNA_CAMERA_DIR", str(DATA_DIR / "camera")))
BACKUP_DIR = Path(os.environ.get("POKLADNA_BACKUP_DIR", str(BASE_DIR / "backups")))
CONFIG_DIR = Path(os.environ.get("POKLADNA_CONFIG_DIR", str(BASE_DIR / "config")))
EET_DIR = Path(os.environ.get("POKLADNA_EET_DIR", str(CONFIG_DIR / "eet")))
LOG_DIR = Path(os.environ.get("POKLADNA_LOG_DIR", str(BASE_DIR / "logs")))

DB_PATH = Path(os.environ.get("POKLADNA_DB_PATH", str(DATA_DIR / "pokladna.db")))
LOCAL_TZ = ZoneInfo("Europe/Prague")
EET_ALERT_EMAIL_FIXED = "chlubna@gmail.com"

ALLOWED_VAT_RATES = (21, 12, 0)
VOUCHER_CATEGORY_ID = 5
VOUCHER_CATEGORY_NAME = "Dárkový poukaz"
DEFAULT_PIN = "1234"
BACKUP_RETENTION_DAYS = int(os.environ.get("POKLADNA_BACKUP_RETENTION_DAYS", "90"))

DEFAULT_CATEGORIES = [
    {"id": 1, "name": "Řezané květiny", "vat_rate": 21, "color": "#e11d48", "sort_order": 1},
    {"id": 2, "name": "Živé rostliny", "vat_rate": 12, "color": "#16a34a", "sort_order": 2},
    {"id": 3, "name": "Potraviny", "vat_rate": 12, "color": "#f59e0b", "sort_order": 3},
    {"id": 4, "name": "Ostatní zboží a dekorace", "vat_rate": 21, "color": "#6366f1", "sort_order": 4},
]

DEFAULT_SETTINGS = {
    "shop_name": "Květinářství",
    "shop_owner": "Petra Chlubnová & Hana Lízrová",
    "shop_premise": "Provozovna 1",
    "shop_address": "Ulice 123, 100 00 Město",
    "shop_phone": "735 522 230",
    "shop_ico": "00000000",
    "shop_dic": "CZ00000000",
    "receipt_footer": "Děkujeme za Váš nákup!",
    "printer_mode": "mock",  # "mock" | "epson_usb"
    "printer_device": "/dev/epson-tm-t88v",
    "printer_codepage": "cp852",
    "printer_width": "42",
    "drawer_pin": "0",
    "pin_protect_app": "0",
    "pin_protect_settings": "1",
    "pin_protect_storno": "1",
    "pin_protect_zreport": "0",
    "receipt_prefix": "",
    "report_email_1": "",
    "report_email_2": "",
    "stats_email_enabled": "1",
    "stats_last_monthly_sent": "",
    "stats_last_yearly_sent": "",
    "smtp_host": "",
    "smtp_port": "465",
    "smtp_user": "",
    "smtp_password": "",
    "smtp_from": "",
    "screensaver_minutes": "5",
    "eet_enabled": "0",
    "eet_env": "playground",  # "playground" | "production"
    "eet_eic": "",
    "eet_id_jednotky": "11",
    "eet_id_pokl": "POKLADNA-1",
    "eet_cert_path": "",
    "eet_cert_password": "",
    "eet_auto_renew": "1",
    "eet_renew_days_before": "21",
    "eet_last_renew_status": "",
    "eet_last_renew_error": "",
    "eet_last_renew_at": "",
    "eet_last_queue_alert_at": "",
    "eet_last_cert_alert_at": "",
    "gdrive_last_status": "",
    "gdrive_last_ok_at": "",
    "gdrive_failed_since_utc": "",
    "gdrive_last_error": "",
    "gdrive_next_retry_at_utc": "",
    "orders_beta_enabled": "1",
    "orders_cloud_url": "",
    "orders_api_token": "",
    "orders_busy_level": "normal",
    "orders_last_sync_at": "",
    "orders_last_sync_error": "",
    "wisp_router_token": "",
    "wisp_ap_1_ssid": "",
    "wisp_ap_1_psk": "",
    "wisp_ap_2_ssid": "",
    "wisp_ap_2_psk": "",
    "wisp_ap_3_ssid": "",
    "wisp_ap_3_psk": "",
    "wisp_ap_4_ssid": "",
    "wisp_ap_4_psk": "",
    "camera_enabled": "0",
    "camera_host": "",
    "camera_onvif_port": "2020",
    "camera_rtsp_port": "554",
    "camera_user": "admin",
    "camera_password": "",
    "camera_pre_roll_s": "5",
    "camera_post_roll_s": "8",
    "camera_retention_days": "14",
    "camera_max_gb": "20",
}
