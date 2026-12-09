"""Měsíční a roční manažerské statistiky e-mailem (HTML/CSS grafy + textový fallback) pro majitelku (E-mail 1)."""

from __future__ import annotations

import calendar
from datetime import date, datetime
from html import escape
from typing import Any, Literal

from .config import LOCAL_TZ
from .db import Database
from .mailer import send_email_smtp
from .printer import fmt_kc, fmt_kc_whole

CZ_MONTHS_NOM = [
    "",
    "Leden",
    "Únor",
    "Březen",
    "Duben",
    "Květen",
    "Červen",
    "Červenec",
    "Srpen",
    "Září",
    "Říjen",
    "Listopad",
    "Prosinec",
]

CZ_MONTHS_SHORT = ["", "Led", "Úno", "Bře", "Dub", "Kvě", "Čvn", "Čvc", "Srp", "Zář", "Říj", "Lis", "Pro"]


def _month_range(year: int, month: int) -> tuple[str, str, str]:
    last_day = calendar.monthrange(year, month)[1]
    return f"{year:04d}-{month:02d}", f"{year:04d}-{month:02d}-01", f"{year:04d}-{month:02d}-{last_day:02d}"


def _shift_month(year: int, month: int, delta: int) -> tuple[int, int]:
    total = year * 12 + (month - 1) + delta
    return total // 12, (total % 12) + 1


def _fmt_cz_date(iso_date: str) -> str:
    try:
        d = date.fromisoformat(iso_date)
        return f"{d.day}.{d.month}.{d.year}"
    except Exception:
        return iso_date


def _fmt_delta_html(cur_h: int, prev_h: int | None, label: str) -> str:
    if prev_h is None or prev_h <= 0:
        return ""
    diff = cur_h - prev_h
    pct = (diff / prev_h) * 100.0
    sign = "+" if diff >= 0 else ""
    color = "#047857" if diff >= 0 else "#be123c"
    bg = "#ecfdf5" if diff >= 0 else "#fff1f2"
    return (
        f'<span style="display:inline-block;margin-top:4px;padding:2px 7px;border-radius:999px;'
        f'font-size:11px;font-weight:700;color:{color};background:{bg};">'
        f"{sign}{pct:.1f} % ({sign}{fmt_kc_whole(diff)}) {escape(label)}</span>"
    )


def _fmt_delta_text(cur_h: int, prev_h: int | None, label: str) -> str:
    if prev_h is None or prev_h <= 0:
        return ""
    diff = cur_h - prev_h
    pct = (diff / prev_h) * 100.0
    sign = "+" if diff >= 0 else ""
    return f" ({sign}{pct:.1f} %, {sign}{fmt_kc_whole(diff)} {label})"


def _bar_row_html(
    label: str,
    value_text: str,
    sub_text: str,
    pct: float,
    color: str = "#059669",
    highlight: bool = False,
) -> str:
    bar_w = max(min(pct, 100.0), 0.0)
    bar_px_min = "min-width:3px;" if bar_w > 0 else ""
    row_bg = "background:#f0fdf4;" if highlight else ""
    return f"""
    <tr style="{row_bg}">
      <td style="padding:5px 8px 5px 4px;font-size:13px;font-weight:700;color:#1e293b;white-space:nowrap;width:1%;">{escape(label)}</td>
      <td style="padding:5px 8px;width:55%;">
        <div style="background:#e2e8f0;border-radius:5px;height:12px;overflow:hidden;width:100%;">
          <div style="background:{escape(color)};height:12px;border-radius:5px;width:{bar_w:.1f}%;{bar_px_min}"></div>
        </div>
      </td>
      <td style="padding:5px 4px 5px 8px;font-size:13px;font-weight:800;color:#0f172a;text-align:right;white-space:nowrap;">
        {escape(value_text)}
        {f'<span style="display:block;font-size:11px;font-weight:600;color:#64748b;">{escape(sub_text)}</span>' if sub_text else ''}
      </td>
    </tr>
    """


def render_stats_email(
    kind: Literal["monthly", "yearly"],
    period_key: str,
    stats: dict[str, Any],
    shop: dict[str, Any],
    prev_stats: dict[str, Any] | None = None,
    yoy_stats: dict[str, Any] | None = None,
    is_preview: bool = False,
) -> tuple[str, str, str]:
    """Vygeneruje (subject, body_text, body_html) pro měsíční nebo roční statistiku."""
    shop_name = shop.get("shop_name") or "Pokladna"
    shop_owner = (shop.get("shop_owner") or "").strip()

    if kind == "monthly":
        y_str, m_str = period_key.split("-")
        year, month = int(y_str), int(m_str)
        period_title = f"{CZ_MONTHS_NOM[month]} {year}"
        heading = f"Měsíční statistika – {period_title}"
        prev_label = "oproti min. měsíci"
    else:
        year = int(period_key)
        period_title = f"Rok {year}"
        heading = f"Roční statistika – {year}"
        prev_label = "oproti min. roku"

    preview_tag = " (náhled)" if is_preview else ""
    subject = f"{shop_name} – {heading}{preview_tag}"

    total_h = int(stats.get("goods_total_halere", stats["total_halere"]))
    cash_h = int(stats["cash_halere"])
    card_h = int(stats["card_halere"])
    received_h = int(stats.get("received_total_halere", cash_h + card_h))
    v_sold_h = int(stats.get("voucher_sold_halere", 0) or 0)
    v_red_h = int(stats.get("voucher_redeemed_halere", 0) or 0)
    cash_pct = round((cash_h / received_h) * 100.0, 1) if received_h > 0 else 0.0
    card_pct = round((card_h / received_h) * 100.0, 1) if received_h > 0 else 0.0
    prev_total = int(prev_stats.get("goods_total_halere", prev_stats["total_halere"])) if (prev_stats and prev_stats.get("doc_count", 0) > 0) else None
    yoy_total = int(yoy_stats.get("goods_total_halere", yoy_stats["total_halere"])) if (yoy_stats and yoy_stats.get("doc_count", 0) > 0) else None

    # ---- TEXTOVÁ VERZE (fallback) ----
    txt: list[str] = [
        f"{shop_name}" + (f" – {shop_owner}" if shop_owner else ""),
        f"{heading}{preview_tag}",
        f"Období: {_fmt_cz_date(stats['date_from'])} – {_fmt_cz_date(stats['date_to'])}",
        "=" * 48,
        f"Tržba za zboží (DPH): {fmt_kc_whole(total_h)}{_fmt_delta_text(total_h, prev_total, prev_label)}",
    ]
    if v_sold_h != 0 or v_red_h != 0:
        txt.append(f"Poukazy (mimo DPH):  prodáno {fmt_kc_whole(v_sold_h)} / uplatněno {fmt_kc_whole(v_red_h)}")
    if kind == "monthly" and yoy_total:
        txt.append(f"Meziroční srovnání:  {_fmt_delta_text(total_h, yoy_total, 'oproti loni').strip()}")
    txt.extend(
        [
            f"Počet prodejů:       {stats['sale_count']} (storna: {stats['storno_count']} / {fmt_kc_whole(stats['storno_total_halere'])})",
            f"Průměrný nákup:      {fmt_kc_whole(stats['avg_basket_halere'])} (nejvyšší: {fmt_kc_whole(stats['max_sale_halere'])})",
            f"Hotově:              {fmt_kc_whole(cash_h)} ({cash_pct:.1f} %, {stats['cash_count']}×)",
            f"Kartou:              {fmt_kc_whole(card_h)} ({card_pct:.1f} %, {stats['card_count']}×)",
            f"Prodejních dnů:      {stats['active_days']} (průměr {fmt_kc_whole(stats['avg_daily_halere'])} / den)",
            "",
            "4 DRUHY ZBOŽÍ:",
        ]
    )
    for c in stats["categories"]:
        txt.append(
            f"  - {c['name']}: {fmt_kc_whole(c['total_halere'])} ({c['share_pct']:.1f} %, {c['quantity']} ks)"
        )
    if stats.get("best_day"):
        bd = stats["best_day"]
        txt.append("")
        txt.append(
            f"Nejsilnější den: {_fmt_cz_date(bd['date'])} ({bd['weekday_label']}) – "
            f"{fmt_kc_whole(bd['total_halere'])} ({bd['sale_count']} prodejů)"
        )
    if stats.get("worst_day") and stats["active_days"] > 1:
        wd = stats["worst_day"]
        txt.append(
            f"Nejslabší den:   {_fmt_cz_date(wd['date'])} ({wd['weekday_label']}) – "
            f"{fmt_kc_whole(wd['total_halere'])} ({wd['sale_count']} prodejů)"
        )
    txt.extend(["", "ROZPIS DPH:"])
    for v in stats.get("vat_summary", []):
        txt.append(
            f"  {v['vat_rate']:>2} %: základ {fmt_kc(v['net_halere'])} Kč, "
            f"DPH {fmt_kc(v['vat_halere'])} Kč, celkem {fmt_kc(v['gross_halere'])} Kč"
        )
    body_text = "\n".join(txt)

    # ---- HTML VERZE S CSS GRAFY ----
    delta_badges = _fmt_delta_html(total_h, prev_total, prev_label)
    if kind == "monthly" and yoy_total:
        delta_badges += " " + _fmt_delta_html(total_h, yoy_total, "oproti loni")

    # 1) Kategorie
    max_cat = max((int(c["total_halere"]) for c in stats["categories"]), default=0) or 1
    cat_rows_html = "".join(
        _bar_row_html(
            label=c["name"],
            value_text=fmt_kc_whole(c["total_halere"]),
            sub_text=f"{c['share_pct']:.1f} % · {c['quantity']} ks"
            + (f" · Ø {fmt_kc_whole(c['avg_unit_halere'])}/ks" if c["quantity"] > 0 else ""),
            pct=(int(c["total_halere"]) / max_cat) * 100.0,
            color=c["color"] or "#059669",
        )
        for c in stats["categories"]
    )

    # 2) Hlavní časový graf: u měsíce po dnech, u roku po měsících
    if kind == "monthly":
        by_day_map = {d["day_num"]: d for d in stats["by_day"]}
        days_in_month = calendar.monthrange(year, month)[1]
        max_day = max((int(d["total_halere"]) for d in stats["by_day"]), default=0) or 1
        best_date = stats["best_day"]["date"] if stats.get("best_day") else None

        day_bars = []
        for day_num in range(1, days_in_month + 1):
            rec = by_day_map.get(day_num)
            val = int(rec["total_halere"]) if rec else 0
            bar_h = max(round((val / max_day) * 96), 3) if val > 0 else 0
            is_best = bool(rec and rec["date"] == best_date)
            bar_color = "#e11d48" if is_best else "#059669"
            title_attr = f"{day_num}.{month}. – {fmt_kc_whole(val)}"
            day_bars.append(
                f'<td valign="bottom" align="center" title="{escape(title_attr)}" style="padding:0 1px;vertical-align:bottom;">'
                f'<div style="background:{bar_color};height:{bar_h}px;width:100%;min-width:6px;border-radius:3px 3px 0 0;"></div>'
                f'<div style="font-size:9px;color:#64748b;margin-top:3px;font-weight:{700 if is_best else 400};">{day_num}</div>'
                f"</td>"
            )
        highlights_html = ""
        if stats.get("best_day"):
            bd = stats["best_day"]
            highlights_html += (
                f'<div style="font-size:12px;color:#0f172a;margin-top:10px;">'
                f'<span style="color:#e11d48;font-weight:800;">★ Nejsilnější den:</span> '
                f'{_fmt_cz_date(bd["date"])} ({bd["weekday_label"]}) – <strong>{fmt_kc_whole(bd["total_halere"])}</strong> '
                f'({bd["sale_count"]} prodejů)</div>'
            )
        if stats.get("worst_day") and stats["active_days"] > 1:
            wd = stats["worst_day"]
            highlights_html += (
                f'<div style="font-size:12px;color:#475569;margin-top:3px;">'
                f'Nejslabší prodejní den: {_fmt_cz_date(wd["date"])} ({wd["weekday_label"]}) – '
                f'<strong>{fmt_kc_whole(wd["total_halere"])}</strong> ({wd["sale_count"]} prodejů)</div>'
            )

        timeline_section = f"""
        <div style="background:#ffffff;border:1px solid #e2e8f0;border-radius:12px;padding:16px;margin-bottom:14px;">
          <h3 style="margin:0 0 12px 0;font-size:15px;color:#0f172a;">Vývoj tržeb po dnech v měsíci</h3>
          <table width="100%" cellpadding="0" cellspacing="0" border="0" style="height:115px;table-layout:fixed;">
            <tr>{"".join(day_bars)}</tr>
          </table>
          {highlights_html}
        </div>
        """
    else:
        by_m_map = {m["month_num"]: m for m in stats["by_month"]}
        max_m = max((int(m["total_halere"]) for m in stats["by_month"]), default=0) or 1
        best_m_num = max(stats["by_month"], key=lambda x: x["total_halere"])["month_num"] if stats["by_month"] else None
        month_rows = []
        for m_num in range(1, 13):
            rec = by_m_map.get(m_num)
            val = int(rec["total_halere"]) if rec else 0
            cnt = int(rec["sale_count"]) if rec else 0
            month_rows.append(
                _bar_row_html(
                    label=CZ_MONTHS_NOM[m_num],
                    value_text=fmt_kc_whole(val),
                    sub_text=f"{cnt} prodejů" if cnt else "",
                    pct=(val / max_m) * 100.0,
                    color="#e11d48" if m_num == best_m_num and val > 0 else "#059669",
                    highlight=(m_num == best_m_num and val > 0),
                )
            )
        top_days_rows = "".join(
            f'<tr>'
            f'<td style="padding:5px 6px;font-size:13px;font-weight:700;color:#0f172a;">{idx}. {_fmt_cz_date(d["date"])} ({d["weekday_label"]})</td>'
            f'<td style="padding:5px 6px;font-size:12px;color:#64748b;text-align:right;">{d["sale_count"]} prodejů</td>'
            f'<td style="padding:5px 6px;font-size:13px;font-weight:800;color:#0f172a;text-align:right;">{fmt_kc_whole(d["total_halere"])}</td>'
            f"</tr>"
            for idx, d in enumerate(stats.get("top_days", []), start=1)
        )
        timeline_section = f"""
        <div style="background:#ffffff;border:1px solid #e2e8f0;border-radius:12px;padding:16px;margin-bottom:14px;">
          <h3 style="margin:0 0 10px 0;font-size:15px;color:#0f172a;">Tržby po jednotlivých měsících</h3>
          <table width="100%" cellpadding="0" cellspacing="0" border="0">{"".join(month_rows)}</table>
        </div>
        {f'''
        <div style="background:#ffffff;border:1px solid #e2e8f0;border-radius:12px;padding:16px;margin-bottom:14px;">
          <h3 style="margin:0 0 10px 0;font-size:15px;color:#0f172a;">TOP 5 nejsilnějších dnů roku</h3>
          <table width="100%" cellpadding="0" cellspacing="0" border="0">{top_days_rows}</table>
        </div>
        ''' if top_days_rows else ''}
        """

    # 3) Dny v týdnu (Po–Ne)
    max_wd = max((int(w["total_halere"]) for w in stats["by_weekday"]), default=0) or 1
    wd_rows_html = "".join(
        _bar_row_html(
            label=w["label"],
            value_text=fmt_kc_whole(w["total_halere"]),
            sub_text=f"{w['sale_count']}× · Ø {fmt_kc_whole(w['avg_day_halere'])}/den" if w["active_days"] else "bez prodeje",
            pct=(int(w["total_halere"]) / max_wd) * 100.0,
            color="#0284c7",
        )
        for w in stats["by_weekday"]
    )

    # 4) Hodinové špičky
    by_hour = stats.get("by_hour") or []
    if by_hour:
        max_hr = max((int(h["total_halere"]) for h in by_hour), default=0) or 1
        hr_rows_html = "".join(
            _bar_row_html(
                label=f"{h['hour']:02d}:00",
                value_text=fmt_kc_whole(h["total_halere"]),
                sub_text=f"{h['sale_count']} prodejů",
                pct=(int(h["total_halere"]) / max_hr) * 100.0,
                color="#7c3aed",
            )
            for h in by_hour
        )
        hours_section = f"""
        <div style="background:#ffffff;border:1px solid #e2e8f0;border-radius:12px;padding:16px;margin-bottom:14px;">
          <h3 style="margin:0 0 10px 0;font-size:15px;color:#0f172a;">Nákupní špičky podle hodin</h3>
          <table width="100%" cellpadding="0" cellspacing="0" border="0">{hr_rows_html}</table>
        </div>
        """
    else:
        hours_section = ""

    # 5) DPH tabulka
    vat_rows_html = "".join(
        f'<tr>'
        f'<td style="padding:6px 8px;border-bottom:1px solid #f1f5f9;font-weight:700;color:#0f172a;">{v["vat_rate"]} %</td>'
        f'<td style="padding:6px 8px;border-bottom:1px solid #f1f5f9;text-align:right;color:#334155;">{fmt_kc(v["net_halere"])} Kč</td>'
        f'<td style="padding:6px 8px;border-bottom:1px solid #f1f5f9;text-align:right;color:#334155;">{fmt_kc(v["vat_halere"])} Kč</td>'
        f'<td style="padding:6px 8px;border-bottom:1px solid #f1f5f9;text-align:right;font-weight:800;color:#0f172a;">{fmt_kc(v["gross_halere"])} Kč</td>'
        f"</tr>"
        for v in stats.get("vat_summary", [])
    )

    body_html = f"""<!DOCTYPE html>
<html lang="cs">
<head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1"></head>
<body style="margin:0;padding:16px;background:#f1f5f9;font-family:-apple-system,BlinkMacSystemFont,'Segoe UI',Roboto,Arial,sans-serif;color:#0f172a;">
  <div style="max-width:660px;margin:0 auto;">
    <div style="background:#1e293b;color:#ffffff;border-radius:14px;padding:20px 22px;margin-bottom:14px;">
      <div style="font-size:12px;text-transform:uppercase;letter-spacing:0.06em;color:#94a3b8;font-weight:700;">
        {escape(shop_name)}{f" · {escape(shop_owner)}" if shop_owner else ""}
      </div>
      <h1 style="margin:6px 0 4px 0;font-size:22px;line-height:1.25;">{escape(heading)}{escape(preview_tag)}</h1>
      <div style="font-size:13px;color:#cbd5e1;">Období: {_fmt_cz_date(stats['date_from'])} – {_fmt_cz_date(stats['date_to'])}</div>
    </div>

    <!-- KPI karty -->
    <table width="100%" cellpadding="0" cellspacing="0" border="0" style="margin-bottom:14px;">
      <tr>
        <td width="50%" valign="top" style="padding:0 6px 10px 0;">
          <div style="background:#ffffff;border:1px solid #e2e8f0;border-radius:12px;padding:14px;">
            <div style="font-size:11px;font-weight:700;text-transform:uppercase;color:#64748b;">Tržba za zboží s DPH</div>
            <div style="font-size:24px;font-weight:900;color:#047857;margin-top:4px;">{fmt_kc_whole(total_h)}</div>
            <div>{delta_badges}</div>
            {f'<div style="font-size:12px;color:#1e40af;margin-top:5px;">Poukazy (mimo DPH): prodáno <strong>{fmt_kc_whole(v_sold_h)}</strong> · uplatněno <strong>{fmt_kc_whole(v_red_h)}</strong></div>' if (v_sold_h != 0 or v_red_h != 0) else ''}
          </div>
        </td>
        <td width="50%" valign="top" style="padding:0 0 10px 6px;">
          <div style="background:#ffffff;border:1px solid #e2e8f0;border-radius:12px;padding:14px;">
            <div style="font-size:11px;font-weight:700;text-transform:uppercase;color:#64748b;">Nákupy a průměrný košík</div>
            <div style="font-size:24px;font-weight:900;color:#0f172a;margin-top:4px;">{stats['sale_count']} <span style="font-size:13px;font-weight:600;color:#64748b;">prodejů</span></div>
            <div style="font-size:12px;color:#475569;margin-top:4px;">Průměr: <strong>{fmt_kc_whole(stats['avg_basket_halere'])}</strong> · Max: <strong>{fmt_kc_whole(stats['max_sale_halere'])}</strong></div>
          </div>
        </td>
      </tr>
      <tr>
        <td width="50%" valign="top" style="padding:0 6px 0 0;">
          <div style="background:#ffffff;border:1px solid #e2e8f0;border-radius:12px;padding:14px;">
            <div style="font-size:11px;font-weight:700;text-transform:uppercase;color:#64748b;">Přijaté platby (Hotově vs. Kartou)</div>
            <div style="font-size:13px;margin-top:6px;color:#0f172a;">
              Hotově: <strong>{fmt_kc_whole(cash_h)}</strong> <span style="color:#64748b;">({cash_pct:.1f} %, {stats['cash_count']}×)</span>
            </div>
            <div style="font-size:13px;margin-top:3px;color:#0f172a;">
              Kartou: <strong>{fmt_kc_whole(card_h)}</strong> <span style="color:#64748b;">({card_pct:.1f} %, {stats['card_count']}×)</span>
            </div>
            <div style="background:{'#6366f1' if card_h > 0 else '#e2e8f0'};border-radius:5px;height:8px;overflow:hidden;margin-top:8px;">
              <div style="background:#10b981;height:8px;width:{cash_pct:.1f}%;"></div>
            </div>
          </div>
        </td>
        <td width="50%" valign="top" style="padding:0 0 0 6px;">
          <div style="background:#ffffff;border:1px solid #e2e8f0;border-radius:12px;padding:14px;">
            <div style="font-size:11px;font-weight:700;text-transform:uppercase;color:#64748b;">Provoz a storna</div>
            <div style="font-size:13px;margin-top:6px;color:#0f172a;">
              Prodejních dnů: <strong>{stats['active_days']}</strong>
            </div>
            <div style="font-size:13px;margin-top:3px;color:#0f172a;">
              Průměr / den: <strong>{fmt_kc_whole(stats['avg_daily_halere'])}</strong>
            </div>
            <div style="font-size:12px;margin-top:5px;color:{'#be123c' if stats['storno_count'] else '#64748b'};">
              Storna: <strong>{stats['storno_count']}×</strong> ({fmt_kc_whole(stats['storno_total_halere'])})
            </div>
          </div>
        </td>
      </tr>
    </table>

    <!-- 4 druhy zboží -->
    <div style="background:#ffffff;border:1px solid #e2e8f0;border-radius:12px;padding:16px;margin-bottom:14px;">
      <h3 style="margin:0 0 10px 0;font-size:15px;color:#0f172a;">Rozložení podle 4 druhů zboží</h3>
      <table width="100%" cellpadding="0" cellspacing="0" border="0">{cat_rows_html}</table>
    </div>

    {timeline_section}

    <!-- Dny v týdnu -->
    <div style="background:#ffffff;border:1px solid #e2e8f0;border-radius:12px;padding:16px;margin-bottom:14px;">
      <h3 style="margin:0 0 10px 0;font-size:15px;color:#0f172a;">Tržby podle dne v týdnu</h3>
      <table width="100%" cellpadding="0" cellspacing="0" border="0">{wd_rows_html}</table>
    </div>

    {hours_section}

    <!-- Rozpis DPH -->
    <div style="background:#ffffff;border:1px solid #e2e8f0;border-radius:12px;padding:16px;margin-bottom:14px;">
      <h3 style="margin:0 0 10px 0;font-size:15px;color:#0f172a;">Rozpis DPH</h3>
      <table width="100%" cellpadding="0" cellspacing="0" border="0" style="font-size:13px;">
        <thead>
          <tr style="color:#64748b;font-size:11px;text-transform:uppercase;">
            <th align="left" style="padding:6px 8px;border-bottom:2px solid #e2e8f0;">Sazba</th>
            <th align="right" style="padding:6px 8px;border-bottom:2px solid #e2e8f0;">Základ</th>
            <th align="right" style="padding:6px 8px;border-bottom:2px solid #e2e8f0;">DPH</th>
            <th align="right" style="padding:6px 8px;border-bottom:2px solid #e2e8f0;">Celkem</th>
          </tr>
        </thead>
        <tbody>{vat_rows_html or '<tr><td colspan="4" style="padding:8px;color:#64748b;text-align:center;">Bez dat</td></tr>'}</tbody>
      </table>
    </div>

    <div style="text-align:center;font-size:11px;color:#94a3b8;padding:4px 0 8px 0;">
      Automatický přehled z pokladny {escape(shop_name)} · Nastavení lze kdykoli změnit v sekci Nastavení.
    </div>
  </div>
</body>
</html>"""

    return subject, body_text, body_html


def _get_owner_email(raw_settings: dict[str, Any]) -> str:
    val = str(raw_settings.get("report_email_1", "") or "").strip()
    return val if ("@" in val) else ""


def send_scheduled_stats_emails(db: Database, today_str: str | None = None) -> dict[str, Any]:
    """Odešle měsíční (1. den v měsíci) a roční (1. 1.) statistiku na E-mail 1 (majitelka)."""
    today = date.fromisoformat(today_str) if today_str else datetime.now(LOCAL_TZ).date()
    raw_settings = db.get_all_settings()
    pub_settings = db.get_public_settings()

    result: dict[str, Any] = {"monthly_sent": None, "yearly_sent": None, "skipped_reason": None}
    if raw_settings.get("stats_email_enabled", "1") != "1":
        result["skipped_reason"] = "disabled"
        return result

    owner_email = _get_owner_email(raw_settings)
    if not owner_email or not raw_settings.get("smtp_host"):
        result["skipped_reason"] = "missing_email_or_smtp"
        return result

    # 1) Měsíční statistika za předchozí měsíc (1.–5. den v měsíci, ochrana proti duplicitě)
    if today.day <= 5:
        py, pm = _shift_month(today.year, today.month, -1)
        prev_m_key, m_from, m_to = _month_range(py, pm)
        if raw_settings.get("stats_last_monthly_sent", "") != prev_m_key:
            stats = db.compute_period_stats(m_from, m_to)
            if stats["doc_count"] > 0:
                p2y, p2m = _shift_month(py, pm, -1)
                _, p2_from, p2_to = _month_range(p2y, p2m)
                prev_stats = db.compute_period_stats(p2_from, p2_to)
                _, yoy_from, yoy_to = _month_range(py - 1, pm)
                yoy_stats = db.compute_period_stats(yoy_from, yoy_to)

                subject, body_text, body_html = render_stats_email(
                    kind="monthly",
                    period_key=prev_m_key,
                    stats=stats,
                    shop=pub_settings,
                    prev_stats=prev_stats,
                    yoy_stats=yoy_stats,
                )
                try:
                    sent_to = send_email_smtp(
                        raw_settings,
                        subject=subject,
                        body_text=body_text,
                        body_html=body_html,
                        recipients_override=[owner_email],
                    )
                    db.set_setting("stats_last_monthly_sent", prev_m_key)
                    db.log_audit_event(
                        "STATS_MONTHLY_EMAILED",
                        {"period": prev_m_key, "recipients": sent_to},
                    )
                    result["monthly_sent"] = prev_m_key
                except Exception as exc:
                    db.enqueue_email(
                        kind="STATS_MONTHLY",
                        label=f"Měsíční statistika {prev_m_key}",
                        recipients=[owner_email],
                        subject=subject,
                        body_text=body_text,
                        body_html=body_html,
                        dedup_key=f"stats_monthly:{prev_m_key}",
                        initial_error=str(exc),
                        attempt_count=1,
                    )
                    db.set_setting("stats_last_monthly_sent", prev_m_key)
                    db.log_audit_event(
                        "STATS_MONTHLY_EMAIL_QUEUED",
                        {"period": prev_m_key, "error": str(exc)},
                    )
                    result["monthly_queued"] = prev_m_key
            else:
                db.set_setting("stats_last_monthly_sent", prev_m_key)

    # 2) Roční statistika za předchozí rok (1.–7. ledna, ochrana proti duplicitě)
    if today.month == 1 and today.day <= 7:
        prev_year = today.year - 1
        prev_y_key = f"{prev_year:04d}"
        if raw_settings.get("stats_last_yearly_sent", "") != prev_y_key:
            y_from, y_to = f"{prev_year:04d}-01-01", f"{prev_year:04d}-12-31"
            stats = db.compute_period_stats(y_from, y_to)
            if stats["doc_count"] > 0:
                py_from, py_to = f"{prev_year - 1:04d}-01-01", f"{prev_year - 1:04d}-12-31"
                prev_stats = db.compute_period_stats(py_from, py_to)
                subject, body_text, body_html = render_stats_email(
                    kind="yearly",
                    period_key=prev_y_key,
                    stats=stats,
                    shop=pub_settings,
                    prev_stats=prev_stats,
                )
                try:
                    sent_to = send_email_smtp(
                        raw_settings,
                        subject=subject,
                        body_text=body_text,
                        body_html=body_html,
                        recipients_override=[owner_email],
                    )
                    db.set_setting("stats_last_yearly_sent", prev_y_key)
                    db.log_audit_event(
                        "STATS_YEARLY_EMAILED",
                        {"period": prev_y_key, "recipients": sent_to},
                    )
                    result["yearly_sent"] = prev_y_key
                except Exception as exc:
                    db.enqueue_email(
                        kind="STATS_YEARLY",
                        label=f"Roční statistika {prev_y_key}",
                        recipients=[owner_email],
                        subject=subject,
                        body_text=body_text,
                        body_html=body_html,
                        dedup_key=f"stats_yearly:{prev_y_key}",
                        initial_error=str(exc),
                        attempt_count=1,
                    )
                    db.set_setting("stats_last_yearly_sent", prev_y_key)
                    db.log_audit_event(
                        "STATS_YEARLY_EMAIL_QUEUED",
                        {"period": prev_y_key, "error": str(exc)},
                    )
                    result["yearly_queued"] = prev_y_key
            else:
                db.set_setting("stats_last_yearly_sent", prev_y_key)

    return result


def send_preview_stats_email(db: Database, today_str: str | None = None) -> dict[str, Any]:
    """Ruční odeslání náhledu měsíční statistiky na E-mail 1 (majitelka) z Nastavení."""
    today = date.fromisoformat(today_str) if today_str else datetime.now(LOCAL_TZ).date()
    raw_settings = db.get_all_settings()
    pub_settings = db.get_public_settings()

    owner_email = _get_owner_email(raw_settings)
    if not owner_email:
        raise ValueError("Není nastaven E-mail 1 (majitelka).")

    cur_key, cur_from, cur_to = _month_range(today.year, today.month)
    stats = db.compute_period_stats(cur_from, cur_to)
    target_year, target_month, target_key = today.year, today.month, cur_key

    # Pokud aktuální měsíc zatím nemá žádný doklad, zkusíme předchozí měsíc
    if stats["doc_count"] == 0:
        py, pm = _shift_month(today.year, today.month, -1)
        prev_key, p_from, p_to = _month_range(py, pm)
        prev_candidate = db.compute_period_stats(p_from, p_to)
        if prev_candidate["doc_count"] > 0:
            stats = prev_candidate
            target_year, target_month, target_key = py, pm, prev_key

    p2y, p2m = _shift_month(target_year, target_month, -1)
    _, p2_from, p2_to = _month_range(p2y, p2m)
    prev_stats = db.compute_period_stats(p2_from, p2_to)
    _, yoy_from, yoy_to = _month_range(target_year - 1, target_month)
    yoy_stats = db.compute_period_stats(yoy_from, yoy_to)

    subject, body_text, body_html = render_stats_email(
        kind="monthly",
        period_key=target_key,
        stats=stats,
        shop=pub_settings,
        prev_stats=prev_stats,
        yoy_stats=yoy_stats,
        is_preview=True,
    )
    sent_to = send_email_smtp(
        raw_settings,
        subject=subject,
        body_text=body_text,
        body_html=body_html,
        recipients_override=[owner_email],
    )
    db.log_audit_event("STATS_PREVIEW_EMAILED", {"period": target_key, "recipients": sent_to})
    return {"ok": True, "period": target_key, "recipients": sent_to}
