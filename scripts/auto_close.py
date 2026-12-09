#!/usr/bin/env python3
"""Automatická půlnoční denní a měsíční Z-uzávěrka + odeslání měsíční uzávěrky e-mailem."""

from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from pokladna.db import Database
from pokladna.mailer import get_recipients
from pokladna.outbox import send_or_enqueue_email
from pokladna.printer import format_report_text
from pokladna.stats_report import send_scheduled_stats_emails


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
                subject = f"{pub_settings.get('shop_name', 'Pokladna')} – Měsíční uzávěrka {period_lbl}"
                try:
                    res = send_or_enqueue_email(
                        db,
                        kind="Z_REPORT_AUTO",
                        label=f"Měsíční uzávěrka {rep_no}",
                        subject=subject,
                        body_text=text,
                        dedup_key=f"z_auto:{rep_no}",
                    )
                    if res["sent"]:
                        db.log_audit_event("MONTHLY_REPORT_EMAILED", {"report_no": rep_no, "recipients": res["recipients"]}, ref_id=z["id"])
                        print(f"Měsíční uzávěrka {rep_no} odeslána na: {', '.join(res['recipients'])}")
                    else:
                        db.log_audit_event("MONTHLY_REPORT_EMAIL_QUEUED", {"report_no": rep_no, "error": res.get("error")}, ref_id=z["id"])
                        print(f"Měsíční uzávěrka {rep_no} zařazena do fronty (chyba: {res.get('error')})", file=sys.stderr)
                except Exception as exc:
                    db.log_audit_event("MONTHLY_REPORT_EMAIL_ERROR", {"report_no": rep_no, "error": str(exc)}, ref_id=z["id"])
                    print(f"Chyba odeslání {rep_no}: {exc}", file=sys.stderr)

    stats_res = send_scheduled_stats_emails(db)
    if stats_res.get("monthly_sent") or stats_res.get("yearly_sent"):
        print(
            f"Statistiky majitelce odeslány: měsíční={stats_res['monthly_sent']}, roční={stats_res['yearly_sent']}"
        )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
