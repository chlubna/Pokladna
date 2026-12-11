"""Testy pro beta modul online objednávek (β Objednávky)."""

from __future__ import annotations

from pathlib import Path

from fastapi.testclient import TestClient

from pokladna.db import Database
from pokladna.main import create_app
from pokladna.printer import PrinterService


def _make_client(tmp_path: Path) -> TestClient:
    db = Database(db_path=tmp_path / "test_orders.db", backup_dir=tmp_path / "backups")
    app = create_app(db=db, start_eet_worker=False)
    return TestClient(app)


def test_orders_demo_decision_ticket_and_receipt_link(tmp_path: Path) -> None:
    client = _make_client(tmp_path)

    # 1. Vytvoření demo objednávky
    r = client.post("/api/orders/demo")
    assert r.status_code == 200
    data = r.json()
    order = data["order"]
    assert order["order_code"].startswith("DEMO-")
    assert order["status"] == "NEW"
    assert data["new_count"] == 1

    # 2. Seznam objednávek a bootstrap new_count
    boot = client.get("/api/bootstrap").json()
    assert boot["orders_new_count"] == 1

    lst = client.get("/api/orders").json()
    assert lst["new_count"] == 1
    assert len(lst["orders"]) == 1

    # 3. Změna vytížení
    rb = client.post("/api/orders/busy", json={"busy_level": "peak"})
    assert rb.status_code == 200
    assert rb.json()["busy_level"] == "peak"

    # 4. Přijetí objednávky s komentářem
    rd = client.post(
        f"/api/orders/{order['id']}/decision",
        json={"status": "ACCEPTED", "staff_comment": "Těšíme se v 15:00"},
    )
    assert rd.status_code == 200
    assert rd.json()["order"]["status"] == "ACCEPTED"
    assert rd.json()["order"]["staff_comment"] == "Těšíme se v 15:00"
    assert rd.json()["new_count"] == 0

    # 5a. Náhled pracovního lístku do dílny (bez tisku) a ověření CP852 pomlčky (30-35 cm místo 30?35 cm)
    rp = client.get(f"/api/orders/{order['id']}/ticket-preview")
    assert rp.status_code == 200
    preview_only = rp.json()["preview_text"]
    assert "LÍSTEK DO DÍLNY" in preview_only
    assert "cca 30-35 cm" in preview_only
    assert "–" not in preview_only

    # 5b. Ověření ESC/POS CP852 kódování typografických znaků (nesmí produkovat '?')
    raw = PrinterService._build_escpos_bytes("Rozměr: cca 30–35 cm — „Kulatá“…")
    assert b"?" not in raw
    assert b"30-35 cm" in raw

    # 5c. Tisk pracovního lístku do dílny (mock režim, bez daňového dokladu)
    rt = client.post(f"/api/orders/{order['id']}/print-ticket")
    assert rt.status_code == 200
    preview = rt.json()["preview_text"]
    assert "LÍSTEK DO DÍLNY" in preview
    assert order["order_code"] in preview
    assert "Kulatá kytice" in preview

    # 6. Namarkování objednávky do účtenky -> objednávka se označí jako COMPLETED a naváže receipt_id
    rc = client.post(
        "/api/receipts",
        json={
            "items": [{"category_id": 1, "quantity": 1, "unit_price_kc": 600, "custom_name": "Kulatá kytice M"}],
            "payment_method": "cash",
            "order_id": order["id"],
            "print_receipt": False,
        },
    )
    assert rc.status_code == 200
    receipt = rc.json()
    assert receipt["order_id"] == order["id"]

    lst2 = client.get("/api/orders").json()
    assert lst2["orders"][0]["status"] == "COMPLETED"
    assert lst2["orders"][0]["receipt_id"] == receipt["id"]
