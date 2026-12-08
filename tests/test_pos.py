"""Automatické testy pro pokladnu (DPH, slevy, neměnnost dokladů, storno, uzávěrky, CSV, PIN)."""

from __future__ import annotations

import sqlite3
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from pokladna.db import Database
from pokladna.main import create_app
from pokladna.vat import compute_receipt, split_vat_from_gross


@pytest.fixture
def client(tmp_path: Path) -> tuple[TestClient, Database]:
    db = Database(db_path=tmp_path / "test.db", backup_dir=tmp_path / "backups")
    app = create_app(db=db)
    return TestClient(app), db


def test_czech_vat_math():
    # 250 Kč s 21% DPH -> DPH = 43,39 Kč, základ = 206,61 Kč
    net, vat = split_vat_from_gross(25000, 21)
    assert net == 20661
    assert vat == 4339
    assert net + vat == 25000

    # 180 Kč s 12% DPH -> DPH = 19,29 Kč, základ = 160,71 Kč
    net12, vat12 = split_vat_from_gross(18000, 12)
    assert net12 == 16071
    assert vat12 == 1929
    assert net12 + vat12 == 18000

    # Symetrie pro storno
    s_net, s_vat = split_vat_from_gross(-25000, 21)
    assert s_net == -20661
    assert s_vat == -4339


def test_receipt_discounts_and_vat_allocation():
    computed = compute_receipt(
        [
            {
                "category_id": 1,
                "category_name": "Řezané květiny",
                "vat_rate": 21,
                "quantity": 3,
                "unit_price_kc": 100,
                "discount_type": "percent",
                "discount_value": 10,  # 300 - 30 = 270 Kč
            },
            {
                "category_id": 2,
                "category_name": "Pokojové rostliny",
                "vat_rate": 12,
                "quantity": 1,
                "unit_price_kc": 130,
                "discount_type": "none",
                "discount_value": 0,  # 130 Kč
            },
        ],
        cart_discount_type="amount",
        cart_discount_value=40,  # celkem před slevou košíku 400 -> po slevě 360 Kč
    )
    assert computed.subtotal_halere == 43000
    assert computed.item_discount_total_halere == 3000
    assert computed.cart_discount_halere == 4000
    assert computed.total_halere == 36000
    assert sum(v.gross_halere for v in computed.vat_summary) == 36000
    assert computed.net_total_halere + computed.vat_total_halere == 36000


def test_full_sale_storno_immutability_and_reports(client):
    tc, db = client
    assert db.get_wal_status().lower() == "wal"

    # 1. Prodej hotově s vrácením
    res = tc.post(
        "/api/receipts",
        json={
            "items": [
                {"category_id": 1, "quantity": 2, "unit_price_kc": 125},
                {"category_id": 2, "quantity": 1, "unit_price_kc": 180},
            ],
            "payment_method": "cash",
            "cash_tendered_kc": 500,
        },
    )
    assert res.status_code == 200
    r1 = res.json()
    assert len(r1["receipt_no"].split("-")[0]) == 6  # YYYYMM
    assert r1["receipt_no"].endswith("-000001")
    assert r1["total_halere"] == 43000
    assert r1["cash_change_halere"] == 7000
    assert r1["print_result"]["drawer_opened"] is True
    assert "CELKEM K ÚHRADĚ:" in r1["preview_text"]

    # 2. Neměnnost vystaveného dokladu v SQLite (triggery)
    with pytest.raises(sqlite3.IntegrityError):
        with db.transaction() as conn:
            conn.execute("UPDATE receipts SET total_halere = 0 WHERE id = ?", (r1["id"],))
    with pytest.raises(sqlite3.IntegrityError):
        with db.transaction() as conn:
            conn.execute("DELETE FROM receipts WHERE id = ?", (r1["id"],))

    # 3. Storno bez PINu selže (výchozí PIN je 1234)
    res_no_pin = tc.post(f"/api/receipts/{r1['id']}/storno", json={"reason": "Omyl"})
    assert res_no_pin.status_code == 403

    # 4. Storno s platným PINem projde
    res_storno = tc.post(
        f"/api/receipts/{r1['id']}/storno",
        json={"reason": "Zákazník si to rozmyslel"},
        headers={"X-POS-PIN": "1234"},
    )
    assert res_storno.status_code == 200
    storno = res_storno.json()
    assert storno["doc_type"] == "STORNO"
    assert storno["total_halere"] == -43000

    # 5. Dvojité storno stejného dokladu je zakázáno
    res_dup = tc.post(
        f"/api/receipts/{r1['id']}/storno",
        json={"reason": "Podruhé"},
        headers={"X-POS-PIN": "1234"},
    )
    assert res_dup.status_code == 400

    # 6. Druhý prodej kartou
    res2 = tc.post(
        "/api/receipts",
        json={
            "items": [{"category_id": 3, "quantity": 1, "unit_price_kc": 350}],
            "payment_method": "card",
        },
    )
    assert res2.status_code == 200
    assert res2.json()["print_result"]["drawer_opened"] is False

    # 7. Z-uzávěrka musí mít po stornu prvního dokladu přesně 350 Kč (karta)
    res_z = tc.post("/api/reports/z")
    assert res_z.status_code == 200
    z = res_z.json()
    assert z["sale_count"] == 2
    assert z["storno_count"] == 1
    assert z["cash_halere"] == 0
    assert z["card_halere"] == 35000
    assert z["total_halere"] == 35000

    # 8. Export CSV pro účetní
    res_csv = tc.get("/api/export/csv")
    assert res_csv.status_code == 200
    text = res_csv.content.decode("utf-8-sig")
    assert "Číslo dokladu;Typ;" in text
    assert "Storno;20" in text or ";Storno;" in text

    # 9. Online záloha DB
    res_bk = tc.post("/api/backups/create", headers={"X-POS-PIN": "1234"})
    assert res_bk.status_code == 200
    assert Path(res_bk.json()["backup"]["path"]).exists()

    # 10. Idempotence (ochrana proti dvojkliku se stejným client_request_id)
    idem_payload = {
        "items": [{"category_id": 1, "quantity": 1, "unit_price_kc": 100}],
        "payment_method": "cash",
        "client_request_id": "test-double-tap-001",
    }
    first = tc.post("/api/receipts", json=idem_payload)
    second = tc.post("/api/receipts", json=idem_payload)
    assert first.status_code == 200
    assert second.status_code == 200
    assert first.json()["id"] == second.json()["id"]
    assert first.json()["receipt_no"] == second.json()["receipt_no"]
    assert second.json().get("duplicate_ignored") is True

    # 11. Automatické denní a měsíční uzávěrky (simulace dne v příštím měsíci)
    auto1 = db.run_scheduled_closures(today_str="2099-01-01")
    assert len(auto1["daily"]) == 1
    assert len(auto1["monthly"]) == 1
    assert auto1["monthly"][0].startswith("ZM-")
    # Opakované spuštění nesmí vytvořit duplicity
    auto2 = db.run_scheduled_closures(today_str="2099-01-01")
    assert auto2["daily"] == []
    assert auto2["monthly"] == []


def test_z_report_email_custom_recipient(tmp_path: Path, monkeypatch):
    import pokladna.main as main_mod

    db = Database(db_path=tmp_path / "pokladna_mail.db", backup_dir=tmp_path / "backups")
    db.update_settings_and_categories(
        {
            "shop_name": "Květinka",
            "shop_owner": "Petra Chlubnová & Hana Lízrová",
            "shop_address": "Náměstí Svobody 12, Brno",
            "shop_phone": "735 522 230",
        },
        None,
    )
    app = create_app(db=db, start_eet_worker=False)
    tc = TestClient(app)

    r_sale = tc.post(
        "/api/receipts",
        json={"items": [{"category_id": 1, "quantity": 1, "unit_price_kc": 120}], "payment_method": "cash"},
    ).json()
    assert "Petra Chlubnová & Hana Lízrová" in r_sale["preview_text"]
    assert "telefon: 735 522 230" in r_sale["preview_text"]
    z = tc.post("/api/reports/z").json()

    captured = []

    def fake_send(settings, subject, body_text, attachment=None, recipients_override=None):
        captured.append(
            {
                "subject": subject,
                "body_text": body_text,
                "has_attachment": attachment is not None,
                "recipients_override": recipients_override,
            }
        )
        return recipients_override if recipients_override is not None else ["default@example.cz"]

    monkeypatch.setattr(main_mod, "send_email_smtp", fake_send)

    # 1. Vlastní příjemce (účetní z modálu), bez CSV přílohy a se jménem, adresou i telefonem v záhlaví
    r1 = tc.post(f"/api/reports/z/{z['id']}/email", json={"recipient": "ucetni@example.cz"})
    assert r1.status_code == 200
    assert r1.json() == {"ok": True, "recipients": ["ucetni@example.cz"]}
    assert captured[-1]["recipients_override"] == ["ucetni@example.cz"]
    assert z["report_no"] in captured[-1]["subject"]
    assert captured[-1]["has_attachment"] is False
    assert "Petra Chlubnová & Hana Lízrová" in captured[-1]["body_text"]
    assert "Náměstí Svobody 12, Brno" in captured[-1]["body_text"]
    assert "telefon: 735 522 230" in captured[-1]["body_text"]

    # 2. Neplatná adresa -> 400
    r2 = tc.post(f"/api/reports/z/{z['id']}/email", json={"recipient": "neplatna-adresa"})
    assert r2.status_code == 400

    # 3. Bez těla -> zpětná kompatibilita (výchozí příjemci z nastavení)
    r3 = tc.post(f"/api/reports/z/{z['id']}/email")
    assert r3.status_code == 200
    assert r3.json() == {"ok": True, "recipients": ["default@example.cz"]}
    assert captured[-1]["recipients_override"] is None


def test_owner_monthly_and_yearly_stats_emails(tmp_path: Path, monkeypatch):
    import pokladna.stats_report as stats_mod

    db = Database(db_path=tmp_path / "pokladna_stats.db", backup_dir=tmp_path / "backups")
    db.update_settings_and_categories(
        {
            "shop_name": "Květinka",
            "shop_owner": "Petra Chlubnová & Hana Lízrová",
            "report_email_1": "majitelka@example.cz",
            "report_email_2": "ucetni@example.cz",
            "smtp_host": "smtp.example.cz",
            "stats_email_enabled": True,
        },
        None,
    )
    app = create_app(db=db, start_eet_worker=False)
    tc = TestClient(app)

    r1 = tc.post(
        "/api/receipts",
        json={"items": [{"category_id": 1, "quantity": 2, "unit_price_kc": 150}], "payment_method": "cash"},
    ).json()
    tc.post(
        "/api/receipts",
        json={"items": [{"category_id": 2, "quantity": 1, "unit_price_kc": 250}], "payment_method": "card"},
    )
    sale_year = int(r1["business_date"][:4])
    sale_month = int(r1["business_date"][5:7])
    next_y, next_m = (sale_year + 1, 1) if sale_month == 12 else (sale_year, sale_month + 1)

    sent = []

    def fake_send(settings, subject, body_text, attachment=None, recipients_override=None, body_html=None):
        sent.append(
            {
                "subject": subject,
                "body_text": body_text,
                "body_html": body_html,
                "recipients": recipients_override,
            }
        )
        return recipients_override or []

    monkeypatch.setattr(stats_mod, "send_email_smtp", fake_send)

    # 1. Plánované odeslání 1. dne následujícího měsíce -> měsíční statistika jen majitelce
    res_m = stats_mod.send_scheduled_stats_emails(db, today_str=f"{next_y:04d}-{next_m:02d}-01")
    assert res_m["monthly_sent"] == f"{sale_year:04d}-{sale_month:02d}"
    assert len(sent) >= 1
    assert sent[0]["recipients"] == ["majitelka@example.cz"]
    assert "Měsíční statistika" in sent[0]["subject"]
    assert sent[0]["body_html"] and "Rozložení podle 4 druhů zboží" in sent[0]["body_html"]

    # 2. Roční statistika 1. 1. následujícího roku (pokud ještě neproběhla v bodě 1)
    if next_m != 1:
        res_y = stats_mod.send_scheduled_stats_emails(db, today_str=f"{sale_year + 1:04d}-01-01")
        assert res_y["yearly_sent"] == f"{sale_year:04d}"
    else:
        assert res_m["yearly_sent"] == f"{sale_year:04d}"
    yearly_mails = [m for m in sent if "Roční statistika" in m["subject"]]
    assert len(yearly_mails) == 1
    assert yearly_mails[0]["recipients"] == ["majitelka@example.cz"]
    assert "TOP 5 nejsilnějších dnů roku" in yearly_mails[0]["body_html"]

    # 3. Opakované volání nesmí poslat duplicity
    before_cnt = len(sent)
    res_dup = stats_mod.send_scheduled_stats_emails(db, today_str=f"{sale_year + 1:04d}-01-01")
    assert res_dup["yearly_sent"] is None
    assert len(sent) == before_cnt

    # 4. Přepínač vypnuto -> nic neposílá
    db.update_settings_and_categories({"stats_email_enabled": False}, None)
    db.set_setting("stats_last_monthly_sent", "")
    res_off = stats_mod.send_scheduled_stats_emails(db, today_str=f"{next_y:04d}-{next_m:02d}-01")
    assert res_off["skipped_reason"] == "disabled"
    assert len(sent) == before_cnt

    # 5. Ruční náhled přes API (s PINem) -> pošle na E-mail 1
    prev_resp = tc.post("/api/email/stats-preview", headers={"X-POS-PIN": "1234"})
    assert prev_resp.status_code == 200
    assert prev_resp.json()["recipients"] == ["majitelka@example.cz"]
    assert "(náhled)" in sent[-1]["subject"]
