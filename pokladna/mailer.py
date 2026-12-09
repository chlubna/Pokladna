"""Odesílání měsíčních uzávěrek a CSV příloh e-mailem přes SMTP (SSL/STARTTLS)."""

from __future__ import annotations

import csv
import io
import smtplib
import ssl
from email.message import EmailMessage
from typing import Any

from .printer import fmt_kc


def build_receipts_csv_bytes(rows: list[dict[str, Any]]) -> bytes:
    """Vygeneruje CSV s UTF-8 BOM a oddělovačem ';' připravené pro český Excel."""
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
            "Hotově (Kč)",
            "Kartou (Kč)",
            "Uplatněný poukaz (Kč)",
            "Prodej poukazů (Kč)",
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

    def _pay_label(r: dict[str, Any]) -> str:
        v_red = int(r.get("voucher_redeemed_halere") or 0)
        c_paid = int(r.get("cash_paid_halere") or 0)
        k_paid = int(r.get("card_paid_halere") or 0)
        if v_red != 0:
            if c_paid == 0 and k_paid == 0:
                return "Poukaz"
            if c_paid != 0:
                return "Poukaz + Hotovost"
            return "Poukaz + Karta"
        if r["payment_method"] == "bank_transfer":
            return "Převod / QR"
        return "Hotovost" if r["payment_method"] == "cash" else "Karta"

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
                _pay_label(r),
                _csv_num(r["total_halere"]),
                _csv_num(int(r.get("cash_paid_halere") or 0)),
                _csv_num(int(r.get("card_paid_halere") or 0)),
                _csv_num(int(r.get("voucher_redeemed_halere") or 0)),
                _csv_num(int(r.get("voucher_sold_halere") or 0)),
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

    return ("\ufeff" + buf.getvalue()).encode("utf-8")


def get_recipients(settings: dict[str, Any]) -> list[str]:
    out = []
    for key in ("report_email_1", "report_email_2"):
        val = str(settings.get(key, "") or "").strip()
        if val and "@" in val and val not in out:
            out.append(val)
    return out


def send_email_smtp(
    settings: dict[str, Any],
    subject: str,
    body_text: str,
    attachment: tuple[str, bytes, str] | None = None,
    recipients_override: list[str] | None = None,
    body_html: str | None = None,
) -> list[str]:
    """Odešle e-mail na nakonfigurované adresy (nebo na recipients_override)."""
    recipients = recipients_override if recipients_override is not None else get_recipients(settings)
    if not recipients:
        raise ValueError("Není nastavena žádná cílová e-mailová adresa.")

    host = str(settings.get("smtp_host", "") or "").strip()
    port = int(settings.get("smtp_port", 465) or 465)
    user = str(settings.get("smtp_user", "") or "").strip()
    password = str(settings.get("smtp_password", "") or "")
    sender = str(settings.get("smtp_from", "") or "").strip() or user

    if not host:
        raise ValueError("Není nastaven SMTP server (např. smtp.gmail.com nebo smtp.seznam.cz).")
    if not sender:
        raise ValueError("Není nastaven odesílatel (SMTP uživatel / e-mail).")

    msg = EmailMessage()
    msg["Subject"] = subject
    msg["From"] = sender
    msg["To"] = ", ".join(recipients)
    msg.set_content(body_text, charset="utf-8")
    if body_html:
        msg.add_alternative(body_html, subtype="html", charset="utf-8")

    if attachment is not None:
        filename, content_bytes, mime_subtype = attachment
        msg.add_attachment(content_bytes, maintype="text", subtype=mime_subtype, filename=filename)

    ctx = ssl.create_default_context()
    if port == 465:
        with smtplib.SMTP_SSL(host, port, timeout=15, context=ctx) as server:
            if user and password:
                server.login(user, password)
            server.send_message(msg)
    else:
        with smtplib.SMTP(host, port, timeout=15) as server:
            server.ehlo()
            if server.has_extn("starttls"):
                server.starttls(context=ctx)
                server.ehlo()
            if user and password:
                server.login(user, password)
            server.send_message(msg)

    return recipients
