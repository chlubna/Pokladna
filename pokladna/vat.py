"""Přesný výpočet českého DPH (shora dle § 37 zákona o DPH) a slev.

Všechny finanční hodnoty jsou interně uloženy jako celá čísla v haléřích
(1 Kč = 100 haléřů), aby nedocházelo k chybám zaokrouhlování floatů.
Prodejní ceny a slevy jsou v celých Kč (násobky 100 haléřů), zatímco
rozpad na základ DPH a samotné DPH je počítán přesně na haléře.
"""

from __future__ import annotations

from dataclasses import dataclass
from decimal import Decimal, ROUND_HALF_UP
from typing import Iterable


def round_half_up_int(value: Decimal) -> int:
    return int(value.quantize(Decimal("1"), rounding=ROUND_HALF_UP))


def kc_to_halere(kc: int) -> int:
    return int(kc) * 100


def split_vat_from_gross(gross_halere: int, vat_rate: int) -> tuple[int, int]:
    """Vypočte (net_halere, vat_halere) z částky včetně DPH (v haléřích).

    Podporuje i záporné částky (pro storno doklady) symetricky tak,
    aby storno mělo přesně opačná čísla než původní doklad.
    """
    if gross_halere == 0 or vat_rate == 0:
        return gross_halere, 0

    sign = -1 if gross_halere < 0 else 1
    abs_gross = Decimal(abs(gross_halere))
    rate = Decimal(vat_rate)
    # Přesný matematický výpočet DPH shora: gross - gross / (1 + rate/100)
    # = gross * rate / (100 + rate)
    vat_abs = round_half_up_int((abs_gross * rate) / (Decimal(100) + rate))
    net_abs = int(abs_gross) - vat_abs
    return sign * net_abs, sign * vat_abs


@dataclass
class ComputedItem:
    category_id: int
    category_name: str
    vat_rate: int
    quantity: int
    unit_price_halere: int
    subtotal_halere: int
    discount_type: str  # "none" | "percent" | "amount"
    discount_value: int  # procenta (0-100) nebo celé Kč
    discount_halere: int
    cart_discount_share_halere: int
    total_halere: int
    net_halere: int
    vat_halere: int
    custom_name: str | None = None
    is_outside_vat: bool = False


@dataclass
class VatSummaryLine:
    vat_rate: int
    net_halere: int
    vat_halere: int
    gross_halere: int


@dataclass
class ComputedReceipt:
    items: list[ComputedItem]
    vat_summary: list[VatSummaryLine]
    subtotal_halere: int  # součet položek před jakoukoli slevou
    item_discount_total_halere: int
    cart_discount_type: str
    cart_discount_value: int
    cart_discount_halere: int
    total_discount_halere: int
    total_halere: int
    net_total_halere: int
    vat_total_halere: int
    outside_vat_total_halere: int = 0


def _allocate_whole_kc_discount(weights_kc: list[int], discount_kc: int) -> list[int]:
    """Rozpočítá celkovou slevu v celých Kč proporcionálně na položky (metoda největších zbytků)."""
    total_weight = sum(weights_kc)
    if discount_kc <= 0 or total_weight <= 0:
        return [0] * len(weights_kc)
    discount_kc = min(discount_kc, total_weight)

    exact = [Decimal(discount_kc) * Decimal(w) / Decimal(total_weight) for w in weights_kc]
    floors = [min(weights_kc[i], int(val)) for i, val in enumerate(exact)]
    remainder = discount_kc - sum(floors)

    # Seřadíme podle největšího zlomku, a u shodných podle větší váhy
    indices = sorted(
        range(len(weights_kc)),
        key=lambda i: (exact[i] - Decimal(floors[i]), weights_kc[i]),
        reverse=True,
    )
    for idx in indices:
        if remainder <= 0:
            break
        if floors[idx] < weights_kc[idx]:
            floors[idx] += 1
            remainder -= 1
    return floors


def compute_receipt(
    raw_items: Iterable[dict],
    cart_discount_type: str = "none",
    cart_discount_value: int = 0,
) -> ComputedReceipt:
    """Spočítá položky, slevy a rozpad DPH pro celou účtenku."""
    staged: list[dict] = []
    subtotal_halere = 0
    item_discount_total_halere = 0

    for item in raw_items:
        qty = int(item["quantity"])
        unit_kc = int(item["unit_price_kc"])
        if qty <= 0:
            raise ValueError("Počet kusů musí být kladný.")
        if unit_kc <= 0:
            raise ValueError("Cena položky musí být kladná.")

        line_sub_kc = qty * unit_kc
        d_type = item.get("discount_type") or "none"
        d_val = int(item.get("discount_value") or 0)

        if d_type == "none":
            d_val = 0
            d_kc = 0
        elif d_type == "percent":
            if d_val < 0 or d_val > 100:
                raise ValueError("Procentuální sleva musí být mezi 0 a 100 %.")
            d_kc = round_half_up_int(Decimal(line_sub_kc) * Decimal(d_val) / Decimal(100))
        elif d_type == "amount":
            if d_val < 0:
                raise ValueError("Sleva v Kč nemůže být záporná.")
            d_kc = min(d_val, line_sub_kc)
        else:
            raise ValueError(f"Neznámý typ slevy: {d_type}")

        after_item_kc = line_sub_kc - d_kc
        subtotal_halere += kc_to_halere(line_sub_kc)
        item_discount_total_halere += kc_to_halere(d_kc)

        staged.append(
            {
                "category_id": int(item["category_id"]),
                "category_name": str(item["category_name"]),
                "vat_rate": int(item["vat_rate"]),
                "quantity": qty,
                "unit_price_halere": kc_to_halere(unit_kc),
                "subtotal_halere": kc_to_halere(line_sub_kc),
                "discount_type": d_type,
                "discount_value": d_val,
                "discount_halere": kc_to_halere(d_kc),
                "after_item_kc": after_item_kc,
                "custom_name": (str(item.get("custom_name") or "").strip() or None),
                "is_outside_vat": bool(item.get("is_outside_vat", False)),
            }
        )

    if not staged:
        raise ValueError("Účtenka musí obsahovat alespoň jednu položku.")

    after_items_total_kc = sum(s["after_item_kc"] for s in staged)
    c_type = cart_discount_type or "none"
    c_val = int(cart_discount_value or 0)

    if c_type == "none":
        c_val = 0
        cart_disc_kc = 0
    elif c_type == "percent":
        if c_val < 0 or c_val > 100:
            raise ValueError("Procentuální sleva na nákup musí být mezi 0 a 100 %.")
        cart_disc_kc = round_half_up_int(Decimal(after_items_total_kc) * Decimal(c_val) / Decimal(100))
    elif c_type == "amount":
        if c_val < 0:
            raise ValueError("Sleva na nákup v Kč nemůže být záporná.")
        cart_disc_kc = min(c_val, after_items_total_kc)
    else:
        raise ValueError(f"Neznámý typ slevy na nákup: {c_type}")

    alloc_kc = _allocate_whole_kc_discount([s["after_item_kc"] for s in staged], cart_disc_kc)

    computed_items: list[ComputedItem] = []
    gross_by_rate: dict[int, int] = {}
    outside_vat_total_halere = 0

    for s, share_kc in zip(staged, alloc_kc):
        final_kc = s["after_item_kc"] - share_kc
        total_h = kc_to_halere(final_kc)
        is_outside_vat = bool(s["is_outside_vat"])
        if is_outside_vat:
            net_h, vat_h = 0, 0
            outside_vat_total_halere += total_h
        else:
            net_h, vat_h = split_vat_from_gross(total_h, s["vat_rate"])
            gross_by_rate[s["vat_rate"]] = gross_by_rate.get(s["vat_rate"], 0) + total_h
        computed_items.append(
            ComputedItem(
                category_id=s["category_id"],
                category_name=s["category_name"],
                vat_rate=s["vat_rate"],
                quantity=s["quantity"],
                unit_price_halere=s["unit_price_halere"],
                subtotal_halere=s["subtotal_halere"],
                discount_type=s["discount_type"],
                discount_value=s["discount_value"],
                discount_halere=s["discount_halere"],
                cart_discount_share_halere=kc_to_halere(share_kc),
                total_halere=total_h,
                net_halere=net_h,
                vat_halere=vat_h,
                custom_name=s["custom_name"],
                is_outside_vat=is_outside_vat,
            )
        )

    vat_summary: list[VatSummaryLine] = []
    net_total = 0
    vat_total = 0
    total_halere = outside_vat_total_halere

    for rate in sorted(gross_by_rate.keys(), reverse=True):
        gross_h = gross_by_rate[rate]
        net_h, vat_h = split_vat_from_gross(gross_h, rate)
        vat_summary.append(VatSummaryLine(vat_rate=rate, net_halere=net_h, vat_halere=vat_h, gross_halere=gross_h))
        net_total += net_h
        vat_total += vat_h
        total_halere += gross_h

    cart_discount_halere = kc_to_halere(cart_disc_kc)
    return ComputedReceipt(
        items=computed_items,
        vat_summary=vat_summary,
        subtotal_halere=subtotal_halere,
        item_discount_total_halere=item_discount_total_halere,
        cart_discount_type=c_type,
        cart_discount_value=c_val,
        cart_discount_halere=cart_discount_halere,
        total_discount_halere=item_discount_total_halere + cart_discount_halere,
        total_halere=total_halere,
        net_total_halere=net_total,
        vat_total_halere=vat_total,
        outside_vat_total_halere=outside_vat_total_halere,
    )
