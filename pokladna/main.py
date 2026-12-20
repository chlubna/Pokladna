"""FastAPI backend pro pokladní aplikaci."""

from __future__ import annotations

import csv
import hmac
import io
import json
import logging
import re
import socket
import threading
import time
from contextlib import asynccontextmanager
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any, Literal

from fastapi import FastAPI, File, Form, Header, HTTPException, Query, Request, UploadFile
from fastapi.responses import FileResponse, HTMLResponse, PlainTextResponse, Response, StreamingResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field

from . import __version__
from .camera import CameraService
from .config import APP_DIR, LOCAL_TZ
from .db import Database
from .eet.service import EetService
from .mailer import build_receipts_csv_bytes, get_recipients, send_email_smtp
from .namedays import NamedayProvider
from .orders_sync import OrdersSyncService
from .outbox import OutboxService, _next_retry_iso
from .stats_report import send_preview_stats_email
from .printer import (
    PrinterService,
    fmt_kc,
    format_order_ticket_text,
    format_receipt_text,
    format_report_text,
    format_test_receipt,
)

logger = logging.getLogger("pokladna.main")


class ReceiptItemIn(BaseModel):
    category_id: int = Field(..., ge=1, le=5)
    quantity: int = Field(1, ge=1, le=9999)
    unit_price_kc: int = Field(..., ge=1, le=9_999_999)
    discount_type: Literal["none", "percent", "amount"] = "none"
    discount_value: int = Field(0, ge=0)
    custom_name: str | None = Field(None, max_length=80)


class CreateReceiptIn(BaseModel):
    items: list[ReceiptItemIn] = Field(..., min_length=1)
    payment_method: Literal["cash", "card", "bank_transfer"]
    cart_discount_type: Literal["none", "percent", "amount"] = "none"
    cart_discount_value: int = Field(0, ge=0)
    cash_tendered_kc: int | None = Field(None, ge=0)
    voucher_redeemed_kc: int = Field(0, ge=0)
    terminal_ref: str | None = None
    client_request_id: str | None = Field(None, max_length=64)
    print_receipt: bool = True
    order_id: int | None = Field(None, ge=1)


class OrderDecisionIn(BaseModel):
    status: Literal["ACCEPTED", "REJECTED", "COMPLETED"]
    staff_comment: str = Field("", max_length=400)


class OrderBusyIn(BaseModel):
    busy_level: Literal["calm", "normal", "peak"]


class StornoIn(BaseModel):
    reason: str = Field("", max_length=200)
    print_receipt: bool = True


class ZReportEmailIn(BaseModel):
    recipient: str | None = Field(default=None, max_length=320)


class PinVerifyIn(BaseModel):
    pin: str = Field(..., min_length=4, max_length=4)


class PinUpdateIn(BaseModel):
    current_pin: str = Field(..., min_length=4, max_length=4)
    new_pin: str = Field(..., min_length=4, max_length=4)


class CategoryUpdateIn(BaseModel):
    id: int = Field(..., ge=1, le=4)
    name: str = Field(..., min_length=1, max_length=60)
    vat_rate: Literal[0, 12, 21]
    color: str = Field("#1F5C43", min_length=4, max_length=20)


class SettingsUpdateIn(BaseModel):
    shop_name: str | None = None
    shop_owner: str | None = None
    shop_premise: str | None = None
    shop_address: str | None = None
    shop_phone: str | None = None
    shop_ico: str | None = None
    shop_dic: str | None = None
    receipt_footer: str | None = None
    printer_mode: Literal["mock", "epson_usb"] | None = None
    printer_device: str | None = None
    printer_codepage: str | None = None
    printer_width: int | None = Field(None, ge=30, le=48)
    drawer_pin: int | None = Field(None, ge=0, le=1)
    pin_protect_app: bool | None = None
    pin_protect_settings: bool | None = None
    pin_protect_storno: bool | None = None
    pin_protect_zreport: bool | None = None
    receipt_prefix: str | None = None
    report_email_1: str | None = None
    report_email_2: str | None = None
    stats_email_enabled: bool | None = None
    smtp_host: str | None = None
    smtp_port: int | None = Field(None, ge=1, le=65535)
    smtp_user: str | None = None
    smtp_password: str | None = None
    smtp_from: str | None = None
    screensaver_minutes: int | None = Field(None, ge=0, le=120)
    battery_warn_percent: int | None = Field(None, ge=0, le=100)
    show_post_sale_cash: bool | None = None
    show_post_sale_card: bool | None = None
    post_sale_card_seconds: int | None = Field(None, ge=3, le=120)
    eet_enabled: bool | None = None
    eet_env: Literal["playground", "production"] | None = None
    eet_eic: str | None = None
    eet_id_jednotky: str | None = None
    eet_id_pokl: str | None = None
    eet_cert_password: str | None = None
    eet_auto_renew: bool | None = None
    eet_renew_days_before: int | None = Field(None, ge=1, le=60)
    orders_beta_enabled: bool | None = None
    orders_cloud_url: str | None = None
    orders_api_token: str | None = None
    wisp_ap_1_ssid: str | None = Field(None, max_length=64)
    wisp_ap_1_psk: str | None = Field(None, max_length=128)
    wisp_ap_2_ssid: str | None = Field(None, max_length=64)
    wisp_ap_2_psk: str | None = Field(None, max_length=128)
    wisp_ap_3_ssid: str | None = Field(None, max_length=64)
    wisp_ap_3_psk: str | None = Field(None, max_length=128)
    wisp_ap_4_ssid: str | None = Field(None, max_length=64)
    wisp_ap_4_psk: str | None = Field(None, max_length=128)
    camera_enabled: bool | None = None
    camera_host: str | None = Field(None, max_length=128)
    camera_onvif_port: int | None = Field(None, ge=1, le=65535)
    camera_rtsp_port: int | None = Field(None, ge=1, le=65535)
    camera_user: str | None = Field(None, max_length=64)
    camera_password: str | None = Field(None, max_length=128)
    camera_pre_roll_s: int | None = Field(None, ge=0, le=15)
    camera_post_roll_s: int | None = Field(None, ge=2, le=30)
    camera_retention_days: int | None = Field(None, ge=1, le=90)
    camera_max_gb: int | None = Field(None, ge=1, le=200)
    categories: list[CategoryUpdateIn] | None = None


def create_app(
    db: Database | None = None,
    printer: PrinterService | None = None,
    eet_service: EetService | None = None,
    start_eet_worker: bool = True,
    camera_service: CameraService | None = None,
    start_camera_worker: bool | None = None,
) -> FastAPI:
    database = db or Database()
    printer_svc = printer or PrinterService()
    eet_svc = eet_service or EetService(database)
    outbox_svc = OutboxService(database)
    orders_svc = OrdersSyncService(database)
    camera_svc = camera_service or CameraService(database)
    run_camera_worker = start_eet_worker if start_camera_worker is None else start_camera_worker

    worker_stop = threading.Event()
    worker_wake = threading.Event()

    _net_targets = (("1.1.1.1", 53), ("8.8.8.8", 53))
    _net_check_interval_s = 60.0
    _net_offline_alert_min = 15
    net_lock = threading.Lock()
    net_state: dict[str, Any] = {
        "online": True,
        "offline_since_mono": None,
        "last_checked_mono": 0.0,
    }

    def _probe_internet_online(timeout: float = 2.0) -> bool:
        for host, port in _net_targets:
            try:
                with socket.create_connection((host, port), timeout=timeout):
                    return True
            except OSError:
                continue
        return False

    def get_network_status() -> dict[str, Any]:
        with net_lock:
            online = bool(net_state["online"])
            since = net_state["offline_since_mono"]
            checked = net_state["last_checked_mono"] > 0.0
        offline_minutes = 0
        if not online and since is not None:
            offline_minutes = int((time.monotonic() - since) // 60)
        return {
            "online": online,
            "checked": checked,
            "offline_minutes": offline_minutes,
            "alert": (not online) and (offline_minutes >= _net_offline_alert_min),
            "threshold_minutes": _net_offline_alert_min,
        }

    def _eet_worker_loop() -> None:
        last_maint = 0.0
        last_orders_sync = 0.0
        last_net_check = 0.0
        while not worker_stop.is_set():
            try:
                eet_svc.process_queue_once(limit=20)
            except Exception:
                logger.exception("Chyba při zpracování EET fronty ve workeru")
            try:
                outbox_svc.process_email_queue_once(limit=10)
            except Exception:
                logger.exception("Chyba při zpracování e-mailové fronty ve workeru")
            now_mono = time.monotonic()
            if now_mono - last_orders_sync >= 20.0:
                last_orders_sync = now_mono
                try:
                    orders_svc.sync_once()
                except Exception:
                    logger.exception("Chyba při synchronizaci beta objednávek ve workeru")
            if now_mono - last_net_check >= _net_check_interval_s:
                last_net_check = now_mono
                is_online = _probe_internet_online(timeout=2.0)
                with net_lock:
                    net_state["last_checked_mono"] = now_mono
                    if is_online:
                        if not net_state["online"]:
                            logger.info("Připojení k internetu bylo obnoveno.")
                        net_state["online"] = True
                        net_state["offline_since_mono"] = None
                    else:
                        if net_state["online"]:
                            net_state["offline_since_mono"] = now_mono
                            logger.warning("Internet není dostupný (1.1.1.1/8.8.8.8).")
                        net_state["online"] = False
            if now_mono - last_maint >= 300.0:
                last_maint = now_mono
                try:
                    eet_svc.check_alerts_and_maintenance()
                except Exception:
                    logger.exception("Chyba při údržbě EET / certifikátu ve workeru")
                try:
                    outbox_svc.retry_gdrive_if_due(force=False)
                except Exception:
                    logger.exception("Chyba při opakování Google Drive zálohy ve workeru")
            worker_wake.wait(timeout=5.0)
            worker_wake.clear()

    @asynccontextmanager
    async def lifespan(_app: FastAPI):
        thread: threading.Thread | None = None
        if start_eet_worker:
            thread = threading.Thread(target=_eet_worker_loop, name="eet-queue-worker", daemon=True)
            thread.start()
        if run_camera_worker:
            camera_svc.start()
        try:
            yield
        finally:
            if run_camera_worker:
                camera_svc.stop()
            if thread is not None:
                worker_stop.set()
                worker_wake.set()
                thread.join(timeout=2.0)

    app = FastAPI(title="Pokladna", version=__version__, lifespan=lifespan)
    static_dir = APP_DIR / "static"
    if static_dir.exists():
        app.mount("/static", StaticFiles(directory=str(static_dir)), name="static")

    pin_lock = threading.Lock()
    pin_fail_state: dict[str, Any] = {"fails": 0, "locked_until": 0.0}
    PIN_MAX_FAILS = 5
    PIN_LOCK_SECONDS = 30.0

    def check_and_verify_pin(pin: str | None) -> bool:
        now_m = time.monotonic()
        with pin_lock:
            if now_m < pin_fail_state["locked_until"]:
                rem = max(1, int(pin_fail_state["locked_until"] - now_m))
                raise HTTPException(
                    status_code=429,
                    detail=f"Příliš mnoho chybných pokusů o PIN. Zkuste to za {rem} s.",
                )
        if not pin or not database.verify_pin(pin):
            with pin_lock:
                pin_fail_state["fails"] += 1
                if pin_fail_state["fails"] >= PIN_MAX_FAILS:
                    pin_fail_state["locked_until"] = time.monotonic() + PIN_LOCK_SECONDS
                    pin_fail_state["fails"] = 0
            return False
        with pin_lock:
            pin_fail_state["fails"] = 0
            pin_fail_state["locked_until"] = 0.0
        return True

    def require_pin(action_flag: str, pin_header: str | None) -> None:
        settings = database.get_public_settings()
        if not settings.get(action_flag, True):
            return
        if not check_and_verify_pin(pin_header):
            raise HTTPException(status_code=403, detail="Neplatný nebo chybějící PIN.")

    def _asset_version(filename: str) -> str:
        path = static_dir / filename
        try:
            return str(int(path.stat().st_mtime))
        except OSError:
            return "1"

    def _ui_version() -> str:
        return f"{_asset_version('index.html')}-{_asset_version('styles.css')}-{_asset_version('app.js')}"

    @app.middleware("http")
    async def attach_ui_version_header(request: Request, call_next: Any) -> Response:
        response = await call_next(request)
        if request.url.path.startswith("/api/"):
            response.headers["X-UI-Version"] = _ui_version()
        return response

    @app.get("/", include_in_schema=False)
    def index() -> HTMLResponse:
        html = (static_dir / "index.html").read_text(encoding="utf-8")
        css_v = _asset_version("styles.css")
        js_v = _asset_version("app.js")
        ui_v = _ui_version()
        html = re.sub(r"/static/styles\.css(?:\?v=[^\"']*)?", f"/static/styles.css?v={css_v}", html)
        html = re.sub(r"/static/app\.js(?:\?v=[^\"']*)?", f"/static/app.js?v={js_v}", html)
        html = html.replace("</head>", f'  <meta name="ui-version" content="{ui_v}" />\n</head>', 1)
        return HTMLResponse(content=html, headers={"Cache-Control": "no-cache", "X-UI-Version": ui_v})

    @app.get("/manifest.json", include_in_schema=False)
    def manifest() -> FileResponse:
        return FileResponse(str(static_dir / "manifest.json"), media_type="application/manifest+json")

    nameday_provider = NamedayProvider(allow_online=True)

    @app.get("/api/namedays")
    def get_namedays() -> dict[str, Any]:
        return nameday_provider.get_for_datetime(datetime.now(LOCAL_TZ))

    @app.get("/api/health")
    def health() -> dict[str, Any]:
        return {
            "status": "ok",
            "version": __version__,
            "ui_version": _ui_version(),
            "journal_mode": database.get_wal_status(),
            "time_local": datetime.now(LOCAL_TZ).isoformat(timespec="seconds"),
        }

    @app.get("/api/bootstrap")
    def bootstrap() -> dict[str, Any]:
        today = datetime.now(LOCAL_TZ).strftime("%Y-%m-%d")
        pub = database.get_public_settings()
        return {
            "version": __version__,
            "today": today,
            "categories": database.get_categories(),
            "settings": pub,
            "today_summary": database.compute_period_summary(date_from=today, date_to=today),
            "eet_status": eet_svc.get_status_summary(),
            "outbox_status": outbox_svc.get_status_summary(),
            "network_status": get_network_status(),
            "orders_new_count": database.count_new_orders() if pub.get("orders_beta_enabled", True) else 0,
            "orders_busy_level": pub.get("orders_busy_level", "normal"),
        }

    @app.post("/api/pin/verify")
    def verify_pin(body: PinVerifyIn) -> dict[str, bool]:
        if not check_and_verify_pin(body.pin):
            raise HTTPException(status_code=403, detail="Neplatný PIN.")
        return {"ok": True}

    @app.post("/api/receipts")
    def create_receipt(body: CreateReceiptIn) -> dict[str, Any]:
        try:
            receipt, created = database.create_sale_receipt(
                items_input=[it.model_dump() for it in body.items],
                payment_method=body.payment_method,
                cart_discount_type=body.cart_discount_type,
                cart_discount_value=body.cart_discount_value,
                cash_tendered_kc=body.cash_tendered_kc,
                terminal_ref=body.terminal_ref,
                client_request_id=body.client_request_id,
                voucher_redeemed_kc=body.voucher_redeemed_kc,
                order_id=body.order_id,
            )
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

        settings = database.get_public_settings()
        preview = format_receipt_text(receipt, width=settings["printer_width"], is_copy=False)
        receipt["preview_text"] = preview

        if created:
            # Okamžitě probuď asynchronní EET worker na pozadí (bez zdržení prodeje)
            worker_wake.set()
            open_drawer = int(receipt.get("cash_paid_halere") or 0) > 0
            if body.print_receipt:
                pr = printer_svc.print_text(preview, settings, open_drawer=open_drawer)
                database.log_print(
                    doc_kind="RECEIPT",
                    ref_id=receipt["id"],
                    is_copy=False,
                    driver=pr.driver,
                    status=pr.status,
                    preview_text=preview,
                    error_message=pr.error_message,
                )
                receipt["print_result"] = {
                    "driver": pr.driver,
                    "status": pr.status,
                    "drawer_opened": pr.drawer_opened,
                    "error_message": pr.error_message,
                }
            else:
                drawer_res = printer_svc.open_drawer(settings) if open_drawer else None
                receipt["print_result"] = {
                    "driver": drawer_res.driver if drawer_res else settings.get("printer_mode", "mock"),
                    "status": drawer_res.status if (drawer_res and drawer_res.status == "error") else "skipped",
                    "drawer_opened": bool(drawer_res and drawer_res.drawer_opened),
                    "error_message": drawer_res.error_message if drawer_res else None,
                }
        else:
            receipt["duplicate_ignored"] = True
            receipt["print_result"] = {
                "driver": settings.get("printer_mode", "mock"),
                "status": "duplicate_ignored",
                "drawer_opened": False,
                "error_message": None,
            }
        return receipt

    @app.get("/api/receipts")
    def list_receipts(
        date_from: str | None = Query(None),
        date_to: str | None = Query(None),
        search: str | None = Query(None),
        limit: int = Query(200, ge=1, le=1000),
    ) -> dict[str, Any]:
        rows = database.list_receipts(date_from=date_from, date_to=date_to, search=search, limit=limit)
        summary = database.compute_period_summary(date_from=date_from, date_to=date_to)
        return {"receipts": rows, "summary": summary}

    @app.get("/api/receipts/{receipt_id}")
    def get_receipt(receipt_id: int) -> dict[str, Any]:
        try:
            receipt = database.get_receipt(receipt_id)
        except LookupError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        settings = database.get_public_settings()
        receipt["preview_text"] = format_receipt_text(receipt, width=settings["printer_width"], is_copy=False)
        return receipt

    @app.post("/api/receipts/{receipt_id}/storno")
    def storno_receipt(
        receipt_id: int,
        body: StornoIn,
        x_pos_pin: str | None = Header(default=None),
    ) -> dict[str, Any]:
        require_pin("pin_protect_storno", x_pos_pin)
        try:
            storno = database.create_storno_receipt(receipt_id, reason=body.reason)
        except LookupError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        worker_wake.set()

        settings = database.get_public_settings()
        preview = format_receipt_text(storno, width=settings["printer_width"], is_copy=False)
        open_drawer = abs(int(storno.get("cash_paid_halere") or 0)) > 0
        storno["preview_text"] = preview
        if body.print_receipt:
            pr = printer_svc.print_text(preview, settings, open_drawer=open_drawer)
            database.log_print(
                doc_kind="RECEIPT",
                ref_id=storno["id"],
                is_copy=False,
                driver=pr.driver,
                status=pr.status,
                preview_text=preview,
                error_message=pr.error_message,
            )
            storno["print_result"] = {
                "driver": pr.driver,
                "status": pr.status,
                "drawer_opened": pr.drawer_opened,
                "error_message": pr.error_message,
            }
        else:
            drawer_res = printer_svc.open_drawer(settings) if open_drawer else None
            storno["print_result"] = {
                "driver": drawer_res.driver if drawer_res else settings.get("printer_mode", "mock"),
                "status": drawer_res.status if (drawer_res and drawer_res.status == "error") else "skipped",
                "drawer_opened": bool(drawer_res and drawer_res.drawer_opened),
                "error_message": drawer_res.error_message if drawer_res else None,
            }
        return storno

    @app.post("/api/receipts/{receipt_id}/reprint")
    def reprint_receipt(receipt_id: int) -> dict[str, Any]:
        try:
            receipt = database.get_receipt(receipt_id)
        except LookupError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        settings = database.get_public_settings()
        preview = format_receipt_text(receipt, width=settings["printer_width"], is_copy=True)
        pr = printer_svc.print_text(preview, settings, open_drawer=False)
        database.log_print(
            doc_kind="RECEIPT",
            ref_id=receipt["id"],
            is_copy=True,
            driver=pr.driver,
            status=pr.status,
            preview_text=preview,
            error_message=pr.error_message,
        )
        return {
            "preview_text": preview,
            "driver": pr.driver,
            "status": pr.status,
            "error_message": pr.error_message,
        }

    @app.post("/api/drawer/open")
    def open_drawer_manual() -> dict[str, Any]:
        settings = database.get_public_settings()
        pr = printer_svc.open_drawer(settings)
        database.log_audit_event(
            "DRAWER_OPENED_MANUAL",
            {"driver": pr.driver, "status": pr.status, "error": pr.error_message},
        )
        return {
            "driver": pr.driver,
            "status": pr.status,
            "drawer_opened": pr.drawer_opened,
            "error_message": pr.error_message,
        }

    @app.get("/api/drawer/status")
    def get_drawer_status() -> dict[str, Any]:
        settings = database.get_public_settings()
        return printer_svc.get_drawer_status(settings)

    @app.get("/api/reports/summary")
    def report_summary(
        mode: Literal["open_shift", "today", "month", "custom"] = Query("open_shift"),
        date_from: str | None = Query(None),
        date_to: str | None = Query(None),
        x_pos_pin: str | None = Header(default=None),
    ) -> dict[str, Any]:
        require_pin("pin_protect_zreport", x_pos_pin)
        now = datetime.now(LOCAL_TZ)
        if mode == "open_shift":
            summary = database.get_open_shift_summary()
            period_label = (
                f"Od uzávěrky {summary['since_z_report_no']}"
                if summary.get("since_z_report_no")
                else "Od začátku provozu"
            )
        elif mode == "today":
            today = now.strftime("%Y-%m-%d")
            summary = database.compute_period_summary(date_from=today, date_to=today)
            period_label = now.strftime("%d.%m.%Y")
        elif mode == "month":
            first_day = now.strftime("%Y-%m-01")
            today = now.strftime("%Y-%m-%d")
            summary = database.compute_period_summary(date_from=first_day, date_to=today)
            period_label = now.strftime("%m/%Y")
        else:
            summary = database.compute_period_summary(date_from=date_from, date_to=date_to)
            period_label = f"{date_from or '...'} až {date_to or '...'}"

        settings = database.get_public_settings()
        preview = format_report_text(
            title="Průběžná X-uzávěrka" if mode == "open_shift" else "Přehled tržeb",
            summary=summary,
            shop=settings,
            period_label=period_label,
            width=settings["printer_width"],
        )
        summary["period_label"] = period_label
        summary["preview_text"] = preview
        return summary

    @app.post("/api/reports/x/print")
    def print_x_report(
        mode: Literal["open_shift", "today", "month", "custom"] = Query("open_shift"),
        date_from: str | None = Query(None),
        date_to: str | None = Query(None),
        x_pos_pin: str | None = Header(default=None),
    ) -> dict[str, Any]:
        data = report_summary(mode=mode, date_from=date_from, date_to=date_to, x_pos_pin=x_pos_pin)
        settings = database.get_public_settings()
        pr = printer_svc.print_text(data["preview_text"], settings, open_drawer=False)
        database.log_print(
            doc_kind="X_REPORT",
            ref_id=None,
            is_copy=False,
            driver=pr.driver,
            status=pr.status,
            preview_text=data["preview_text"],
            error_message=pr.error_message,
        )
        return {
            "preview_text": data["preview_text"],
            "driver": pr.driver,
            "status": pr.status,
            "error_message": pr.error_message,
        }

    @app.post("/api/reports/z")
    def create_z_report(x_pos_pin: str | None = Header(default=None)) -> dict[str, Any]:
        require_pin("pin_protect_zreport", x_pos_pin)
        z = database.create_z_report()
        settings = database.get_public_settings()
        preview = format_report_text(
            title="Denní Z-uzávěrka",
            summary=z,
            shop=settings,
            report_no=z["report_no"],
            period_label=z.get("period_key") or "",
            width=settings["printer_width"],
        )
        pr = printer_svc.print_text(preview, settings, open_drawer=False)
        database.log_print(
            doc_kind="Z_REPORT",
            ref_id=z["id"],
            is_copy=False,
            driver=pr.driver,
            status=pr.status,
            preview_text=preview,
            error_message=pr.error_message,
        )
        z["preview_text"] = preview
        z["print_result"] = {
            "driver": pr.driver,
            "status": pr.status,
            "error_message": pr.error_message,
        }
        return z

    @app.get("/api/reports/z")
    def list_z_reports(
        date_from: str | None = Query(None),
        date_to: str | None = Query(None),
        x_pos_pin: str | None = Header(default=None),
    ) -> dict[str, Any]:
        require_pin("pin_protect_zreport", x_pos_pin)
        return {"z_reports": database.list_z_reports(date_from=date_from, date_to=date_to)}

    @app.get("/api/reports/z/{z_id}")
    def get_z_report(z_id: int, x_pos_pin: str | None = Header(default=None)) -> dict[str, Any]:
        require_pin("pin_protect_zreport", x_pos_pin)
        try:
            z = database.get_z_report(z_id)
        except LookupError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        settings = database.get_public_settings()
        is_monthly = z.get("report_kind") == "MONTHLY"
        period_lbl = z.get("period_key") or ""
        z["preview_text"] = format_report_text(
            title="Měsíční Z-uzávěrka" if is_monthly else "Denní Z-uzávěrka",
            summary=z,
            shop=settings,
            report_no=z["report_no"],
            period_label=period_lbl,
            width=settings["printer_width"],
        )
        return z

    @app.post("/api/reports/z/{z_id}/reprint")
    def reprint_z_report(z_id: int, x_pos_pin: str | None = Header(default=None)) -> dict[str, Any]:
        require_pin("pin_protect_zreport", x_pos_pin)
        try:
            z = database.get_z_report(z_id)
        except LookupError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        settings = database.get_public_settings()
        is_monthly = z.get("report_kind") == "MONTHLY"
        period_lbl = z.get("period_key") or ""
        preview = format_report_text(
            title="Měsíční Z-uzávěrka" if is_monthly else "Denní Z-uzávěrka",
            summary=z,
            shop=settings,
            report_no=z["report_no"],
            period_label=period_lbl,
            width=settings["printer_width"],
            is_copy=True,
        )
        pr = printer_svc.print_text(preview, settings, open_drawer=False)
        database.log_print(
            doc_kind="Z_REPORT",
            ref_id=z["id"],
            is_copy=True,
            driver=pr.driver,
            status=pr.status,
            preview_text=preview,
            error_message=pr.error_message,
        )
        return {
            "preview_text": preview,
            "driver": pr.driver,
            "status": pr.status,
            "error_message": pr.error_message,
        }

    @app.post("/api/reports/z/{z_id}/email")
    def email_z_report(
        z_id: int,
        body: ZReportEmailIn | None = None,
        x_pos_pin: str | None = Header(default=None),
    ) -> dict[str, Any]:
        require_pin("pin_protect_zreport", x_pos_pin)
        try:
            z = database.get_z_report(z_id)
        except LookupError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc

        recipients_override: list[str] | None = None
        if body is not None and body.recipient is not None and body.recipient.strip():
            parsed = [part.strip() for part in re.split(r"[,;]", body.recipient) if part.strip()]
            if not parsed or any("@" not in addr or " " in addr for addr in parsed):
                raise HTTPException(status_code=400, detail="Zadejte platnou e-mailovou adresu.")
            recipients_override = parsed

        raw_settings = database.get_all_settings()
        pub_settings = database.get_public_settings()
        is_monthly = z.get("report_kind") == "MONTHLY"
        period_lbl = z.get("period_key") or ""
        title = "Měsíční Z-uzávěrka" if is_monthly else "Denní Z-uzávěrka"
        text = format_report_text(
            title=title,
            summary=z,
            shop=pub_settings,
            report_no=z["report_no"],
            period_label=period_lbl,
            width=pub_settings["printer_width"],
        )

        subject = f"{pub_settings.get('shop_name', 'Pokladna')} – {title} {z['report_no']}"
        effective_recipients = recipients_override if recipients_override is not None else get_recipients(raw_settings)

        try:
            recipients = send_email_smtp(
                raw_settings,
                subject=subject,
                body_text=text,
                recipients_override=recipients_override,
            )
        except ValueError as exc:
            database.log_audit_event("Z_REPORT_EMAIL_ERROR", {"report_no": z["report_no"], "error": str(exc)}, ref_id=z["id"])
            raise HTTPException(status_code=400, detail=f"Chyba odeslání e-mailu: {exc}") from exc
        except Exception as exc:
            if not effective_recipients or not str(raw_settings.get("smtp_host", "") or "").strip():
                database.log_audit_event("Z_REPORT_EMAIL_ERROR", {"report_no": z["report_no"], "error": str(exc)}, ref_id=z["id"])
                raise HTTPException(status_code=400, detail=f"Chyba odeslání e-mailu: {exc}") from exc
            row = database.enqueue_email(
                kind="Z_REPORT_MANUAL",
                label=f"{title} {z['report_no']}",
                recipients=effective_recipients,
                subject=subject,
                body_text=text,
                dedup_key=f"z_manual:{z['id']}:{','.join(sorted(effective_recipients))}",
                initial_error=str(exc),
                next_retry_at_utc=_next_retry_iso(1),
                attempt_count=1,
            )
            worker_wake.set()
            database.log_audit_event(
                "Z_REPORT_EMAIL_QUEUED",
                {"report_no": z["report_no"], "outbox_id": row["id"], "error": str(exc)[:300]},
                ref_id=z["id"],
            )
            return {
                "ok": True,
                "queued": True,
                "outbox_id": row["id"],
                "recipients": effective_recipients,
                "error": str(exc),
            }

        database.log_audit_event("Z_REPORT_EMAILED", {"report_no": z["report_no"], "recipients": recipients}, ref_id=z["id"])
        return {"ok": True, "recipients": recipients}

    @app.post("/api/email/test")
    def test_email(x_pos_pin: str | None = Header(default=None)) -> dict[str, Any]:
        require_pin("pin_protect_settings", x_pos_pin)
        raw_settings = database.get_all_settings()
        pub_settings = database.get_public_settings()
        body = (
            f"Testovací e-mail z pokladny ({pub_settings.get('shop_name', 'Pokladna')}).\n"
            f"Čas odeslání: {datetime.now(LOCAL_TZ).strftime('%d.%m.%Y %H:%M:%S')}\n\n"
            "Měsíční uzávěrky budou chodit na tuto adresu automaticky."
        )
        try:
            recipients = send_email_smtp(
                raw_settings,
                subject=f"{pub_settings.get('shop_name', 'Pokladna')} – Testovací e-mail",
                body_text=body,
            )
        except Exception as exc:
            raise HTTPException(status_code=400, detail=f"Chyba odeslání e-mailu: {exc}") from exc
        database.log_audit_event("EMAIL_TEST_SENT", {"recipients": recipients})
        return {"ok": True, "recipients": recipients}

    @app.post("/api/email/stats-preview")
    def email_stats_preview(x_pos_pin: str | None = Header(default=None)) -> dict[str, Any]:
        require_pin("pin_protect_settings", x_pos_pin)
        try:
            return send_preview_stats_email(database)
        except Exception as exc:
            raise HTTPException(status_code=400, detail=f"Chyba odeslání statistiky: {exc}") from exc

    @app.get("/api/export/csv")
    def export_csv(
        date_from: str | None = Query(None),
        date_to: str | None = Query(None),
    ) -> Response:
        rows = database.export_receipts_rows(date_from=date_from, date_to=date_to)
        content = build_receipts_csv_bytes(rows)
        suffix = f"{date_from or 'vse'}_{date_to or 'dnes'}"
        return Response(
            content=content,
            media_type="text/csv; charset=utf-8",
            headers={"Content-Disposition": f'attachment; filename="pokladna_trzby_{suffix}.csv"'},
        )

    @app.get("/api/settings")
    def get_settings(x_pos_pin: str | None = Header(default=None)) -> dict[str, Any]:
        require_pin("pin_protect_settings", x_pos_pin)
        return {
            "settings": database.get_public_settings(),
            "categories": database.get_categories(),
            "backups": database.list_backups(),
            "journal_mode": database.get_wal_status(),
            "db_path": str(database.db_path),
            "eet_status": eet_svc.get_status_summary(),
        }

    @app.put("/api/settings")
    def update_settings(
        body: SettingsUpdateIn,
        x_pos_pin: str | None = Header(default=None),
    ) -> dict[str, Any]:
        require_pin("pin_protect_settings", x_pos_pin)
        raw = body.model_dump(exclude_none=True)
        cats = raw.pop("categories", None)
        try:
            database.update_settings_and_categories(raw, cats)
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        camera_svc.notify_config_changed()
        return {
            "settings": database.get_public_settings(),
            "categories": database.get_categories(),
        }

    @app.put("/api/settings/pin")
    def update_pin(body: PinUpdateIn) -> dict[str, bool]:
        if not check_and_verify_pin(body.current_pin):
            raise HTTPException(status_code=403, detail="Současný PIN není správný.")
        try:
            database.update_pin(body.new_pin)
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        return {"ok": True}

    @app.post("/api/printer/test")
    def test_printer(x_pos_pin: str | None = Header(default=None)) -> dict[str, Any]:
        require_pin("pin_protect_settings", x_pos_pin)
        settings = database.get_public_settings()
        preview = format_test_receipt(settings, width=settings["printer_width"])
        pr = printer_svc.print_text(preview, settings, open_drawer=False)
        database.log_print(
            doc_kind="TEST",
            ref_id=None,
            is_copy=False,
            driver=pr.driver,
            status=pr.status,
            preview_text=preview,
            error_message=pr.error_message,
        )
        return {
            "preview_text": preview,
            "driver": pr.driver,
            "status": pr.status,
            "error_message": pr.error_message,
        }

    @app.post("/api/backups/create")
    def create_backup(x_pos_pin: str | None = Header(default=None)) -> dict[str, Any]:
        require_pin("pin_protect_settings", x_pos_pin)
        info = database.create_backup()
        return {"backup": info, "backups": database.list_backups()}

    @app.get("/api/eet/status")
    def get_eet_status() -> dict[str, Any]:
        st = eet_svc.get_status_summary()
        st["outbox_status"] = outbox_svc.get_status_summary()
        st["network_status"] = get_network_status()
        return st

    @app.get("/api/outbox/status")
    def get_outbox_status() -> dict[str, Any]:
        return outbox_svc.get_status_summary()

    @app.get("/api/router/wisp-list")
    def get_router_wisp_list(
        request: Request,
        authorization: str | None = Header(default=None),
    ) -> PlainTextResponse:
        client_host = request.client.host if request.client else ""
        if client_host not in ("192.168.77.1", "127.0.0.1", "::1", "testclient"):
            raise HTTPException(status_code=403, detail="Přístup povolen pouze z routeru.")
        all_settings = database.get_all_settings()
        expected = all_settings.get("wisp_router_token", "").strip()
        provided = ""
        if authorization and authorization.lower().startswith("bearer "):
            provided = authorization[7:].strip()
        if not expected or not provided or not hmac.compare_digest(expected, provided):
            raise HTTPException(status_code=401, detail="Neplatný token.")
        lines: list[str] = []
        for idx in range(1, 5):
            ssid = all_settings.get(f"wisp_ap_{idx}_ssid", "").replace("\t", "").replace("\r", "").replace("\n", "").strip()
            psk = all_settings.get(f"wisp_ap_{idx}_psk", "").replace("\t", "").replace("\r", "").replace("\n", "").strip()
            if ssid and psk:
                lines.append(f"{ssid}\t{psk}")
        body = ("\n".join(lines) + "\n") if lines else ""
        return PlainTextResponse(body, headers={"Cache-Control": "no-store"})

    @app.post("/api/outbox/process")
    def process_outbox_now() -> dict[str, Any]:
        database.force_retry_all_outbox()
        email_res = outbox_svc.process_email_queue_once(limit=50)
        gdrive_res = outbox_svc.retry_gdrive_if_due(force=False)
        return {
            "email": email_res,
            "gdrive": gdrive_res,
            "outbox_status": outbox_svc.get_status_summary(),
        }

    @app.delete("/api/outbox/{outbox_id}")
    def cancel_outbox_item(
        outbox_id: int,
        x_pos_pin: str | None = Header(default=None),
    ) -> dict[str, Any]:
        require_pin("pin_protect_settings", x_pos_pin)
        ok = database.cancel_outbox_email(outbox_id)
        if not ok:
            raise HTTPException(status_code=404, detail="Položka ve frontě nebyla nalezena.")
        return {"ok": True, "outbox_status": outbox_svc.get_status_summary()}

    @app.post("/api/eet/verify")
    def verify_eet_connection(x_pos_pin: str | None = Header(default=None)) -> dict[str, Any]:
        require_pin("pin_protect_settings", x_pos_pin)
        try:
            return eet_svc.verify_connection()
        except Exception as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    @app.post("/api/eet/cert/upload")
    async def upload_eet_cert(
        file: UploadFile = File(...),
        password: str = Form(...),
        x_pos_pin: str | None = Header(default=None),
    ) -> dict[str, Any]:
        require_pin("pin_protect_settings", x_pos_pin)
        content = await file.read()
        try:
            res = eet_svc.upload_certificate(file.filename or "cert.p12", content, password)
        except Exception as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        worker_wake.set()
        res["eet_status"] = eet_svc.get_status_summary()
        return res

    @app.post("/api/eet/cert/renew")
    def renew_eet_cert(
        force: bool = Query(True),
        x_pos_pin: str | None = Header(default=None),
    ) -> dict[str, Any]:
        require_pin("pin_protect_settings", x_pos_pin)
        try:
            res = eet_svc.renew_certificate_now(force=force)
        except Exception as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        res["eet_status"] = eet_svc.get_status_summary()
        return res

    @app.post("/api/eet/queue/process")
    def process_eet_queue() -> dict[str, Any]:
        res = eet_svc.process_queue_once(limit=50)
        res["eet_status"] = eet_svc.get_status_summary()
        return res

    @app.post("/api/receipts/{receipt_id}/eet/retry")
    def retry_receipt_eet(receipt_id: int) -> dict[str, Any]:
        try:
            database.requeue_eet_submission(receipt_id)
        except LookupError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        process_res = eet_svc.process_queue_once(limit=20)
        receipt = database.get_receipt(receipt_id)
        return {
            "receipt": receipt,
            "process_result": process_res,
            "eet_status": eet_svc.get_status_summary(),
        }

    # --- Beta Online Objednávky ---

    @app.get("/api/orders")
    def list_orders(
        status: str | None = Query(None),
        limit: int = Query(100, ge=1, le=200),
    ) -> dict[str, Any]:
        pub = database.get_public_settings()
        return {
            "orders": database.list_orders(status=status, limit=limit),
            "new_count": database.count_new_orders(),
            "busy_level": pub.get("orders_busy_level", "normal"),
            "beta_enabled": pub.get("orders_beta_enabled", True),
            "cloud_configured": bool(pub.get("orders_cloud_url") and pub.get("orders_api_token_set")),
            "cloud_url": pub.get("orders_cloud_url", ""),
            "last_sync_at": pub.get("orders_last_sync_at", ""),
            "last_sync_error": pub.get("orders_last_sync_error", ""),
        }

    @app.post("/api/orders/sync")
    def sync_orders_now() -> dict[str, Any]:
        res = orders_svc.sync_once()
        worker_wake.set()
        pub = database.get_public_settings()
        return {
            "sync_result": res,
            "orders": database.list_orders(limit=100),
            "new_count": database.count_new_orders(),
            "busy_level": pub.get("orders_busy_level", "normal"),
            "last_sync_at": pub.get("orders_last_sync_at", ""),
            "last_sync_error": pub.get("orders_last_sync_error", ""),
        }

    @app.post("/api/orders/busy")
    def set_orders_busy(body: OrderBusyIn) -> dict[str, Any]:
        try:
            return orders_svc.push_busy_level(body.busy_level)
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    @app.post("/api/orders/demo")
    def create_demo_order() -> dict[str, Any]:
        order = database.create_demo_order()
        return {"order": order, "new_count": database.count_new_orders()}

    @app.post("/api/orders/{order_id}/decision")
    def decide_order(order_id: int, body: OrderDecisionIn) -> dict[str, Any]:
        try:
            updated = database.update_order_status(order_id, body.status, body.staff_comment)
        except LookupError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

        cloud_res = orders_svc.push_status(updated["order_code"], body.status, body.staff_comment)
        email_res = orders_svc.send_decision_email(updated, body.status, body.staff_comment)
        worker_wake.set()
        return {
            "order": updated,
            "new_count": database.count_new_orders(),
            "cloud_result": cloud_res,
            "email_result": email_res,
        }

    @app.get("/api/orders/{order_id}/ticket-preview")
    def preview_order_ticket(order_id: int) -> dict[str, Any]:
        try:
            order = database.get_order(order_id)
        except LookupError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        settings = database.get_public_settings()
        preview = format_order_ticket_text(order, shop=settings, width=settings["printer_width"])
        return {
            "preview_text": preview,
            "driver": settings.get("printer_mode", "mock"),
        }

    @app.post("/api/orders/{order_id}/print-ticket")
    def print_order_ticket(order_id: int) -> dict[str, Any]:
        try:
            order = database.get_order(order_id)
        except LookupError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        settings = database.get_public_settings()
        preview = format_order_ticket_text(order, shop=settings, width=settings["printer_width"])
        pr = printer_svc.print_text(preview, settings, open_drawer=False)
        database.log_print(
            doc_kind="TEST",
            ref_id=order["id"],
            is_copy=False,
            driver=pr.driver,
            status=pr.status,
            preview_text=preview,
            error_message=pr.error_message,
        )
        return {
            "preview_text": preview,
            "driver": pr.driver,
            "status": pr.status,
            "error_message": pr.error_message,
        }

    # --- Kamera před výlohou (TP-Link VIGI) ---

    @app.get("/api/camera/status")
    def get_camera_status() -> dict[str, Any]:
        return camera_svc.get_status()

    @app.get("/api/camera/events")
    def get_camera_events(
        date: str | None = Query(None),
        limit: int = Query(100, ge=1, le=500),
    ) -> dict[str, Any]:
        return camera_svc.list_events(date_str=date, limit=limit)

    @app.get("/api/camera/media/{event_id}/{filename}")
    def get_camera_media(event_id: str, filename: str) -> FileResponse:
        path = camera_svc.get_media_path(event_id, filename)
        if path is None:
            raise HTTPException(status_code=404, detail="Soubor nebyl nalezen.")
        media_type = "video/mp4" if filename.endswith(".mp4") else "image/jpeg"
        return FileResponse(path, media_type=media_type)

    @app.get("/api/camera/snapshot")
    def get_camera_snapshot() -> Response:
        try:
            data = camera_svc.grab_live_snapshot()
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        except Exception as exc:
            raise HTTPException(status_code=502, detail=str(exc)) from exc
        return Response(
            content=data,
            media_type="image/jpeg",
            headers={"Cache-Control": "no-store"},
        )

    @app.get("/api/camera/stream")
    def get_camera_stream(mode: Literal["split", "full"] = Query("split")) -> StreamingResponse:
        try:
            gen = camera_svc.iter_mjpeg_stream(mode=mode)
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        return StreamingResponse(
            gen,
            media_type="multipart/x-mixed-replace; boundary=frame",
            headers={"Cache-Control": "no-store"},
        )

    @app.post("/api/camera/test")
    def test_camera_connection(x_pos_pin: str | None = Header(default=None)) -> dict[str, Any]:
        require_pin("pin_protect_settings", x_pos_pin)
        try:
            return camera_svc.test_connection()
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        except Exception as exc:
            raise HTTPException(status_code=502, detail=str(exc)) from exc

    return app


app = create_app()
