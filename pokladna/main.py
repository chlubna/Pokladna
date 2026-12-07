"""FastAPI backend pro pokladní aplikaci."""

from __future__ import annotations

import csv
import io
from datetime import datetime
from pathlib import Path
from typing import Any, Literal

from fastapi import FastAPI, Header, HTTPException, Query
from fastapi.responses import FileResponse, Response
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field

from . import __version__
from .config import APP_DIR, LOCAL_TZ
from .db import Database
from .printer import (
    PrinterService,
    fmt_kc,
    format_receipt_text,
    format_report_text,
    format_test_receipt,
)


class ReceiptItemIn(BaseModel):
    category_id: int = Field(..., ge=1, le=4)
    quantity: int = Field(1, ge=1, le=9999)
    unit_price_kc: int = Field(..., ge=1, le=9_999_999)
    discount_type: Literal["none", "percent", "amount"] = "none"
    discount_value: int = Field(0, ge=0)


class CreateReceiptIn(BaseModel):
    items: list[ReceiptItemIn] = Field(..., min_length=1)
    payment_method: Literal["cash", "card"]
    cart_discount_type: Literal["none", "percent", "amount"] = "none"
    cart_discount_value: int = Field(0, ge=0)
    cash_tendered_kc: int | None = Field(None, ge=0)
    terminal_ref: str | None = None
    client_request_id: str | None = Field(None, max_length=64)


class StornoIn(BaseModel):
    reason: str = Field("", max_length=200)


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
    shop_premise: str | None = None
    shop_address: str | None = None
    shop_ico: str | None = None
    shop_dic: str | None = None
    receipt_footer: str | None = None
    printer_mode: Literal["mock", "epson_usb"] | None = None
    printer_device: str | None = None
    printer_codepage: str | None = None
    printer_width: int | None = Field(None, ge=32, le=48)
    drawer_pin: int | None = Field(None, ge=0, le=1)
    pin_protect_app: bool | None = None
    pin_protect_settings: bool | None = None
    pin_protect_storno: bool | None = None
    pin_protect_zreport: bool | None = None
    receipt_prefix: str | None = None
    categories: list[CategoryUpdateIn] | None = None


def create_app(db: Database | None = None, printer: PrinterService | None = None) -> FastAPI:
    database = db or Database()
    printer_svc = printer or PrinterService()

    app = FastAPI(title="Pokladna", version=__version__)
    static_dir = APP_DIR / "static"
    if static_dir.exists():
        app.mount("/static", StaticFiles(directory=str(static_dir)), name="static")

    def require_pin(action_flag: str, pin_header: str | None) -> None:
        settings = database.get_public_settings()
        if not settings.get(action_flag, True):
            return
        if not pin_header or not database.verify_pin(pin_header):
            raise HTTPException(status_code=403, detail="Neplatný nebo chybějící PIN.")

    @app.get("/", include_in_schema=False)
    def index() -> FileResponse:
        return FileResponse(str(static_dir / "index.html"))

    @app.get("/manifest.json", include_in_schema=False)
    def manifest() -> FileResponse:
        return FileResponse(str(static_dir / "manifest.json"), media_type="application/manifest+json")

    @app.get("/api/health")
    def health() -> dict[str, Any]:
        return {
            "status": "ok",
            "version": __version__,
            "journal_mode": database.get_wal_status(),
            "time_local": datetime.now(LOCAL_TZ).isoformat(timespec="seconds"),
        }

    @app.get("/api/bootstrap")
    def bootstrap() -> dict[str, Any]:
        today = datetime.now(LOCAL_TZ).strftime("%Y-%m-%d")
        return {
            "version": __version__,
            "today": today,
            "categories": database.get_categories(),
            "settings": database.get_public_settings(),
            "today_summary": database.compute_period_summary(date_from=today, date_to=today),
        }

    @app.post("/api/pin/verify")
    def verify_pin(body: PinVerifyIn) -> dict[str, bool]:
        if not database.verify_pin(body.pin):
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
            )
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

        settings = database.get_public_settings()
        preview = format_receipt_text(receipt, width=settings["printer_width"], is_copy=False)
        receipt["preview_text"] = preview

        if created:
            open_drawer = receipt["payment_method"] == "cash"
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

        settings = database.get_public_settings()
        preview = format_receipt_text(storno, width=settings["printer_width"], is_copy=False)
        open_drawer = storno["payment_method"] == "cash"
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
        storno["preview_text"] = preview
        storno["print_result"] = {
            "driver": pr.driver,
            "status": pr.status,
            "drawer_opened": pr.drawer_opened,
            "error_message": pr.error_message,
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

    @app.get("/api/reports/summary")
    def report_summary(
        mode: Literal["open_shift", "today", "month", "custom"] = Query("open_shift"),
        date_from: str | None = Query(None),
        date_to: str | None = Query(None),
    ) -> dict[str, Any]:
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
    ) -> dict[str, Any]:
        data = report_summary(mode=mode, date_from=date_from, date_to=date_to)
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
    def list_z_reports() -> dict[str, Any]:
        return {"z_reports": database.list_z_reports()}

    @app.get("/api/reports/z/{z_id}")
    def get_z_report(z_id: int) -> dict[str, Any]:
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
    def reprint_z_report(z_id: int) -> dict[str, Any]:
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

    @app.get("/api/export/csv")
    def export_csv(
        date_from: str | None = Query(None),
        date_to: str | None = Query(None),
    ) -> Response:
        rows = database.export_receipts_rows(date_from=date_from, date_to=date_to)
        buf = io.StringIO()
        writer = csv.writer(buf, delimiter=";", lineterminator="\r\n")
        writer.writerow(
            [
                "Číslo dokladu",
                "Typ",
                "Datum a čas",
                "Účetní den",
                "Způsob platby",
                "Celkem s DPH (Kč)",
                "Základ DPH (Kč)",
                "DPH celkem (Kč)",
                "Základ 21% (Kč)",
                "DPH 21% (Kč)",
                "Celkem 21% (Kč)",
                "Základ 12% (Kč)",
                "DPH 12% (Kč)",
                "Celkem 12% (Kč)",
                "Celkem 0% (Kč)",
                "Storno dokladu",
                "Datum původního dokladu",
                "Důvod storna",
            ]
        )

        def _csv_num(halere: int) -> str:
            return fmt_kc(halere).replace(" ", "")

        for r in rows:
            vb = r["vat_by_rate"]
            v21 = vb.get(21, {"net_halere": 0, "vat_halere": 0, "gross_halere": 0})
            v12 = vb.get(12, {"net_halere": 0, "vat_halere": 0, "gross_halere": 0})
            v0 = vb.get(0, {"gross_halere": 0})
            writer.writerow(
                [
                    r["receipt_no"],
                    "Prodej" if r["doc_type"] == "SALE" else "Storno",
                    r["created_at_local"],
                    r["business_date"],
                    "Hotovost" if r["payment_method"] == "cash" else "Karta",
                    _csv_num(r["total_halere"]),
                    _csv_num(r["net_total_halere"]),
                    _csv_num(r["vat_total_halere"]),
                    _csv_num(v21["net_halere"]),
                    _csv_num(v21["vat_halere"]),
                    _csv_num(v21["gross_halere"]),
                    _csv_num(v12["net_halere"]),
                    _csv_num(v12["vat_halere"]),
                    _csv_num(v12["gross_halere"]),
                    _csv_num(v0["gross_halere"]),
                    r.get("storno_of_no") or "",
                    r.get("storno_of_date") or "",
                    r.get("storno_reason") or "",
                ]
            )

        suffix = f"{date_from or 'vse'}_{date_to or 'dnes'}"
        content = ("\ufeff" + buf.getvalue()).encode("utf-8")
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
        return {
            "settings": database.get_public_settings(),
            "categories": database.get_categories(),
        }

    @app.put("/api/settings/pin")
    def update_pin(body: PinUpdateIn) -> dict[str, bool]:
        if not database.verify_pin(body.current_pin):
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

    return app


app = create_app()
