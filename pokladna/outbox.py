"""Fronta odchozích e-mailů (SMTP) a automatické opakování off-site záloh (Google Drive / rclone)."""

from __future__ import annotations

import shutil
import subprocess
import threading
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

from .config import EET_DIR
from .db import Database, now_timestamps
from .locks import try_file_lock
from .mailer import get_recipients, send_email_smtp

EMAIL_BACKOFF_SECONDS = (30, 120, 300, 900, 1800)
GDRIVE_RETRY_SECONDS = 1800
OUTBOX_WARN_HOURS = 6.0

RCLONE_REMOTE = "gdrive:Pokladna-Backups"
RCLONE_RETENTION_DAYS = 90


def _parse_utc(iso_str: str | None) -> datetime | None:
    if not iso_str:
        return None
    try:
        dt = datetime.fromisoformat(iso_str)
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        return dt.astimezone(timezone.utc)
    except ValueError:
        return None


def _next_retry_iso(attempt_count: int) -> str:
    idx = min(max(0, attempt_count - 1), len(EMAIL_BACKOFF_SECONDS) - 1)
    delay = EMAIL_BACKOFF_SECONDS[idx]
    return (datetime.now(timezone.utc) + timedelta(seconds=delay)).isoformat(timespec="seconds")


def send_or_enqueue_email(
    db: Database,
    *,
    kind: str,
    label: str,
    subject: str,
    body_text: str,
    body_html: str | None = None,
    recipients_override: list[str] | None = None,
    dedup_key: str | None = None,
    try_now: bool = True,
) -> dict[str, Any]:
    """Zkusí odeslat e-mail ihned; při chybě spojení/SMTP jej bezpečně zařadí do fronty email_outbox."""
    raw_settings = db.get_all_settings()
    recipients = recipients_override if recipients_override is not None else get_recipients(raw_settings)
    if not recipients:
        raise ValueError("Není nastavena žádná cílová e-mailová adresa.")
    if not str(raw_settings.get("smtp_host", "") or "").strip():
        raise ValueError("Není nastaven SMTP server (např. smtp.gmail.com nebo smtp.seznam.cz).")

    if try_now:
        try:
            sent_to = send_email_smtp(
                raw_settings,
                subject=subject,
                body_text=body_text,
                body_html=body_html,
                recipients_override=recipients,
            )
            return {"sent": True, "queued": False, "recipients": sent_to}
        except Exception as exc:
            err_msg = str(exc)
            row = db.enqueue_email(
                kind=kind,
                label=label,
                recipients=recipients,
                subject=subject,
                body_text=body_text,
                body_html=body_html,
                dedup_key=dedup_key,
                initial_error=err_msg,
                next_retry_at_utc=_next_retry_iso(1),
                attempt_count=1,
            )
            return {
                "sent": False,
                "queued": True,
                "outbox_id": row["id"],
                "recipients": recipients,
                "error": err_msg,
            }

    row = db.enqueue_email(
        kind=kind,
        label=label,
        recipients=recipients,
        subject=subject,
        body_text=body_text,
        body_html=body_html,
        dedup_key=dedup_key,
        attempt_count=0,
    )
    return {"sent": False, "queued": True, "outbox_id": row["id"], "recipients": recipients}


def sync_gdrive_backups(db: Database, backups_dir: Path | None = None, eet_dir: Path | None = None) -> dict[str, Any]:
    """Synchronizuje lokální zálohy DB (.db.gz / .db) i EET certifikáty (.p12) na Google Drive (rclone)."""
    with try_file_lock(db.db_path.parent / ".gdrive_sync.lock") as got_flock:
        if not got_flock:
            return {"ok": True, "skipped": True, "reason": "sync_busy"}
        return _sync_gdrive_backups_locked(db, backups_dir=backups_dir, eet_dir=eet_dir)


def _sync_gdrive_backups_locked(db: Database, backups_dir: Path | None = None, eet_dir: Path | None = None) -> dict[str, Any]:
    target_dir = Path(backups_dir) if backups_dir is not None else db.backup_dir
    cert_dir = Path(eet_dir) if eet_dir is not None else EET_DIR
    rclone_bin = shutil.which("rclone")
    if not rclone_bin:
        return {"ok": True, "skipped": True, "reason": "rclone_not_installed"}

    try:
        remotes = subprocess.run(
            [rclone_bin, "listremotes"],
            capture_output=True,
            text=True,
            timeout=15,
        )
    except Exception as exc:
        return _record_gdrive_failure(db, f"Chyba spuštění rclone: {exc}")

    if remotes.returncode != 0 or "gdrive:" not in remotes.stdout.splitlines():
        return {"ok": True, "skipped": True, "reason": "gdrive_not_configured"}

    try:
        copy_res = subprocess.run(
            [
                rclone_bin,
                "copy",
                str(target_dir),
                RCLONE_REMOTE,
                "--include",
                "pokladna_*.db.gz",
                "--include",
                "pokladna_*.db",
            ],
            capture_output=True,
            text=True,
            timeout=180,
        )
    except Exception as exc:
        return _record_gdrive_failure(db, f"Upload záloh selhal: {exc}")

    if copy_res.returncode != 0:
        err = (copy_res.stderr or copy_res.stdout or f"rclone exit {copy_res.returncode}").strip()
        return _record_gdrive_failure(db, err)

    # Off-site záloha šifrovaných EET 2.0 certifikátů (.p12) včetně automaticky obnovených verzí
    if cert_dir.exists():
        try:
            subprocess.run(
                [
                    rclone_bin,
                    "copy",
                    str(cert_dir),
                    f"{RCLONE_REMOTE}/eet",
                    "--include",
                    "*.p12",
                ],
                capture_output=True,
                text=True,
                timeout=60,
            )
        except Exception:
            pass

    # Úklid starších záloh DB na Drive (jen soubory pokladna_*, nesahá na podsložku eet/)
    try:
        subprocess.run(
            [
                rclone_bin,
                "delete",
                "--min-age",
                f"{RCLONE_RETENTION_DAYS}d",
                "--include",
                "pokladna_*.db.gz",
                "--include",
                "pokladna_*.db",
                RCLONE_REMOTE,
            ],
            capture_output=True,
            text=True,
            timeout=60,
        )
    except Exception:
        pass

    utc_now, _, _ = now_timestamps()
    db.set_setting("gdrive_last_status", "ok")
    db.set_setting("gdrive_last_ok_at", utc_now)
    db.set_setting("gdrive_failed_since_utc", "")
    db.set_setting("gdrive_last_error", "")
    db.set_setting("gdrive_next_retry_at_utc", "")
    return {"ok": True, "skipped": False, "synced_at_utc": utc_now}


def _record_gdrive_failure(db: Database, error_text: str) -> dict[str, Any]:
    utc_now, _, _ = now_timestamps()
    s = db.get_all_settings()
    failed_since = (s.get("gdrive_failed_since_utc") or "").strip() or utc_now
    next_retry = (datetime.now(timezone.utc) + timedelta(seconds=GDRIVE_RETRY_SECONDS)).isoformat(timespec="seconds")
    clean_err = str(error_text).strip()[:500]
    db.set_setting("gdrive_last_status", "error")
    db.set_setting("gdrive_failed_since_utc", failed_since)
    db.set_setting("gdrive_last_error", clean_err)
    db.set_setting("gdrive_next_retry_at_utc", next_retry)
    db.log_audit_event("GDRIVE_BACKUP_ERROR", {"error": clean_err, "failed_since_utc": failed_since})
    return {"ok": False, "skipped": False, "error": clean_err, "failed_since_utc": failed_since}


class OutboxService:
    """Správa fronty e-mailů a retry záloh na Google Drive (voláno z background workeru i API)."""

    def __init__(self, db: Database) -> None:
        self.db = db
        self._lock = threading.Lock()
        self._gdrive_lock = threading.Lock()

    def process_email_queue_once(self, limit: int = 10) -> dict[str, Any]:
        if not self._lock.acquire(blocking=False):
            return {"processed": 0, "sent": 0, "retried": 0, "skipped_busy": True}
        try:
            due = self.db.get_due_outbox_emails(limit=limit)
            if not due:
                return {"processed": 0, "sent": 0, "retried": 0}
            raw_settings = self.db.get_all_settings()
            if not str(raw_settings.get("smtp_host", "") or "").strip():
                return {"processed": 0, "sent": 0, "retried": 0, "skipped_no_smtp": True}

            sent = 0
            retried = 0
            for item in due:
                oid = int(item["id"])
                attempts = int(item["attempt_count"] or 0) + 1
                try:
                    send_email_smtp(
                        raw_settings,
                        subject=item["subject"],
                        body_text=item["body_text"],
                        body_html=item.get("body_html"),
                        recipients_override=item["recipients"],
                    )
                    self.db.mark_outbox_email_sent(oid, attempts)
                    sent += 1
                except Exception as exc:
                    self.db.mark_outbox_email_retry(oid, attempts, _next_retry_iso(attempts), str(exc))
                    retried += 1
            return {"processed": len(due), "sent": sent, "retried": retried}
        finally:
            self._lock.release()

    def retry_gdrive_if_due(self, force: bool = False) -> dict[str, Any]:
        s = self.db.get_all_settings()
        if not force and s.get("gdrive_last_status") != "error":
            return {"attempted": False}
        if not force:
            nxt = _parse_utc(s.get("gdrive_next_retry_at_utc"))
            if nxt is not None and datetime.now(timezone.utc) < nxt:
                return {"attempted": False}
        if not self._gdrive_lock.acquire(blocking=False):
            return {"attempted": False, "skipped_busy": True}
        try:
            res = sync_gdrive_backups(self.db)
            return {"attempted": True, **res}
        finally:
            self._gdrive_lock.release()

    def get_status_summary(self, warn_hours: float = OUTBOX_WARN_HOURS) -> dict[str, Any]:
        now_utc = datetime.now(timezone.utc)
        pending = self.db.list_pending_outbox_emails(limit=50)
        s = self.db.get_all_settings()

        enriched_emails: list[dict[str, Any]] = []
        overdue_emails: list[dict[str, Any]] = []
        for item in pending:
            created_dt = _parse_utc(item.get("created_at_utc"))
            age_hours = (now_utc - created_dt).total_seconds() / 3600.0 if created_dt else 0.0
            is_overdue = age_hours >= warn_hours
            entry = {
                **item,
                "age_hours": round(age_hours, 1),
                "overdue": is_overdue,
            }
            enriched_emails.append(entry)
            if is_overdue:
                overdue_emails.append(entry)

        gd_status = s.get("gdrive_last_status", "")
        gd_failed_since = (s.get("gdrive_failed_since_utc") or "").strip()
        gd_age_hours = 0.0
        gd_overdue = False
        if gd_status == "error" and gd_failed_since:
            fdt = _parse_utc(gd_failed_since)
            if fdt:
                gd_age_hours = (now_utc - fdt).total_seconds() / 3600.0
                gd_overdue = gd_age_hours >= warn_hours

        alerts: list[dict[str, str]] = []
        for em in overdue_emails[:2]:
            hrs = max(1, int(round(em["age_hours"])))
            alerts.append(
                {
                    "red": f"Nepodařilo se odeslat e-mail: {em['label']} (čeká {hrs} h)",
                    "blue": "Čeká ve frontě, pokladna odeslání automaticky opakuje.",
                }
            )
        if len(overdue_emails) > 2:
            rest = len(overdue_emails) - 2
            alerts.append(
                {
                    "red": f"Další neodeslané e-maily ve frontě: {rest}",
                    "blue": "Pokladna se pokouší odeslání automaticky opakovat.",
                }
            )

        if gd_overdue:
            hrs = max(1, int(round(gd_age_hours)))
            alerts.append(
                {
                    "red": f"Nepodařila se záloha databáze na Google Drive (čeká {hrs} h)",
                    "blue": "Čeká ve frontě, pokladna zálohování automaticky opakuje.",
                }
            )

        return {
            "pending_email_count": len(enriched_emails),
            "overdue_email_count": len(overdue_emails),
            "pending_emails": enriched_emails,
            "gdrive": {
                "status": gd_status or "unknown",
                "last_ok_at": s.get("gdrive_last_ok_at", ""),
                "failed_since_utc": gd_failed_since,
                "last_error": s.get("gdrive_last_error", ""),
                "age_hours": round(gd_age_hours, 1),
                "overdue": gd_overdue,
            },
            "overdue_total": len(overdue_emails) + (1 if gd_overdue else 0),
            "screensaver_alerts": alerts,
        }
