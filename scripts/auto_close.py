#!/usr/bin/env python3
"""Automatická půlnoční denní a měsíční Z-uzávěrka + odeslání měsíční uzávěrky e-mailem."""

from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from pokladna.db import Database
from pokladna.mailer import build_receipts_csv_bytes, get_recipients, send_email_smtp
from pokladna.printer import format_report_text


def main() -> int:
    db = Database()
    result = db.run_scheduled_closures()
    print(f"Automatické uzávěrky dokončeny: denní={result['daily']}, měsíční={result['monthly']}")

    if result["monthly"]:
        raw_settings = db.get_all_settings()
        pub_settings = db.get_public_settings()
        recipients = get_recipients(raw_settings)
        if recipients and raw_settings.get("smtp_host"):
            all_z = db.list_z_reports(limit=50)
            by_no = {z["report_no"]: z for z in all_z}
            for rep_no in result["monthly"]:
                z = by_no.get(rep_no)
                if not z:
                    continue
                period_lbl = z.get("period_key") or rep_no
                text = format_report_text(
                    title="Měsíční Z-uzávěrka",
                    summary=z,
                    shop=pub_settings,
                    report_no=rep_no,
                    period_label=period_lbl,
                    width=pub_settings["printer_width"],
                )
                d_from = z.get("date_from")
                d_to = z.get("date_to")
                attachment = None
                if d_from and d_to:
                    csv_bytes = build_receipts_csv_bytes(db.export_receipts_rows(date_from=d_from, date_to=d_to))
                    attachment = (f"pokladna_trzby_{period_lbl}.csv", csv_bytes, "csv")

                subject = f"{pub_settings.get('shop_name', 'Pokladna')} – Měsíční uzávěrka {period_lbl}"
                try:
                    sent_to = send_email_smtp(raw_settings, subject=subject, body_text=text, attachment=attachment)
                    db.log_audit_event("MONTHLY_REPORT_EMAILED", {"report_no": rep_no, "recipients": sent_to}, ref_id=z["id"])
                    print(f"Měsíční uzávěrka {rep_no} odeslána na: {', '.join(sent_to)}")
                except Exception as exc:
                    db.log_audit_event("MONTHLY_REPORT_EMAIL_ERROR", {"report_no": rep_no, "error": str(exc)}, ref_id=z["id"])
                    print(f"Chyba odeslání {rep_no}: {exc}", file=sys.stderr)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
