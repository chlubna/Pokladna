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


def test_voucher_sale_redemption_storno_zreport_and_eet(tmp_path: Path):
    db = Database(db_path=tmp_path / "pokladna_voucher.db", backup_dir=tmp_path / "backups")
    db.update_settings_and_categories({"eet_enabled": True}, None)
    app = create_app(db=db, start_eet_worker=False)
    tc = TestClient(app)

    # 1. Prodej dárkového poukazu za 500 Kč (mimo DPH, platba hotově)
    r_sell = tc.post(
        "/api/receipts",
        json={
            "items": [{"category_id": 5, "quantity": 1, "unit_price_kc": 500}],
            "payment_method": "cash",
            "cash_tendered_kc": 500,
        },
    )
    assert r_sell.status_code == 200, r_sell.text
    sell_data = r_sell.json()
    assert sell_data["total_halere"] == 50000
    assert sell_data["net_total_halere"] == 0
    assert sell_data["vat_total_halere"] == 0
    assert sell_data["vat_summary"] == []
    assert sell_data["cash_paid_halere"] == 50000
    assert sell_data["voucher_redeemed_halere"] == 0
    assert sell_data["print_result"]["drawer_opened"] is True
    assert sell_data["eet"]["status"] == "PENDING"
    assert "Dárkový poukaz (mimo DPH)" in sell_data["preview_text"]
    assert "Rozpis DPH:" not in sell_data["preview_text"]

    # 2. Zákaz uplatnění poukazu na nákup poukazu
    r_bad1 = tc.post(
        "/api/receipts",
        json={
            "items": [{"category_id": 5, "quantity": 1, "unit_price_kc": 500}],
            "payment_method": "cash",
            "voucher_redeemed_kc": 200,
        },
    )
    assert r_bad1.status_code == 400

    # 3. Zákaz uplatnění vyšší částky než hodnota zboží
    r_bad2 = tc.post(
        "/api/receipts",
        json={
            "items": [{"category_id": 1, "quantity": 1, "unit_price_kc": 400}],
            "payment_method": "cash",
            "voucher_redeemed_kc": 500,
        },
    )
    assert r_bad2.status_code == 400

    # 4. Nákup zboží za 800 Kč (500 Kč ve 21 % + 300 Kč ve 12 %), uplatnění poukazu 500 Kč + doplatek 300 Kč hotově (přijato 500, vrátit 200)
    r_mix = tc.post(
        "/api/receipts",
        json={
            "items": [
                {"category_id": 1, "quantity": 1, "unit_price_kc": 500},
                {"category_id": 2, "quantity": 1, "unit_price_kc": 300},
            ],
            "payment_method": "cash",
            "voucher_redeemed_kc": 500,
            "cash_tendered_kc": 500,
        },
    )
    assert r_mix.status_code == 200, r_mix.text
    mix_data = r_mix.json()
    assert mix_data["total_halere"] == 80000
    assert mix_data["voucher_redeemed_halere"] == 50000
    assert mix_data["cash_paid_halere"] == 30000
    assert mix_data["card_paid_halere"] == 0
    assert mix_data["cash_change_halere"] == 20000
    assert mix_data["vat_total_halere"] > 0  # DPH z celých 800 Kč
    assert mix_data["print_result"]["drawer_opened"] is True
    assert mix_data["eet"]["status"] == "PENDING"
    assert "Poukaz + Hotovost" in mix_data["preview_text"]
    assert "Uplatněn poukaz:" in mix_data["preview_text"]
    assert "Doplatek hotově:" in mix_data["preview_text"]

    # 5. Celá úhrada poukazem (400 Kč zboží, 400 Kč poukaz -> doplatek 0 Kč, neotevře šuplík, neposílá do EET)
    r_full = tc.post(
        "/api/receipts",
        json={
            "items": [{"category_id": 2, "quantity": 1, "unit_price_kc": 400}],
            "payment_method": "cash",
            "voucher_redeemed_kc": 400,
        },
    )
    assert r_full.status_code == 200, r_full.text
    full_data = r_full.json()
    assert full_data["total_halere"] == 40000
    assert full_data["voucher_redeemed_halere"] == 40000
    assert full_data["cash_paid_halere"] == 0
    assert full_data["card_paid_halere"] == 0
    assert full_data["print_result"]["drawer_opened"] is False
    assert full_data["eet"]["status"] == "DISABLED"
    assert "Dárkový poukaz" in full_data["preview_text"]

    # 6. Kontrola EET fronty: jsou v ní jen 2 doklady (prodej poukazu 500 Kč a doplatek 300 Kč)
    due_eet = db.get_due_eet_submissions(limit=10)
    assert len(due_eet) == 2
    assert due_eet[0]["cash_paid_halere"] == 50000
    assert due_eet[1]["cash_paid_halere"] == 30000

    # 7. Z-uzávěrka musí sedět účetně bez dvojího započítání:
    # Zboží (s DPH): 800 + 400 = 1200 Kč (total_halere = goods_total_halere = 1200 Kč)
    # Poukazy (mimo DPH): prodáno 500 Kč, uplatněno 900 Kč
    # Přijaté platby: 500 + 300 = 800 hotově, 0 kartou -> received_total_halere = 800 Kč
    # Účetní rovnost: goods (1200) + voucher_sold (500) == cash (800) + card (0) + voucher_redeemed (900)
    z_resp = tc.post("/api/reports/z")
    assert z_resp.status_code == 200
    z = z_resp.json()
    assert z["goods_total_halere"] == 120000
    assert z["total_halere"] == 120000
    assert z["cash_halere"] == 80000
    assert z["card_halere"] == 0
    assert z["received_total_halere"] == 80000
    assert z["voucher_redeemed_halere"] == 90000
    assert z["voucher_sold_halere"] == 50000
    assert z["goods_total_halere"] + z["voucher_sold_halere"] == z["cash_halere"] + z["card_halere"] + z["voucher_redeemed_halere"]
    assert "CELKEM ZBOŽÍ (DPH):" in z["preview_text"]
    assert "Uplatněné poukazy:" in z["preview_text"]
    assert "Prodej poukazů (mimo DPH):" in z["preview_text"]
    assert "Celkem přijato (kasa+karta):" in z["preview_text"]

    # 7b. Statistiky za dnešek: 4 druhy zboží dávají v součtu 100 % a cash_count = 2 (nepočítá 100% poukaz)
    today_iso = sell_data["business_date"]
    stats = db.compute_period_stats(today_iso, today_iso)
    assert stats["goods_total_halere"] == 120000
    assert stats["received_total_halere"] == 80000
    assert stats["cash_count"] == 2
    assert stats["card_count"] == 0
    assert stats["voucher_redeemed_count"] == 2
    assert round(sum(c["share_pct"] for c in stats["categories"]), 1) == 100.0

    # 8. Storno kombinované platby (mix_data) -> symetricky vrátí -800 total, -500 poukaz, -300 hotově
    st_resp = tc.post(
        f"/api/receipts/{mix_data['id']}/storno",
        headers={"X-POS-PIN": "1234"},
        json={"reason": "Test storno s poukazem"},
    )
    assert st_resp.status_code == 200
    st = st_resp.json()
    assert st["total_halere"] == -80000
    assert st["voucher_redeemed_halere"] == -50000
    assert st["cash_paid_halere"] == -30000
    assert st["print_result"]["drawer_opened"] is True

    # 9. CSV export obsahuje sloupce poukazů
    csv_resp = tc.get("/api/export/csv")
    assert csv_resp.status_code == 200
    csv_text = csv_resp.content.decode("utf-8-sig")
    assert "Uplatněný poukaz (Kč)" in csv_text
    assert "Prodej poukazů (Kč)" in csv_text
    assert "Poukaz + Hotovost" in csv_text


def test_email_outbox_queue_retry_and_6h_alerts(tmp_path: Path, monkeypatch):
    from datetime import datetime, timedelta, timezone
    import pokladna.main as main_mod
    import pokladna.outbox as outbox_mod

    db = Database(db_path=tmp_path / "pokladna_outbox.db", backup_dir=tmp_path / "backups")
    db.update_settings_and_categories(
        {
            "shop_name": "Květinka",
            "report_email_2": "ucetni@example.cz",
            "smtp_host": "smtp.example.cz",
        },
        None,
    )
    app = create_app(db=db, start_eet_worker=False)
    tc = TestClient(app)

    # Vytvoř prodej + Z-uzávěrku
    tc.post("/api/receipts", json={"items": [{"category_id": 1, "quantity": 1, "unit_price_kc": 200}], "payment_method": "cash"})
    z = tc.post("/api/reports/z").json()

    # 1. Simuluj výpadek internetu/SMTP při ručním odeslání Z-uzávěrky -> musí se zafrontovat
    def fail_smtp(*args, **kwargs):
        raise OSError("Síť je nedostupná")

    monkeypatch.setattr(main_mod, "send_email_smtp", fail_smtp)
    monkeypatch.setattr(outbox_mod, "send_email_smtp", fail_smtp)

    resp = tc.post(f"/api/reports/z/{z['id']}/email", json={"recipient": "ucetni@example.cz"})
    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert body["ok"] is True
    assert body["queued"] is True

    # 2. Čerstvě zafrontovaná položka (< 6 h) -> žádné upozornění na spořiči / v horní liště
    st_fresh = tc.get("/api/outbox/status").json()
    assert st_fresh["pending_email_count"] == 1
    assert st_fresh["overdue_total"] == 0
    assert st_fresh["screensaver_alerts"] == []

    # 3. Posuneme čas vytvoření e-mailu a chyby Google Drive na před 7 hodin -> objeví se 2 alerty (> 6 h)
    old_utc = (datetime.now(timezone.utc) - timedelta(hours=7)).isoformat(timespec="seconds")
    with db.transaction() as conn:
        conn.execute("UPDATE email_outbox SET created_at_utc = ?, next_retry_at_utc = ?", (old_utc, old_utc))
    db.set_setting("gdrive_last_status", "error")
    db.set_setting("gdrive_failed_since_utc", old_utc)
    db.set_setting("gdrive_last_error", "network unreachable")

    st_old = tc.get("/api/outbox/status").json()
    assert st_old["overdue_email_count"] == 1
    assert st_old["gdrive"]["overdue"] is True
    assert st_old["overdue_total"] == 2
    assert len(st_old["screensaver_alerts"]) == 2
    assert any("Nepodařilo se odeslat e-mail" in a["red"] for a in st_old["screensaver_alerts"])
    assert any("Google Drive" in a["red"] for a in st_old["screensaver_alerts"])

    # 4. Internet se vrátí -> /api/outbox/process úspěšně odešle e-mail a odstraní jeho alert
    sent_calls = []

    def ok_smtp(settings, subject, body_text, attachment=None, recipients_override=None, body_html=None):
        sent_calls.append({"subject": subject, "recipients": recipients_override})
        return recipients_override or []

    monkeypatch.setattr(outbox_mod, "send_email_smtp", ok_smtp)
    proc = tc.post("/api/outbox/process").json()
    assert proc["email"]["sent"] == 1
    assert len(sent_calls) == 1
    assert proc["outbox_status"]["pending_email_count"] == 0
    assert proc["outbox_status"]["overdue_email_count"] == 0


def test_security_namedays_bank_transfer_and_gzip_backup(tmp_path: Path):
    import gzip
    from datetime import date, datetime
    from pokladna.config import LOCAL_TZ
    from pokladna.namedays import NamedayProvider, get_offline_nameday

    db = Database(db_path=tmp_path / "pokladna_sec.db", backup_dir=tmp_path / "backups")
    app = create_app(db=db, start_eet_worker=False)
    tc = TestClient(app)

    # 1. Whitelist printer_device + validace eet_id_jednotky
    bad_dev = tc.put(
        "/api/settings",
        headers={"X-POS-PIN": "1234"},
        json={"printer_device": "/opt/pokladna/data/pokladna.db"},
    )
    assert bad_dev.status_code == 400

    bad_jed = tc.put(
        "/api/settings",
        headers={"X-POS-PIN": "1234"},
        json={"eet_id_jednotky": "11abc"},
    )
    assert bad_jed.status_code == 400

    ok_dev = tc.put(
        "/api/settings",
        headers={"X-POS-PIN": "1234"},
        json={"printer_device": "/dev/epson-tm-t88v", "eet_id_jednotky": "551803"},
    )
    assert ok_dev.status_code == 200

    # 2. Připravená platební metoda bank_transfer (mimo EET 2.0) + tabulka payment_attempts
    db.update_settings_and_categories({"eet_enabled": True}, None)
    r_bt = tc.post(
        "/api/receipts",
        json={
            "items": [{"category_id": 1, "quantity": 1, "unit_price_kc": 600}],
            "payment_method": "bank_transfer",
        },
    )
    assert r_bt.status_code == 200, r_bt.text
    bt_data = r_bt.json()
    assert bt_data["payment_method"] == "bank_transfer"
    assert bt_data["eet"]["status"] == "DISABLED"
    assert "Bankovní převod / QR" in bt_data["preview_text"]

    # Ověř existenci tabulky payment_attempts v DB
    with db.read() as conn:
        pa_tbl = conn.execute("SELECT name FROM sqlite_master WHERE type='table' AND name='payment_attempts'").fetchone()
        assert pa_tbl is not None

    # 3. Komprimovaná záloha .db.gz s kontrolou integrity
    bk = db.create_backup()
    bk_path = Path(bk["path"])
    assert bk_path.name.endswith(".db.gz")
    assert bk_path.exists()
    with gzip.open(bk_path, "rb") as gz:
        header = gz.read(16)
    assert header == b"SQLite format 3\x00"

    # 4. Offline kalendář svátků (včetně Velikonoc)
    assert "Vratislav" in get_offline_nameday(date(2026, 12, 9))
    assert "Velikonoční pondělí" in get_offline_nameday(date(2026, 4, 6))
    np = NamedayProvider(allow_online=False)
    nd = np.get_for_datetime(datetime(2026, 12, 9, 12, 0, tzinfo=LOCAL_TZ))
    assert nd["source"] == "offline"
    assert "Vratislav" in nd["today"]
    assert "Julie" in nd["tomorrow"]

    # 5. PIN rate-limit (5 chybných pokusů -> 6. vrátí 429)
    for _ in range(5):
        r_bad = tc.post("/api/pin/verify", json={"pin": "9999"})
        assert r_bad.status_code == 403
    r_locked = tc.post("/api/pin/verify", json={"pin": "1234"})
    assert r_locked.status_code == 429


def test_z_report_uses_original_created_at_timestamp():
    from pokladna.printer import format_report_text

    summary = {
        "created_at_local": "2026-11-01T00:05:12+01:00",
        "sale_count": 3,
        "storno_count": 0,
        "cash_halere": 50000,
        "card_halere": 0,
        "total_halere": 50000,
        "goods_total_halere": 50000,
        "vat_summary": [],
        "category_summary": [],
    }
    text = format_report_text(
        title="Měsíční Z-uzávěrka",
        summary=summary,
        shop={"shop_name": "Květinka"},
        report_no="ZM-2026-10",
        period_label="2026-10",
        width=42,
    )
    assert "01.11.2026 00:05:12" in text
    assert "Vystaveno:" in text


def test_receipts_migration_and_legacy_fk_repair(tmp_path: Path):
    import sqlite3

    db_file = tmp_path / "pokladna_migr.db"
    db = Database(db_path=db_file, backup_dir=tmp_path / "backups")
    # Vytvoř 1 doklad, pak nasimuluj poškozený FK z migrace bez legacy_alter_table
    app = create_app(db=db, start_eet_worker=False)
    tc = TestClient(app)
    r0 = tc.post(
        "/api/receipts",
        json={"items": [{"category_id": 1, "quantity": 1, "unit_price_kc": 100}], "payment_method": "cash"},
    )
    assert r0.status_code == 200

    # Rozbij FK v sqlite_master stejně jako SQLite při přejmenování na receipts_legacy_migr
    raw = sqlite3.connect(db_file)
    raw.execute("PRAGMA writable_schema = ON;")
    raw.execute(
        """
        UPDATE sqlite_master
        SET sql = replace(sql, 'REFERENCES receipts(id)', 'REFERENCES "receipts_legacy_migr"(id)')
        WHERE type = 'table' AND name IN ('receipt_items', 'receipt_vat_summary', 'eet_submissions', 'payment_attempts');
        """
    )
    raw.commit()
    raw.execute("PRAGMA writable_schema = RESET;")
    raw.close()

    # Opětovná inicializace DB musí FK automaticky opravit
    db2 = Database(db_path=db_file, backup_dir=tmp_path / "backups")
    with db2.read() as conn:
        broken = conn.execute("SELECT name FROM sqlite_master WHERE sql LIKE '%receipts_legacy_migr%'").fetchall()
        assert broken == []
        fk_err = conn.execute("PRAGMA foreign_key_check;").fetchall()
        assert fk_err == []

    # Prodej s uplatněním poukazu musí projít bez chyby 500
    app2 = create_app(db=db2, start_eet_worker=False)
    tc2 = TestClient(app2)
    r1 = tc2.post(
        "/api/receipts",
        json={
            "items": [{"category_id": 1, "quantity": 1, "unit_price_kc": 300}],
            "payment_method": "cash",
            "voucher_redeemed_kc": 200,
            "cash_tendered_kc": 100,
        },
    )
    assert r1.status_code == 200, r1.text
    assert r1.json()["voucher_redeemed_halere"] == 20000
    assert r1.json()["cash_paid_halere"] == 10000


def test_router_wisp_list_endpoint_and_settings(tmp_path: Path):
    db = Database(db_path=tmp_path / "wisp.db", backup_dir=tmp_path / "backups")
    app = create_app(db=db, start_eet_worker=False)
    tc = TestClient(app)

    # Bez tokenu v DB -> 401
    assert tc.get("/api/router/wisp-list").status_code == 401

    # Nastav token a 2 sítě přes update_settings
    with db.transaction() as conn:
        conn.execute(
            "INSERT OR REPLACE INTO settings(key, value, updated_at) VALUES ('wisp_router_token', 'tok-secret-123', '2026-01-01')"
        )
    r_upd = tc.put(
        "/api/settings",
        headers={"X-POS-PIN": "1234"},
        json={
            "wisp_ap_1_ssid": "paskalwlan",
            "wisp_ap_1_psk": "pass1",
            "wisp_ap_2_ssid": "AndroidAP",
            "wisp_ap_2_psk": "pass2",
            "wisp_ap_3_ssid": "OnlySsid",
            "wisp_ap_3_psk": "",
        },
    )
    assert r_upd.status_code == 200, r_upd.text

    # Špatný token -> 401
    assert tc.get("/api/router/wisp-list", headers={"Authorization": "Bearer wrong"}).status_code == 401

    # Správný token -> vrací jen kompletní řádky v pořadí
    r_ok = tc.get("/api/router/wisp-list", headers={"Authorization": "Bearer tok-secret-123"})
    assert r_ok.status_code == 200
    assert r_ok.text == "paskalwlan\tpass1\nAndroidAP\tpass2\n"

    # Prázdné heslo při dalším uložení zachová stávající; smazání SSID vyčistí i heslo
    r_upd2 = tc.put(
        "/api/settings",
        headers={"X-POS-PIN": "1234"},
        json={
            "wisp_ap_1_ssid": "paskalwlan",
            "wisp_ap_1_psk": "",
            "wisp_ap_2_ssid": "",
            "wisp_ap_2_psk": "",
        },
    )
    assert r_upd2.status_code == 200
    r_ok2 = tc.get("/api/router/wisp-list", headers={"Authorization": "Bearer tok-secret-123"})
    assert r_ok2.text == "paskalwlan\tpass1\n"


def test_pin_protect_reports(tmp_path: Path):
    db = Database(db_path=tmp_path / "pokladna_rep_pin.db", backup_dir=tmp_path / "backups")
    app = create_app(db=db, start_eet_worker=False)
    tc = TestClient(app)

    # Výchozí stav: uzávěrky nejsou chráněné PINem
    assert tc.get("/api/reports/summary?mode=today").status_code == 200
    assert tc.get("/api/reports/z").status_code == 200

    # Vytvoříme prodej a Z-uzávěrku pro test detailu/reprintu
    r_sale = tc.post(
        "/api/receipts",
        json={"items": [{"category_id": 1, "quantity": 1, "unit_price_kc": 100}], "payment_method": "cash"},
    )
    assert r_sale.status_code == 200
    z = tc.post("/api/reports/z").json()

    # Zapneme ochranu uzávěrek PINem přes nastavení
    upd = tc.put(
        "/api/settings",
        headers={"X-POS-PIN": "1234"},
        json={"pin_protect_zreport": True},
    )
    assert upd.status_code == 200
    assert upd.json()["settings"]["pin_protect_zreport"] is True

    # Bez PINu musí endpointy uzávěrek vrátit 403 (včetně resetu PIN rate-limitu úspěšným voláním)
    assert tc.get("/api/reports/summary?mode=today").status_code == 403
    assert tc.post("/api/reports/x/print?mode=today").status_code == 403
    assert tc.get("/api/reports/z").status_code == 403

    # Se správným PINem projdou (zároveň vynuluje čítač neúspěšných pokusů)
    hdr = {"X-POS-PIN": "1234"}
    assert tc.get("/api/reports/summary?mode=today", headers=hdr).status_code == 200
    assert tc.post("/api/reports/x/print?mode=today", headers=hdr).status_code == 200
    assert tc.get("/api/reports/z", headers=hdr).status_code == 200

    # Další endpointy Z-uzávěrky bez PINu -> 403, s PINem -> 200
    assert tc.get(f"/api/reports/z/{z['id']}").status_code == 403
    assert tc.post(f"/api/reports/z/{z['id']}/reprint").status_code == 403
    assert tc.post(f"/api/reports/z/{z['id']}/email", json={"recipient": "a@b.cz"}).status_code == 403
    assert tc.get(f"/api/reports/z/{z['id']}", headers=hdr).status_code == 200
    assert tc.post(f"/api/reports/z/{z['id']}/reprint", headers=hdr).status_code == 200




