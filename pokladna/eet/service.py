"""Vysokoúrovňová EET 2.0 služba: fronta, retry/backoff, obnova certifikátu a notifikace."""

from __future__ import annotations

import hashlib
import json
import threading
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

import httpx

from ..config import EET_ALERT_EMAIL_FIXED, EET_DIR
from ..db import Database, now_timestamps
from ..locks import try_file_lock
from ..mailer import send_email_smtp
from .cert_manager import CaeetRenewalClient, LoadedCertificate, load_p12, load_p12_file, save_p12_secure
from .client import EetClient, EetResponse

BACKOFF_SECONDS = (10, 30, 120, 300, 900)
CERT_WARN_DAYS = 30
QUEUE_WARN_HOURS = 6.0
QUEUE_EMAIL_HOURS = 24.0
QUEUE_DEADLINE_HOURS = 48.0
ALERT_COOLDOWN_HOURS = 12.0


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


def _alert_recipients(settings: dict[str, str]) -> list[str]:
    """Vrací první kontakt (report_email_1) + napevno chlubna@gmail.com. Druhý kontakt (účetní) se nespamuje."""
    out: list[str] = []
    first = (settings.get("report_email_1") or "").strip()
    for addr in (first, EET_ALERT_EMAIL_FIXED):
        if addr and addr.lower() not in [a.lower() for a in out]:
            out.append(addr)
    return out


class EetService:
    def __init__(
        self,
        db: Database,
        eet_dir: Path = EET_DIR,
        http_client: httpx.Client | None = None,
    ) -> None:
        self.db = db
        self.eet_dir = Path(eet_dir)
        self._http_client = http_client
        self._queue_lock = threading.Lock()
        self._renew_lock = threading.Lock()
        self._cert_cache_lock = threading.Lock()
        self._cert_cache: tuple[tuple[str, int, int, str], LoadedCertificate] | None = None

    def load_active_cert(self, settings: dict[str, str] | None = None) -> LoadedCertificate:
        s = settings or self.db.get_all_settings()
        cert_path = (s.get("eet_cert_path") or "").strip()
        cert_pwd = s.get("eet_cert_password") or ""
        if not cert_path:
            raise FileNotFoundError("Není nastaven soubor pokladního certifikátu (.p12).")
        p = Path(cert_path)
        if not p.exists():
            raise FileNotFoundError(f"Soubor certifikátu neexistuje: {p}")
        st = p.stat()
        pwd_hash = hashlib.sha256(cert_pwd.encode("utf-8")).hexdigest()
        cache_key = (str(p.resolve()), st.st_mtime_ns, st.st_size, pwd_hash)
        with self._cert_cache_lock:
            if self._cert_cache is not None and self._cert_cache[0] == cache_key:
                return self._cert_cache[1]
        loaded = load_p12_file(p, cert_pwd)
        with self._cert_cache_lock:
            self._cert_cache = (cache_key, loaded)
        return loaded

    def _effective_eic(self, settings: dict[str, str], cert: LoadedCertificate) -> str:
        raw = (settings.get("eet_eic") or "").strip().upper()
        if raw:
            return raw
        if cert.eic:
            return cert.eic.upper()
        return (settings.get("shop_dic") or "").strip().upper()

    def upload_certificate(self, filename: str, p12_bytes: bytes, password: str) -> dict[str, Any]:
        loaded = load_p12(p12_bytes, password)
        safe_name = "".join(c for c in Path(filename).name if c.isalnum() or c in ("-", "_", ".")) or "cert.p12"
        if not safe_name.lower().endswith(".p12"):
            safe_name += ".p12"
        target = save_p12_secure(p12_bytes, self.eet_dir / safe_name, archive_dir=self.eet_dir / "archive")
        self.db.set_setting("eet_cert_path", str(target))
        self.db.set_setting("eet_cert_password", password)
        if loaded.eic:
            self.db.set_setting("eet_eic", loaded.eic)
        # Vymaž předchozí chybu obnovy po ručním nahrání nového certifikátu
        self.db.set_setting("eet_last_renew_status", "")
        self.db.set_setting("eet_last_renew_error", "")
        self.db.log_audit_event(
            "EET_CERT_UPLOADED",
            {"file": target.name, "eic": loaded.eic, "valid_to": loaded.not_valid_after_utc.isoformat()},
        )
        return {
            "path": str(target),
            "cert": loaded.to_public_dict(),
        }

    def verify_connection(self) -> dict[str, Any]:
        s = self.db.get_all_settings()
        cert = self.load_active_cert(s)
        env = s.get("eet_env", "playground") or "playground"
        eic = self._effective_eic(s, cert)
        id_jednotky = int(s.get("eet_id_jednotky") or "11")
        id_pokl = s.get("eet_id_pokl") or "POKLADNA-1"
        _, local_now, _ = now_timestamps()

        client = EetClient(env=env, timeout_sec=10.0)
        resp = client.send_sale(
            cert,
            eic_popl=eic,
            id_jednotky=id_jednotky,
            id_pokl=id_pokl,
            porad_cis="OVERENI-TEST",
            dat_trzby=local_now,
            celk_trzba_halere=100,
            prvni_zaslani=True,
            overeni=True,
            http_client=self._http_client,
        )
        self.db.log_audit_event(
            "EET_VERIFY_CONNECTION",
            {"env": env, "ok": resp.ok, "error_code": resp.error_code, "tx_id": resp.transaction_id},
        )
        return {
            "env": env,
            "endpoint": client.endpoint_url,
            "eic": eic,
            "cert": cert.to_public_dict(),
            "response": resp.to_dict(),
        }

    def _next_retry_iso(self, attempt_count: int) -> str:
        idx = min(max(0, attempt_count - 1), len(BACKOFF_SECONDS) - 1)
        delay = BACKOFF_SECONDS[idx]
        nxt = datetime.now(timezone.utc) + timedelta(seconds=delay)
        return nxt.isoformat(timespec="seconds")

    def process_queue_once(self, limit: int = 20) -> dict[str, Any]:
        """Odešle všechny splatné položky z fronty eet_submissions (pod vláknovým i meziprocesovým zámkem)."""
        if not self._queue_lock.acquire(blocking=False):
            return {"processed": 0, "sent": 0, "retried": 0, "errors": 0, "skipped_busy": True}
        try:
            with try_file_lock(self.db.db_path.parent / ".eet_queue.lock") as got_flock:
                if not got_flock:
                    return {"processed": 0, "sent": 0, "retried": 0, "errors": 0, "skipped_busy": True}
                return self._process_queue_locked(limit=limit)
        finally:
            self._queue_lock.release()

    def _process_queue_locked(self, limit: int = 20) -> dict[str, Any]:
        s = self.db.get_all_settings()
        if s.get("eet_enabled", "0") != "1":
            return {"processed": 0, "sent": 0, "retried": 0, "errors": 0, "disabled": True}

        due = self.db.get_due_eet_submissions(limit=limit)
        if not due:
            return {"processed": 0, "sent": 0, "retried": 0, "errors": 0}

        env = s.get("eet_env", "playground") or "playground"
        raw_id_jed = str(s.get("eet_id_jednotky") or "11").strip()
        id_jednotky = int(raw_id_jed) if raw_id_jed.isdigit() else 11
        id_pokl = s.get("eet_id_pokl") or "POKLADNA-1"

        try:
            cert = self.load_active_cert(s)
        except Exception as exc:
            err_msg = f"Chyba načtení EET certifikátu: {exc}"
            for item in due:
                attempts = int(item["attempt_count"]) + 1
                self.db.update_eet_submission(
                    int(item["submission_id"]),
                    status="PENDING",
                    env=env,
                    attempt_count=attempts,
                    next_retry_at_utc=self._next_retry_iso(attempts),
                    last_error=err_msg,
                )
            return {"processed": len(due), "sent": 0, "retried": len(due), "errors": 0, "cert_error": err_msg}

        eic = self._effective_eic(s, cert)
        client = EetClient(env=env, timeout_sec=8.0)

        sent = 0
        retried = 0
        errors = 0
        processed = 0

        own_http = self._http_client is None
        batch_http = self._http_client or httpx.Client(timeout=8.0, verify=True, http2=False)
        try:
            for item in due:
                processed += 1
                sub_id = int(item["submission_id"])
                prev_attempts = int(item["attempt_count"])
                new_attempts = prev_attempts + 1
                prvni_zaslani = prev_attempts == 0

                c_paid = int(item.get("cash_paid_halere") or 0)
                k_paid = int(item.get("card_paid_halere") or 0)
                v_red = int(item.get("voucher_redeemed_halere") or 0)
                if v_red != 0 or c_paid != 0 or k_paid != 0:
                    eet_amount_h = c_paid + k_paid
                else:
                    eet_amount_h = int(item["total_halere"])

                resp: EetResponse = client.send_sale(
                    cert,
                    eic_popl=eic,
                    id_jednotky=id_jednotky,
                    id_pokl=id_pokl,
                    porad_cis=str(item["receipt_no"]),
                    dat_trzby=str(item["created_at_local"]),
                    celk_trzba_halere=eet_amount_h,
                    prvni_zaslani=prvni_zaslani,
                    overeni=False,
                    http_client=batch_http,
                )
                utc_now, _, _ = now_timestamps()
                resp_json = json.dumps(resp.to_dict(), ensure_ascii=False)

                if resp.ok and resp.pok:
                    self.db.update_eet_submission(
                        sub_id,
                        status="SENT",
                        env=env,
                        attempt_count=new_attempts,
                        uuid_zpravy=resp.uuid_zpravy,
                        pok=resp.pok,
                        sent_at_utc=utc_now,
                        next_retry_at_utc=None,
                        last_error=None,
                        http_status=resp.http_status,
                        transaction_id=resp.transaction_id,
                        is_test=resp.is_test,
                        response_json=resp_json,
                    )
                    sent += 1
                elif resp.retryable:
                    self.db.update_eet_submission(
                        sub_id,
                        status="PENDING",
                        env=env,
                        attempt_count=new_attempts,
                        uuid_zpravy=resp.uuid_zpravy,
                        next_retry_at_utc=self._next_retry_iso(new_attempts),
                        last_error=resp.error_message,
                        http_status=resp.http_status,
                        transaction_id=resp.transaction_id,
                        is_test=resp.is_test,
                        response_json=resp_json,
                    )
                    retried += 1
                    # Při síťovém výpadku (bez HTTP odpovědi) neblokujeme worker zbytečnými timeouty dalších položek
                    if resp.http_status is None:
                        break
                else:
                    self.db.update_eet_submission(
                        sub_id,
                        status="ERROR",
                        env=env,
                        attempt_count=new_attempts,
                        uuid_zpravy=resp.uuid_zpravy,
                        next_retry_at_utc=None,
                        last_error=resp.error_message,
                        http_status=resp.http_status,
                        transaction_id=resp.transaction_id,
                        is_test=resp.is_test,
                        response_json=resp_json,
                    )
                    errors += 1
        finally:
            if own_http:
                batch_http.close()

        return {"processed": processed, "sent": sent, "retried": retried, "errors": errors}

    def renew_certificate_now(self, force: bool = False) -> dict[str, Any]:
        """Spustí automatickou obnovu certifikátu přes CAEET API JWT (pod meziprocesovým zámkem)."""
        with self._renew_lock:
            with try_file_lock(self.db.db_path.parent / ".eet_renew.lock") as got_flock:
                if not got_flock:
                    return {"renewed": False, "skipped": True, "reason": "Obnova certifikátu již probíhá v jiném procesu."}
                return self._renew_certificate_locked(force=force)

    def _renew_certificate_locked(self, force: bool = False) -> dict[str, Any]:
        s = self.db.get_all_settings()
        env = s.get("eet_env", "playground") or "playground"
        renew_days = int(s.get("eet_renew_days_before", "21") or 21)
        cert = self.load_active_cert(s)

        if not force and cert.days_remaining > renew_days:
            return {
                "renewed": False,
                "skipped": True,
                "reason": f"Certifikát je ještě platný {cert.days_remaining} dnů (obnova nastavena na ≤ {renew_days} dnů).",
                "cert": cert.to_public_dict(),
            }

        utc_now, _, _ = now_timestamps()
        caeet = CaeetRenewalClient(env=env)
        try:
            res = caeet.renew_certificate(cert, http_client=self._http_client)
            new_loaded: LoadedCertificate = res["loaded_cert"]
            current_path = Path(s.get("eet_cert_path") or str(self.eet_dir / f"eet_{new_loaded.eic or 'cert'}.p12"))
            saved_path = save_p12_secure(res["p12_bytes"], current_path, archive_dir=self.eet_dir / "archive")
            self.db.set_setting("eet_cert_path", str(saved_path))
            self.db.set_setting("eet_cert_password", res["password"])
            self.db.set_setting("eet_last_renew_status", "ok")
            self.db.set_setting("eet_last_renew_error", "")
            self.db.set_setting("eet_last_renew_at", utc_now)
            # Teprve po bezpečném uložení potvrdíme stažení na CA EET
            ack_ok = caeet.ack_download(cert, res["req_id"], http_client=self._http_client)
            self.db.log_audit_event(
                "EET_CERT_RENEWED",
                {
                    "req_id": res["req_id"],
                    "new_serial": new_loaded.serial_number,
                    "new_valid_to": new_loaded.not_valid_after_utc.isoformat(),
                    "ack_ok": ack_ok,
                },
            )
            return {
                "renewed": True,
                "req_id": res["req_id"],
                "ack_ok": ack_ok,
                "cert": new_loaded.to_public_dict(),
            }
        except Exception as exc:
            err_text = str(exc)
            self.db.set_setting("eet_last_renew_status", "error")
            self.db.set_setting("eet_last_renew_error", err_text[:500])
            self.db.set_setting("eet_last_renew_at", utc_now)
            self.db.log_audit_event("EET_CERT_RENEW_FAILED", {"error": err_text[:500]})
            self._send_alert_email(
                s,
                subject="POKLADNA EET 2.0: Automatická obnova certifikátu SELHALA",
                body=(
                    f"Automatická obnova pokladního certifikátu EET 2.0 ({env}) se nezdařila.\n\n"
                    f"Chyba: {err_text}\n"
                    f"Současný certifikát (EIČ {cert.eic}) vyprší: {cert.not_valid_after_utc.isoformat()} "
                    f"(zbývá {cert.days_remaining} dnů).\n\n"
                    "Pokud problém přetrvá, obnovte prosím certifikát ručně v portálu MOJE daně (DIS+) "
                    "a nahrajte nový soubor .p12 v Nastavení pokladny."
                ),
                cooldown_key="eet_last_cert_alert_at",
            )
            return {
                "renewed": False,
                "error": err_text,
                "cert": cert.to_public_dict(),
            }

    def _send_alert_email(
        self,
        settings: dict[str, str],
        *,
        subject: str,
        body: str,
        cooldown_key: str,
    ) -> bool:
        last_sent = _parse_utc(settings.get(cooldown_key))
        now_utc = datetime.now(timezone.utc)
        if last_sent and (now_utc - last_sent).total_seconds() < ALERT_COOLDOWN_HOURS * 3600:
            return False

        recipients = _alert_recipients(settings)
        if not recipients or not (settings.get("smtp_host") or "").strip():
            return False
        try:
            send_email_smtp(
                settings,
                subject=subject,
                body_text=body,
                recipients_override=recipients,
            )
            self.db.set_setting(cooldown_key, now_utc.isoformat(timespec="seconds"))
            self.db.log_audit_event("EET_ALERT_EMAIL_SENT", {"recipients": recipients, "subject": subject})
            return True
        except Exception as exc:
            self.db.enqueue_email(
                kind="EET_ALERT",
                label="Upozornění EET 2.0",
                recipients=recipients,
                subject=subject,
                body_text=body,
                dedup_key=f"eet_alert:{cooldown_key}",
                initial_error=str(exc),
                attempt_count=1,
            )
            self.db.log_audit_event("EET_ALERT_EMAIL_QUEUED", {"error": str(exc)[:300]})
            return False

    def check_alerts_and_maintenance(self) -> dict[str, Any]:
        """Kontroluje 24h frontu a automatickou obnovu certifikátu (volá worker i denní timer)."""
        s = self.db.get_all_settings()
        if s.get("eet_enabled", "0") != "1":
            return {"enabled": False}

        actions: dict[str, Any] = {"enabled": True, "queue_email_sent": False, "renew_result": None}
        stats = self.db.get_eet_queue_stats()
        oldest_dt = _parse_utc(stats.get("oldest_unsent_utc"))
        unsent_total = stats["pending_count"] + stats["error_count"]

        if unsent_total > 0 and oldest_dt is not None:
            age_hours = (datetime.now(timezone.utc) - oldest_dt).total_seconds() / 3600.0
            if age_hours >= QUEUE_EMAIL_HOURS:
                hours_left = max(0.0, QUEUE_DEADLINE_HOURS - age_hours)
                actions["queue_email_sent"] = self._send_alert_email(
                    s,
                    subject=f"POKLADNA EET 2.0: {unsent_total} neodeslaných dokladů déle než 24 hodin",
                    body=(
                        f"Ve frontě EET 2.0 čeká {unsent_total} neodeslaných dokladů "
                        f"(ve frontě: {stats['pending_count']}, s chybou: {stats['error_count']}).\n"
                        f"Nejstarší neodeslaný doklad čeká již {age_hours:.1f} hodin.\n"
                        f"Do uplynutí zákonné 48hodinové lhůty zbývá přibližně {hours_left:.1f} hodin.\n\n"
                        "Zkontrolujte prosím připojení k internetu na pokladně nebo stav dokladů v záložce Doklady."
                    ),
                    cooldown_key="eet_last_queue_alert_at",
                )

        # Kontrola automatické obnovy certifikátu
        if s.get("eet_auto_renew", "1") == "1" and (s.get("eet_cert_path") or "").strip():
            try:
                cert = self.load_active_cert(s)
                renew_days = int(s.get("eet_renew_days_before", "21") or 21)
                if cert.days_remaining <= renew_days and not cert.is_expired:
                    # Nespouštěj obnovu v každém ticku workeru — max 1× za 12 hodin při chybě
                    last_try = _parse_utc(s.get("eet_last_renew_at"))
                    if not last_try or (datetime.now(timezone.utc) - last_try).total_seconds() >= 12 * 3600:
                        actions["renew_result"] = self.renew_certificate_now(force=False)
                elif cert.is_expired:
                    self._send_alert_email(
                        s,
                        subject="POKLADNA EET 2.0: Pokladní certifikát EXPIROVAL",
                        body=(
                            f"Pokladní certifikát EET 2.0 (EIČ {cert.eic}) vypršel dne "
                            f"{cert.not_valid_after_utc.isoformat()}.\n"
                            "Prošlý certifikát nelze automaticky obnovit — vygenerujte prosím nový v DIS+ "
                            "a nahrajte jej v Nastavení pokladny."
                        ),
                        cooldown_key="eet_last_cert_alert_at",
                    )
            except Exception:
                pass

        return actions

    def get_status_summary(self) -> dict[str, Any]:
        """Stav EET 2.0 pro horní lištu, spořič obrazovky (červená+modrá hlášení) a Nastavení."""
        s = self.db.get_all_settings()
        enabled = s.get("eet_enabled", "0") == "1"
        env = s.get("eet_env", "playground") or "playground"
        auto_renew = s.get("eet_auto_renew", "1") == "1"
        renew_days = int(s.get("eet_renew_days_before", "21") or 21)

        stats = self.db.get_eet_queue_stats()
        unsent_total = stats["pending_count"] + stats["error_count"]
        oldest_dt = _parse_utc(stats.get("oldest_unsent_utc"))
        oldest_hours = None
        hours_left_48h = None
        if unsent_total > 0 and oldest_dt is not None:
            oldest_hours = round((datetime.now(timezone.utc) - oldest_dt).total_seconds() / 3600.0, 1)
            hours_left_48h = round(max(0.0, QUEUE_DEADLINE_HOURS - oldest_hours), 1)

        cert_info: dict[str, Any] | None = None
        cert_error: str | None = None
        if (s.get("eet_cert_path") or "").strip():
            try:
                cert_info = self.load_active_cert(s).to_public_dict()
            except Exception as exc:
                cert_error = str(exc)

        renew_status = s.get("eet_last_renew_status", "")
        renew_error = s.get("eet_last_renew_error", "")

        # Sestavení upozornění pro spořič obrazovky (nad hodinami: červená + modrá věta)
        screensaver_alerts: list[dict[str, str]] = []
        if enabled:
            # 1. Upozornění na frontu > 6 hodin
            if unsent_total > 0 and oldest_hours is not None and oldest_hours >= QUEUE_WARN_HOURS:
                h_age = int(oldest_hours)
                h_left = int(round(hours_left_48h or 0))
                doc_word = "neodeslaná účtenka" if unsent_total == 1 else ("neodeslané účtenky" if unsent_total < 5 else "neodeslaných účtenek")
                screensaver_alerts.append(
                    {
                        "kind": "queue",
                        "red": f"Ve frontě EET je {unsent_total} {doc_word} déle než {h_age} h.",
                        "blue": f"Zbývá {h_left} h do 48h lhůty k odeslání.",
                    }
                )

            # 2. Upozornění na certifikát (≤ 30 dní nebo selhání obnovy nebo expirovaný)
            if cert_error:
                screensaver_alerts.append(
                    {
                        "kind": "cert_error",
                        "red": f"Chyba EET certifikátu: {cert_error}",
                        "blue": "Zkontrolujte certifikát v Nastavení.",
                    }
                )
            elif cert_info is not None:
                days_left = int(cert_info["days_remaining"])
                if cert_info["is_expired"]:
                    screensaver_alerts.append(
                        {
                            "kind": "cert_expired",
                            "red": "Platnost EET certifikátu vypršela!",
                            "blue": "Nutná ruční obnova v DIS+ a nahrání v Nastavení.",
                        }
                    )
                elif renew_status == "error" and renew_error:
                    screensaver_alerts.append(
                        {
                            "kind": "cert_renew_failed",
                            "red": f"Automatická obnova EET certifikátu selhala ({renew_error[:90]}). Zbývá {days_left} dnů.",
                            "blue": "Byl odeslán e-mail — obnovte certifikát v DIS+.",
                        }
                    )
                elif days_left <= CERT_WARN_DAYS:
                    days_to_renew = max(0, days_left - renew_days)
                    if auto_renew:
                        if days_to_renew > 0:
                            blue_msg = f"Bude za {days_to_renew} dnů automaticky obnoven, netřeba nic dělat."
                        else:
                            blue_msg = "Automatická obnova proběhne při nejbližší kontrole, netřeba nic dělat."
                    else:
                        blue_msg = "Automatická obnova je vypnutá — obnovte jej ručně v DIS+."
                    screensaver_alerts.append(
                        {
                            "kind": "cert_expiring",
                            "red": f"Zbývá {days_left} dnů do konce platnosti EET certifikátu.",
                            "blue": blue_msg,
                        }
                    )

        return {
            "enabled": enabled,
            "env": env,
            "pending_count": stats["pending_count"],
            "error_count": stats["error_count"],
            "sent_count": stats["sent_count"],
            "unsent_count": unsent_total,
            "oldest_unsent_hours": oldest_hours,
            "hours_left_48h": hours_left_48h,
            "cert": cert_info,
            "cert_error": cert_error,
            "auto_renew": auto_renew,
            "renew_days_before": renew_days,
            "last_renew_status": renew_status,
            "last_renew_error": renew_error,
            "last_renew_at": s.get("eet_last_renew_at", ""),
            "screensaver_alerts": screensaver_alerts,
        }
