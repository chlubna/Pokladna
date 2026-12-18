"""Formátování účtenek/uzávěrek a tiskový ovladač (Mock + Epson TM-T88V ESC/POS)."""

from __future__ import annotations

import logging
import os
import select
import threading
import time
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Any

from .config import LOCAL_TZ, VOUCHER_CATEGORY_ID

logger = logging.getLogger("pokladna.printer")

# ESC/POS konstanty pro Epson TM-T88V + pokladní zásuvku Virtuos C410 (RJ11/DK)
ESC = b"\x1b"
GS = b"\x1d"
CMD_INIT = ESC + b"@"
CMD_CODEPAGE_PC852 = ESC + b"t\x12"  # Epson TM-T88V: Page 18 (0x12) = PC852 (Latin2 / čeština)
CMD_ALIGN_LEFT = ESC + b"a\x00"
CMD_ALIGN_CENTER = ESC + b"a\x01"
CMD_BOLD_ON = ESC + b"E\x01"
CMD_BOLD_OFF = ESC + b"E\x00"
CMD_DOUBLE_H_ON = GS + b"!\x01"
CMD_NORMAL_SIZE = GS + b"!\x00"
CMD_CUT_PARTIAL = GS + b"V\x42\x03"
CMD_STATUS_REALTIME_PRINTER = b"\x10\x04\x01"  # DLE EOT 1 (bit 2 = DK pin 3: 1=otevřeno, 0=zavřeno)

# Typografické Unicode znaky, které nejsou v CP852 a při errors="replace" by se vytiskly jako '?'
_PRINTER_CHAR_REPLACEMENTS = str.maketrans(
    {
        "\u2010": "-",   # hyphen
        "\u2011": "-",   # non-breaking hyphen
        "\u2012": "-",   # figure dash
        "\u2013": "-",   # en-dash (např. 30–35 cm)
        "\u2014": "-",   # em-dash
        "\u2212": "-",   # minus sign
        "\u2026": "...", # výpustka …
        "\u201e": '"',   # česká dolní uvozovka „
        "\u201c": '"',   # horní uvozovka “
        "\u201d": '"',   # horní uvozovka ”
        "\u00ab": '"',   # «
        "\u00bb": '"',   # »
        "\u2018": "'",   # ‘
        "\u2019": "'",   # ’
        "\u201a": "'",   # ‚
        "\u00a0": " ",   # pevná mezera NBSP
        "\u202f": " ",   # úzká pevná mezera
        "\u2009": " ",   # tenká mezera
        "\u2022": "-",   # odrážka •
        "\u00b7": "-",   # střední tečka ·
    }
)


def normalize_printer_text(text: str) -> str:
    """Nahradí typografické znaky mimo CP852 (např. pomlčku '–' v 30–35 cm) za bezpečné ASCII znaky."""
    return text.translate(_PRINTER_CHAR_REPLACEMENTS)


def fmt_kc(halere: int) -> str:
    """Formátuje haléře na český formát (např. 12500 -> '125,00', celé -> '125 Kč' při celých)."""
    sign = "-" if halere < 0 else ""
    abs_h = abs(halere)
    kc = abs_h // 100
    rem = abs_h % 100
    kc_str = f"{kc:,}".replace(",", " ")
    return f"{sign}{kc_str},{rem:02d}"


def fmt_kc_whole(halere: int) -> str:
    sign = "-" if halere < 0 else ""
    abs_h = abs(halere)
    kc = abs_h // 100
    rem = abs_h % 100
    kc_str = f"{kc:,}".replace(",", " ")
    if rem == 0:
        return f"{sign}{kc_str} Kč"
    return f"{sign}{kc_str},{rem:02d} Kč"


def fmt_dt_local(iso_str: str | None) -> str:
    if not iso_str:
        return "-"
    try:
        dt = datetime.fromisoformat(iso_str).astimezone(LOCAL_TZ)
        return dt.strftime("%d.%m.%Y %H:%M:%S")
    except ValueError:
        return iso_str


def _lr(left: str, right: str, width: int) -> str:
    space = width - len(left) - len(right)
    if space >= 1:
        return f"{left}{' ' * space}{right}"
    max_left = max(1, width - len(right) - 1)
    return f"{left[:max_left]} {right}"


def _center(text: str, width: int) -> str:
    if len(text) >= width:
        return text[:width]
    pad = (width - len(text)) // 2
    return (" " * pad) + text


def _wrap_text(text: str, width: int) -> list[str]:
    """Jednoduché zalomení dlouhého řádku po slovech na maximálně `width` znaků."""
    text = text.strip()
    if len(text) <= width:
        return [text]
    out: list[str] = []
    cur = ""
    for word in text.split(" "):
        if not cur:
            while len(word) > width:
                out.append(word[:width])
                word = word[width:]
            cur = word
        elif len(cur) + 1 + len(word) <= width:
            cur = f"{cur} {word}"
        else:
            out.append(cur)
            while len(word) > width:
                out.append(word[:width])
                word = word[width:]
            cur = word
    if cur:
        out.append(cur)
    return out


def _format_vat_lines(vat_rows: list[dict[str, Any]], width: int) -> list[str]:
    """Formátuje rozpis DPH pro 80mm (42 zn.) i úzký 56–58mm papír (30–32 zn.)."""
    if not vat_rows:
        return []
    out = ["Rozpis DPH:"]
    if width >= 38:
        out.append(_lr("Sazba    Základ       DPH", "Celkem", width))
        for v in vat_rows:
            rate_s = f"{v['vat_rate']:>2}%"
            net_s = fmt_kc(v["net_halere"]).rjust(10)
            vat_s = fmt_kc(v["vat_halere"]).rjust(9)
            gross_s = fmt_kc(v["gross_halere"])
            out.append(_lr(f"{rate_s} {net_s} {vat_s}", gross_s, width))
        return out

    # Úzký papír (56–58 mm, 30–32 znaků): kompaktní 1řádkový nebo 2řádkový rozpis bez ořezu
    compact_rows: list[tuple[str, str, str, str]] = []
    fits_one_line = True
    for v in vat_rows:
        rate_s = f"{v['vat_rate']:>2}%"
        net_s = fmt_kc(v["net_halere"])
        vat_s = fmt_kc(v["vat_halere"])
        gross_s = fmt_kc(v["gross_halere"])
        compact_rows.append((rate_s, net_s, vat_s, gross_s))
        if len(f"{rate_s} {net_s} {vat_s}") + 1 + len(gross_s) > width:
            fits_one_line = False

    if fits_one_line:
        out.append(_lr("DPH  Základ    Daň", "Celkem", width))
        for rate_s, net_s, vat_s, gross_s in compact_rows:
            left_part = f"{rate_s} {net_s.rjust(8)} {vat_s.rjust(6)}"
            if len(left_part) + 1 + len(gross_s) > width:
                left_part = f"{rate_s} {net_s} {vat_s}"
            out.append(_lr(left_part, gross_s, width))
    else:
        for rate_s, net_s, vat_s, gross_s in compact_rows:
            out.append(_lr(f"{rate_s} Celkem:", gross_s, width))
            detail = f"  Zák:{net_s} DPH:{vat_s}"
            if len(detail) <= width:
                out.append(detail)
            else:
                out.append(_lr("  Základ:", net_s, width))
                out.append(_lr("  DPH:", vat_s, width))
    return out


def format_receipt_text(receipt: dict[str, Any], width: int = 42, is_copy: bool = False) -> str:
    sep = "-" * width
    dsep = "=" * width
    shop = receipt.get("shop") or {}
    lines: list[str] = []

    if is_copy:
        lines.append(_center("*** KOPIE DOKLADU ***", width))
        lines.append(sep)
    if receipt.get("doc_type") == "STORNO":
        lines.append(_center("*** STORNO DOKLAD ***", width))
        lines.append(sep)

    if shop.get("shop_name"):
        lines.append(_center(shop["shop_name"], width))
    if shop.get("shop_owner"):
        lines.append(_center(shop["shop_owner"], width))
    if shop.get("shop_premise"):
        lines.append(_center(shop["shop_premise"], width))
    if shop.get("shop_address"):
        lines.append(_center(shop["shop_address"], width))
    if shop.get("shop_phone"):
        phone_val = str(shop["shop_phone"]).strip()
        if phone_val:
            phone_line = phone_val if phone_val.lower().startswith("telefon") else f"telefon: {phone_val}"
            lines.append(_center(phone_line, width))

    id_parts = []
    if shop.get("shop_ico"):
        id_parts.append(f"IČO: {shop['shop_ico']}")
    if shop.get("shop_dic"):
        id_parts.append(f"DIČ: {shop['shop_dic']}")
    if id_parts:
        lines.append(_center("  ".join(id_parts), width))

    lines.append(sep)
    lines.append(_lr("Doklad č.:", str(receipt["receipt_no"]), width))
    lines.append(_lr("Datum:", fmt_dt_local(receipt.get("created_at_local")), width))
    v_red = int(receipt.get("voucher_redeemed_halere") or 0)
    c_paid = int(receipt.get("cash_paid_halere") or 0)
    k_paid = int(receipt.get("card_paid_halere") or 0)
    if v_red != 0:
        if c_paid == 0 and k_paid == 0:
            pay_label = "Dárkový poukaz"
        elif c_paid != 0:
            pay_label = "Poukaz + Hotovost"
        else:
            pay_label = "Poukaz + Karta"
    elif receipt.get("payment_method") == "bank_transfer":
        pay_label = "Bankovní převod / QR"
    else:
        pay_label = "Hotovost" if receipt.get("payment_method") == "cash" else "Platební karta"
    lines.append(_lr("Platba:", pay_label, width))
    if receipt.get("storno_of_no"):
        lines.append(_lr("Storno k dokladu:", str(receipt["storno_of_no"]), width))
    if receipt.get("storno_of_created_local"):
        lines.append(_lr("Datum původního:", fmt_dt_local(receipt["storno_of_created_local"]), width))
    if receipt.get("storno_reason"):
        lines.append(f"Důvod: {receipt['storno_reason'][:width - 7]}")
    lines.append(sep)

    has_voucher_item = False
    for it in receipt.get("items", []):
        is_voucher_it = int(it.get("category_id") or 0) == VOUCHER_CATEGORY_ID
        if is_voucher_it:
            has_voucher_item = True
        label = (it.get("custom_name") or "").strip() or it["category_name"]
        vat_tag = "(mimo DPH)" if is_voucher_it else f"({it['vat_rate']}%)"
        name = f"{label} {vat_tag}"
        total_str = fmt_kc_whole(it["total_halere"])
        if width < 38 and len(name) + 1 + len(total_str) > width:
            lines.extend(_wrap_text(name, width))
            lines.append(_lr("", total_str, width))
        else:
            lines.append(_lr(name, total_str, width))
        if abs(int(it["quantity"])) != 1 or int(it["discount_halere"]) != 0:
            detail = f"  {it['quantity']} x {fmt_kc_whole(it['unit_price_halere'])}"
            if int(it["discount_halere"]) != 0:
                if it["discount_type"] == "percent":
                    detail += f" (sleva {it['discount_value']}%)"
                else:
                    detail += f" (sleva {fmt_kc_whole(abs(it['discount_halere']))})"
            lines.append(detail[:width])

    if int(receipt.get("cart_discount_halere", 0)) != 0:
        lines.append(sep)
        cd_label = "Sleva na nákup"
        if receipt.get("cart_discount_type") == "percent":
            cd_label += f" ({receipt['cart_discount_value']}%)"
        lines.append(_lr(cd_label, fmt_kc_whole(-receipt["cart_discount_halere"]), width))

    lines.append(dsep)
    lines.append(_lr("CELKEM K ÚHRADĚ:", fmt_kc_whole(receipt["total_halere"]), width))
    lines.append(dsep)

    if v_red != 0:
        if receipt.get("doc_type") == "STORNO":
            lines.append(_lr("Z toho poukaz:", fmt_kc_whole(v_red), width))
            if c_paid != 0:
                lines.append(_lr("Z toho hotově:", fmt_kc_whole(c_paid), width))
            elif k_paid != 0:
                lines.append(_lr("Z toho kartou:", fmt_kc_whole(k_paid), width))
        else:
            lines.append(_lr("Uplatněn poukaz:", fmt_kc_whole(-v_red), width))
            if c_paid > 0:
                lines.append(_lr("Doplatek hotově:", fmt_kc_whole(c_paid), width))
                if receipt.get("cash_tendered_halere") is not None:
                    lines.append(_lr("Přijato hotově:", fmt_kc_whole(receipt["cash_tendered_halere"]), width))
                    lines.append(_lr("Vráceno:", fmt_kc_whole(receipt.get("cash_change_halere") or 0), width))
            elif k_paid > 0:
                lines.append(_lr("Doplatek kartou:", fmt_kc_whole(k_paid), width))
            else:
                lines.append(_lr("Doplatek:", fmt_kc_whole(0), width))
        lines.append(sep)
    elif receipt.get("payment_method") == "cash" and receipt.get("cash_tendered_halere") is not None:
        lines.append(_lr("Přijato hotově:", fmt_kc_whole(receipt["cash_tendered_halere"]), width))
        lines.append(_lr("Vráceno:", fmt_kc_whole(receipt.get("cash_change_halere") or 0), width))
        lines.append(sep)

    vat_rows = receipt.get("vat_summary", [])
    lines.extend(_format_vat_lines(vat_rows, width))
    if has_voucher_item:
        lines.append("* Dárkový poukaz nepodléhá DPH")

    lines.append(sep)
    footer = shop.get("receipt_footer") or ""
    if footer:
        lines.append(_center(footer, width))
    lines.append("")
    return "\n".join(lines)


def format_order_ticket_text(order: dict[str, Any], shop: dict[str, Any] | None = None, width: int = 42) -> str:
    """Formátuje pracovní lístek do dílny pro online objednávku (bez otevření šuplíku)."""
    sep = "-" * width
    dsep = "=" * width
    lines: list[str] = []
    lines.append(dsep)
    ticket_title = "*** LÍSTEK DO DÍLNY (OBJEDNÁVKA) ***" if width >= 36 else "*** LÍSTEK DO DÍLNY ***"
    lines.append(_center(ticket_title, width))
    lines.append(_center(str(order.get("order_code") or f"#{order.get('id', '')}"), width))
    lines.append(dsep)

    pickup_dt = f"{order.get('pickup_date', '')} {order.get('pickup_time', '')}".strip()
    lines.append(_lr("TERMÍN:", pickup_dt, width))
    if order.get("delivery_type") == "delivery":
        lines.append(_lr("PŘEDÁNÍ:", "ROZVOZ", width))
        if order.get("delivery_zone_label"):
            lines.append(f"Pásmo: {str(order['delivery_zone_label'])[:width - 7]}")
        if order.get("delivery_address"):
            addr = str(order["delivery_address"]).strip()
            lines.append("Adresa:")
            for i in range(0, len(addr), width):
                lines.append(addr[i : i + width])
    else:
        pickup_label = "Vyzvednutí na prodejně" if width >= 32 else "Vyzvednutí prodejna"
        lines.append(_lr("PŘEDÁNÍ:", pickup_label, width))

    lines.append(sep)
    lines.append(f"Vazba:   {str(order.get('bouquet_label', ''))[:width - 9]}")
    size_str = f"{order.get('size_label', '')} ({order.get('size_dims', '')})".strip()
    lines.append(f"Velikost:{(' ' + size_str)[:width - 9]}")
    lines.append(f"Barva:   {str(order.get('color_label', ''))[:width - 9]}")
    lines.append(sep)

    note = str(order.get("note") or "").strip()
    if note:
        lines.append("POZNÁMKA ZÁKAZNÍKA:")
        for para in note.splitlines():
            p = para.strip()
            if not p:
                continue
            for i in range(0, len(p), width):
                lines.append(p[i : i + width])
        lines.append(sep)

    lines.append(f"Zákazník: {str(order.get('customer_name', ''))[:width - 10]}")
    lines.append(f"Telefon:  {str(order.get('customer_phone', ''))[:width - 10]}")
    if order.get("customer_email"):
        lines.append(f"E-mail:   {str(order.get('customer_email', ''))[:width - 10]}")
    lines.append(sep)

    bq_price = int(order.get("bouquet_price_kc") or 0) * 100
    del_price = int(order.get("delivery_price_kc") or 0) * 100
    tot_price = int(order.get("total_price_kc") or 0) * 100
    lines.append(_lr("Vazba:", fmt_kc_whole(bq_price), width))
    if del_price > 0:
        lines.append(_lr("Rozvoz:", fmt_kc_whole(del_price), width))
    lines.append(_lr("CELKEM ORIENTAČNĚ:", fmt_kc_whole(tot_price), width))
    lines.append(dsep)
    lines.append(_center("NEJEDNÁ SE O DAŇOVÝ DOKLAD", width))
    lines.append("")
    return normalize_printer_text("\n".join(lines))


def format_report_text(
    title: str,
    summary: dict[str, Any],
    shop: dict[str, Any],
    report_no: str | None = None,
    period_label: str = "",
    width: int = 42,
    is_copy: bool = False,
) -> str:
    sep = "-" * width
    dsep = "=" * width
    lines: list[str] = []

    if is_copy:
        lines.append(_center("*** KOPIE UZÁVĚRKY ***", width))
    lines.append(_center(title.upper(), width))
    if report_no:
        lines.append(_center(report_no, width))
    if shop.get("shop_name"):
        lines.append(_center(shop["shop_name"], width))
    if shop.get("shop_owner"):
        lines.append(_center(shop["shop_owner"], width))
    if shop.get("shop_premise"):
        lines.append(_center(shop["shop_premise"], width))
    if shop.get("shop_address"):
        lines.append(_center(shop["shop_address"], width))
    if shop.get("shop_phone"):
        phone_val = str(shop["shop_phone"]).strip()
        if phone_val:
            phone_line = phone_val if phone_val.lower().startswith("telefon") else f"telefon: {phone_val}"
            lines.append(_center(phone_line, width))
    id_parts = []
    if shop.get("shop_ico"):
        id_parts.append(f"IČO: {shop['shop_ico']}")
    if shop.get("shop_dic"):
        id_parts.append(f"DIČ: {shop['shop_dic']}")
    if id_parts:
        lines.append(_center("  ".join(id_parts), width))
    lines.append(sep)
    issued_at = summary.get("created_at_local")
    issued_str = fmt_dt_local(issued_at) if issued_at else datetime.now(LOCAL_TZ).strftime("%d.%m.%Y %H:%M:%S")
    lines.append(_lr("Vystaveno:", issued_str, width))
    if period_label:
        lines.append(_lr("Období:", period_label, width))
    lines.append(sep)
    lines.append(_lr("Počet prodejů:", str(summary.get("sale_count", 0)), width))
    lines.append(_lr("Počet storen:", str(summary.get("storno_count", 0)), width))
    cash_h = int(summary.get("cash_halere", 0) or 0)
    card_h = int(summary.get("card_halere", 0) or 0)
    received_h = int(summary.get("received_total_halere", cash_h + card_h))
    voucher_red = int(summary.get("voucher_redeemed_halere", 0) or 0)
    voucher_sold = int(summary.get("voucher_sold_halere", 0) or 0)
    goods_tot = int(summary.get("goods_total_halere", summary.get("total_halere", 0)) or 0)

    lines.append(dsep)
    lines.append(_lr("CELKEM ZBOŽÍ (DPH):", fmt_kc_whole(goods_tot), width))
    lines.append(dsep)
    if voucher_sold != 0 or voucher_red != 0:
        v_sold_lbl = "Prodej poukazů (mimo DPH):" if width >= 38 else "Prodej poukazů:"
        lines.append(_lr(v_sold_lbl, fmt_kc_whole(voucher_sold), width))
        lines.append(_lr("Uplatněné poukazy:", fmt_kc_whole(voucher_red), width))
        lines.append(sep)
    lines.append(_lr("Přijato hotovost:", fmt_kc_whole(cash_h), width))
    lines.append(_lr("Přijato karta:", fmt_kc_whole(card_h), width))
    if voucher_sold != 0 or voucher_red != 0:
        rec_lbl = "Celkem přijato (kasa+karta):" if width >= 38 else "Celkem přijato:"
        lines.append(_lr(rec_lbl, fmt_kc_whole(received_h), width))
    lines.append(sep)
    vat_rows = summary.get("vat_summary", [])
    lines.extend(_format_vat_lines(vat_rows, width))

    if summary.get("category_summary"):
        lines.append(sep)
        lines.append("Podle druhů zboží:")
        for c in summary["category_summary"]:
            tag = " [mimo DPH]" if int(c.get("category_id") or 0) == VOUCHER_CATEGORY_ID else ""
            cat_left = f"{c['category_name']}{tag} ({c['quantity']} ks)"
            cat_right = fmt_kc_whole(c["total_halere"])
            if width < 38 and len(cat_left) + 1 + len(cat_right) > width:
                lines.extend(_wrap_text(cat_left, width))
                lines.append(_lr("", cat_right, width))
            else:
                lines.append(_lr(cat_left, cat_right, width))

    lines.append(sep)
    lines.append("")
    return "\n".join(lines)


def format_test_receipt(shop: dict[str, Any], width: int = 42) -> str:
    sep = "-" * width
    ruler = ("1234567890" * ((width // 10) + 1))[:width]
    lines = [
        _center("*** TESTOVACÍ TISK ***", width),
        _center(shop.get("shop_name", "Květinářství"), width),
        sep,
        _lr("Čas:", datetime.now(LOCAL_TZ).strftime("%d.%m.%Y %H:%M:%S"), width),
        _lr("Šířka řádku:", f"{width} znaků", width),
        ruler,
        sep,
        "Test české diakritiky (CP852):",
    ]
    lines.extend(_wrap_text("Příliš žluťoučký kůň úpěl ďábelské ódy.", width))
    lines.extend(_wrap_text("PŘÍLIŠ ŽLUŤOUČKÝ KŮŇ ÚPĚL ĎÁBELSKÉ ÓDY.", width))
    lines.extend(
        [
            "ěščřžýáíéúůďťň ĚŠČŘŽÝÁÍÉÚŮĎŤŇ",
            sep,
            _center("Epson TM-T88V + Virtuos C410", width),
            "",
        ]
    )
    return "\n".join(lines)


@dataclass
class PrintResult:
    driver: str
    status: str  # "ok" | "mock" | "error"
    preview_text: str
    drawer_opened: bool = False
    error_message: str | None = None


class PrinterService:
    """Sjednocený přístup k tiskárně a pokladní zásuvce (se zámkem a timeoutem proti zaseknutí USB)."""

    def __init__(self, io_timeout_sec: float = 5.0) -> None:
        self._io_lock = threading.Lock()
        self.io_timeout_sec = io_timeout_sec

    @staticmethod
    def _write_device_bytes(device: str, payload: bytes, timeout_sec: float) -> None:
        if os.name == "posix" and hasattr(os, "O_NONBLOCK"):
            fd = os.open(device, os.O_WRONLY | os.O_NONBLOCK)
            try:
                view = memoryview(payload)
                written = 0
                deadline = time.monotonic() + timeout_sec
                while written < len(payload):
                    remaining = deadline - time.monotonic()
                    if remaining <= 0:
                        raise TimeoutError("Tiskárna neodpovídá (zkontrolujte papír nebo zapnutí).")
                    _, writable, _ = select.select([], [fd], [], min(remaining, 0.5))
                    if not writable:
                        continue
                    try:
                        n = os.write(fd, view[written:])
                        if n <= 0:
                            raise OSError("Zápis do tiskárny vrátil 0 bajtů.")
                        written += n
                    except BlockingIOError:
                        continue
                # Počkat na dokončení posledního USB URB (usblp_poll vrací writable až při wcomplete=1),
                # jinak usblp_release() při os.close(fd) zabije probíhající přenos a vytiskne se jen začátek.
                while True:
                    remaining = deadline - time.monotonic()
                    if remaining <= 0:
                        raise TimeoutError("Tiskárna nedokončila příjem dat (zkontrolujte papír nebo zapnutí).")
                    _, writable, _ = select.select([], [fd], [], min(remaining, 0.5))
                    if writable:
                        break
            finally:
                os.close(fd)
        else:
            with Path(device).open("wb") as fh:
                fh.write(payload)
                fh.flush()

    @staticmethod
    def _build_escpos_bytes(text: str, codepage: str = "cp852", open_drawer: bool = False, drawer_pin: int = 0) -> bytes:
        chunks = [CMD_INIT, CMD_CODEPAGE_PC852, CMD_ALIGN_LEFT]
        safe_text = normalize_printer_text(text)
        for line in safe_text.splitlines():
            encoded = (line + "\n").encode(codepage, errors="replace")
            if line.startswith("CELKEM "):
                chunks.extend([CMD_BOLD_ON, CMD_DOUBLE_H_ON, encoded, CMD_NORMAL_SIZE, CMD_BOLD_OFF])
            else:
                chunks.append(encoded)
        chunks.append(b"\n\n")
        chunks.append(CMD_CUT_PARTIAL)
        if open_drawer:
            pin_byte = b"\x00" if drawer_pin == 0 else b"\x01"
            chunks.append(ESC + b"p" + pin_byte + b"\x19\xfa")
        return b"".join(chunks)

    @staticmethod
    def _build_drawer_pulse(drawer_pin: int = 0) -> bytes:
        pin_byte = b"\x00" if drawer_pin == 0 else b"\x01"
        return CMD_INIT + ESC + b"p" + pin_byte + b"\x19\xfa"

    def print_text(self, text: str, settings: dict[str, Any], open_drawer: bool = False) -> PrintResult:
        mode = settings.get("printer_mode", "mock")
        if mode == "mock":
            return PrintResult(
                driver="mock",
                status="mock",
                preview_text=text,
                drawer_opened=open_drawer,
                error_message=None,
            )

        device = settings.get("printer_device", "/dev/epson-tm-t88v")
        codepage = settings.get("printer_codepage", "cp852")
        drawer_pin = int(settings.get("drawer_pin", 0))
        payload = self._build_escpos_bytes(text, codepage=codepage, open_drawer=open_drawer, drawer_pin=drawer_pin)
        try:
            with self._io_lock:
                self._write_device_bytes(device, payload, self.io_timeout_sec)
            return PrintResult(
                driver="epson_usb",
                status="ok",
                preview_text=text,
                drawer_opened=open_drawer,
                error_message=None,
            )
        except Exception as exc:
            logger.error("Chyba tisku (%s): %s", device, exc)
            return PrintResult(
                driver="epson_usb",
                status="error",
                preview_text=text,
                drawer_opened=False,
                error_message=str(exc),
            )

    def open_drawer(self, settings: dict[str, Any]) -> PrintResult:
        mode = settings.get("printer_mode", "mock")
        if mode == "mock":
            return PrintResult(
                driver="mock",
                status="mock",
                preview_text="[MOCK] Impulz pro otevření pokladní zásuvky (Virtuos C410)",
                drawer_opened=True,
                error_message=None,
            )

        device = settings.get("printer_device", "/dev/epson-tm-t88v")
        drawer_pin = int(settings.get("drawer_pin", 0))
        payload = self._build_drawer_pulse(drawer_pin=drawer_pin)
        try:
            with self._io_lock:
                self._write_device_bytes(device, payload, self.io_timeout_sec)
            return PrintResult(
                driver="epson_usb",
                status="ok",
                preview_text="Pokladní zásuvka otevřena.",
                drawer_opened=True,
                error_message=None,
            )
        except Exception as exc:
            logger.error("Chyba otevření pokladní zásuvky (%s): %s", device, exc)
            return PrintResult(
                driver="epson_usb",
                status="error",
                preview_text="",
                drawer_opened=False,
                error_message=str(exc),
            )

    def get_drawer_status(self, settings: dict[str, Any]) -> dict[str, Any]:
        """Neinvazivně a neblokujícím způsobem přečte stav mikrospínače pokladní zásuvky (DLE EOT 1)."""
        mode = settings.get("printer_mode", "mock")
        if mode != "epson_usb" or os.name != "posix" or not hasattr(os, "O_NONBLOCK"):
            return {"supported": False, "open": None, "busy": False}

        if not self._io_lock.acquire(blocking=False):
            return {"supported": True, "open": None, "busy": True}

        device = settings.get("printer_device", "/dev/epson-tm-t88v")
        try:
            fd = os.open(device, os.O_RDWR | os.O_NONBLOCK)
            try:
                # Vyprázdnit případné staré bajty; na usblp může select hlásit readable i při prázdném readu (b"").
                for _ in range(5):
                    if not select.select([fd], [], [], 0.03)[0]:
                        break
                    try:
                        stale = os.read(fd, 64)
                    except BlockingIOError:
                        break
                    if not stale:
                        break

                os.write(fd, CMD_STATUS_REALTIME_PRINTER)
                select.select([], [fd], [], 0.5)

                deadline = time.monotonic() + 0.8
                buf = b""
                while time.monotonic() < deadline and not buf:
                    try:
                        chunk = os.read(fd, 64)
                        if chunk:
                            buf += chunk
                            break
                    except BlockingIOError:
                        pass
                    time.sleep(0.04)

                if not buf:
                    return {"supported": True, "open": None, "busy": False}

                status_byte = buf[-1]
                # Ověřeno na Epson TM-T88V + Virtuos C410: 0x16 (bit2=1) otevřeno, 0x12 (bit2=0) zavřeno.
                return {"supported": True, "open": bool((status_byte >> 2) & 1), "busy": False}
            finally:
                os.close(fd)
        except Exception as exc:
            logger.debug("Nepodařilo se přečíst stav zásuvky (%s): %s", device, exc)
            return {"supported": True, "open": None, "busy": False}
        finally:
            self._io_lock.release()
