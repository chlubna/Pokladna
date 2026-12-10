"""Synchronizace beta online objednávek s Cloudflare Workerem + e-mailová upozornění zákazníkovi."""

from __future__ import annotations

import logging
import threading
from typing import Any

import httpx

from .db import Database, now_timestamps
from .outbox import send_or_enqueue_email

logger = logging.getLogger("pokladna.orders_sync")

BUSY_LABELS = {
    "calm": "Klidný provoz (reakce obvykle do 30 min)",
    "normal": "Běžný provoz (reakce obvykle do 1 hod)",
    "peak": "Velký provoz na prodejně (reakce až do 3 hod)",
}


def _fmt_kc(kc: int) -> str:
    return f"{int(kc or 0):,}".replace(",", " ") + " Kč"


class OrdersSyncService:
    """Stahuje nové objednávky z cloudu, odesílá změny stavu a e-maily zákazníkovi."""

    def __init__(self, db: Database) -> None:
        self.db = db
        self._lock = threading.Lock()
        self._client = httpx.Client(timeout=8.0)

    def _get_cloud_cfg(self) -> tuple[bool, str, str]:
        s = self.db.get_all_settings()
        enabled = s.get("orders_beta_enabled", "1") == "1"
        url = str(s.get("orders_cloud_url", "") or "").strip().rstrip("/")
        token = str(s.get("orders_api_token", "") or "").strip()
        return enabled, url, token

    def sync_once(self) -> dict[str, Any]:
        enabled, url, token = self._get_cloud_cfg()
        if not enabled or not url or not token:
            return {"ok": True, "skipped": True, "new_count": 0}

        if not self._lock.acquire(blocking=False):
            return {"ok": True, "skipped": True, "reason": "busy", "new_count": 0}
        try:
            resp = self._client.get(
                f"{url}/api/pos/orders",
                params={"limit": 100},
                headers={"Authorization": f"Bearer {token}"},
            )
            if resp.status_code != 200:
                err = f"HTTP {resp.status_code}: {resp.text[:160]}"
                self.db.set_setting("orders_last_sync_error", err)
                logger.warning("Synchronizace objednávek selhala: %s", err)
                return {"ok": False, "error": err, "new_count": 0}

            data = resp.json()
            remote_orders = data.get("orders") or []
            newly_imported = 0
            for item in remote_orders:
                row, is_new = self.db.upsert_remote_order(item)
                if is_new:
                    newly_imported += 1
                    self._send_ack_email_safe(row)

            utc_now, _, _ = now_timestamps()
            self.db.set_setting("orders_last_sync_at", utc_now)
            self.db.set_setting("orders_last_sync_error", "")
            return {
                "ok": True,
                "synced": len(remote_orders),
                "newly_imported": newly_imported,
                "new_count": self.db.count_new_orders(),
            }
        except Exception as exc:
            err = str(exc)[:200]
            self.db.set_setting("orders_last_sync_error", err)
            logger.warning("Chyba spojení při synchronizaci objednávek: %s", err)
            return {"ok": False, "error": err, "new_count": self.db.count_new_orders()}
        finally:
            self._lock.release()

    def push_status(self, order_code: str, status: str, staff_comment: str = "") -> dict[str, Any]:
        enabled, url, token = self._get_cloud_cfg()
        if not enabled or not url or not token:
            return {"ok": True, "skipped": True}
        try:
            resp = self._client.post(
                f"{url}/api/pos/orders/{order_code}/status",
                json={"status": status, "staff_comment": staff_comment},
                headers={"Authorization": f"Bearer {token}"},
            )
            if resp.status_code >= 400:
                logger.warning("Push stavu objednávky %s vrátil HTTP %s", order_code, resp.status_code)
                return {"ok": False, "status_code": resp.status_code}
            return {"ok": True}
        except Exception as exc:
            logger.warning("Push stavu objednávky %s selhal: %s", order_code, exc)
            return {"ok": False, "error": str(exc)}

    def push_busy_level(self, busy_level: str) -> dict[str, Any]:
        if busy_level not in BUSY_LABELS:
            raise ValueError("Neplatná úroveň vytížení.")
        self.db.set_setting("orders_busy_level", busy_level)
        enabled, url, token = self._get_cloud_cfg()
        if not enabled or not url or not token:
            return {"ok": True, "busy_level": busy_level, "cloud_synced": False}
        try:
            resp = self._client.post(
                f"{url}/api/pos/busy",
                json={"busy_level": busy_level},
                headers={"Authorization": f"Bearer {token}"},
            )
            ok = resp.status_code < 400
            if not ok:
                logger.warning("Push vytížení na cloud vrátil HTTP %s", resp.status_code)
            return {"ok": True, "busy_level": busy_level, "cloud_synced": ok}
        except Exception as exc:
            logger.warning("Push vytížení na cloud selhal: %s", exc)
            return {"ok": True, "busy_level": busy_level, "cloud_synced": False, "error": str(exc)}

    def _send_ack_email_safe(self, order: dict[str, Any]) -> None:
        """Pošle zákazníkovi kopii objednávky a očekávanou dobu reakce (pokud je SMTP nastaveno)."""
        if order.get("ack_email_sent"):
            return
        recipient = str(order.get("customer_email") or "").strip()
        if not recipient or "@" not in recipient:
            return
        raw_settings = self.db.get_all_settings()
        if not str(raw_settings.get("smtp_host", "") or "").strip():
            return

        shop_name = raw_settings.get("shop_name") or "Květinářství"
        shop_phone = raw_settings.get("shop_phone") or ""
        delivery_line = (
            f"Rozvoz: {order.get('delivery_zone_label', '')} – {order.get('delivery_address', '')}"
            if order.get("delivery_type") == "delivery"
            else "Předání: Osobní vyzvednutí na prodejně"
        )
        note_line = f"Poznámka: {order.get('note')}\n" if order.get("note") else ""
        est = order.get("response_estimate_text") or "během otevírací doby (Po–Pá 8–17, So 8–11)"

        subject = f"{shop_name} – Objednávka {order['order_code']} zařazena do fronty"
        body = (
            f"Dobrý den, {order['customer_name']},\n\n"
            f"děkujeme za vaši online objednávku v našem květinářství. "
            f"Zařadili jsme ji do fronty pod číslem {order['order_code']}.\n\n"
            f"Očekávaná doba reakce obsluhy: {est}.\n"
            f"Jakmile objednávku na prodejně zkontrolujeme, pošleme vám potvrzení "
            f"(případně se ozveme pro doladění detailů).\n\n"
            f"--- SOUHRN OBJEDNÁVKY {order['order_code']} ---\n"
            f"Vazba: {order['bouquet_label']} ({order['size_label']}, {order.get('size_dims', '')})\n"
            f"Barevné ladění: {order['color_label']}\n"
            f"{delivery_line}\n"
            f"Termín: {order['pickup_date']} kolem {order['pickup_time']}\n"
            f"{note_line}"
            f"Orientační cena celkem: {_fmt_kc(order['total_price_kc'])}\n\n"
            f"S pozdravem,\n{shop_name}"
            + (f"\nTel.: {shop_phone}" if shop_phone else "")
            + "\n"
        )

        try:
            send_or_enqueue_email(
                self.db,
                kind="ORDER_ACK",
                label=f"Kopie objednávky {order['order_code']}",
                subject=subject,
                body_text=body,
                recipients_override=[recipient],
                dedup_key=f"order_ack:{order['order_code']}",
                try_now=False,  # odešle background outbox worker bez zdržení syncu
            )
            self.db.mark_order_ack_sent(int(order["id"]))
        except Exception as exc:
            logger.warning("Nepodařilo se zařadit potvrzovací e-mail pro %s: %s", order["order_code"], exc)

    def send_decision_email(self, order: dict[str, Any], status: str, staff_comment: str = "") -> dict[str, Any]:
        """Odešle zákazníkovi e-mail o přijetí nebo odmítnutí objednávky (s případným komentářem)."""
        if status not in ("ACCEPTED", "REJECTED"):
            return {"sent": False, "queued": False, "skipped": True}
        recipient = str(order.get("customer_email") or "").strip()
        if not recipient or "@" not in recipient:
            return {"sent": False, "queued": False, "skipped": True}
        raw_settings = self.db.get_all_settings()
        if not str(raw_settings.get("smtp_host", "") or "").strip():
            return {"sent": False, "queued": False, "skipped": True, "reason": "no_smtp"}

        shop_name = raw_settings.get("shop_name") or "Květinářství"
        shop_phone = raw_settings.get("shop_phone") or ""
        comment_block = f"\nZpráva z květinářství:\n{staff_comment.strip()}\n" if staff_comment.strip() else ""

        if status == "ACCEPTED":
            subject = f"{shop_name} – Objednávka {order['order_code']} POTVRZENA"
            body = (
                f"Dobrý den, {order['customer_name']},\n\n"
                f"vaši objednávku {order['order_code']} jsme s radostí PŘIJALI a potvrzujeme ji.\n"
                f"{comment_block}\n"
                f"Vazba: {order['bouquet_label']} ({order['size_label']}, {order['color_label']})\n"
                f"Termín: {order['pickup_date']} kolem {order['pickup_time']}\n"
                f"Orientační cena celkem: {_fmt_kc(order['total_price_kc'])}\n\n"
                f"Budeme se na vás těšit!\n{shop_name}"
                + (f"\nTel.: {shop_phone}" if shop_phone else "")
                + "\n"
            )
        else:
            subject = f"{shop_name} – Objednávka {order['order_code']} (vyjádření květinářství)"
            body = (
                f"Dobrý den, {order['customer_name']},\n\n"
                f"omlouváme se, ale vaši objednávku {order['order_code']} v požadovaném termínu "
                f"bohužel nemůžeme přijmout.\n"
                f"{comment_block}\n"
                f"Pokud budete chtít domluvit jiný termín nebo variantu, neváhejte nám zavolat"
                + (f" na {shop_phone}" if shop_phone else "")
                + ".\n\n"
                f"S pozdravem,\n{shop_name}\n"
            )

        try:
            return send_or_enqueue_email(
                self.db,
                kind=f"ORDER_{status}",
                label=f"Objednávka {order['order_code']} ({status})",
                subject=subject,
                body_text=body,
                recipients_override=[recipient],
                dedup_key=f"order_decision:{order['order_code']}:{status}",
                try_now=True,
            )
        except Exception as exc:
            logger.warning("Chyba odeslání e-mailu rozhodnutí pro %s: %s", order["order_code"], exc)
            return {"sent": False, "queued": False, "error": str(exc)}
