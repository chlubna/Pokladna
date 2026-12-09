"""Unit a integrační testy pro EET 2.0 (SOAP v4.1, frontování, notifikace a CAEET obnova)."""

from __future__ import annotations

import base64
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import patch

import httpx
from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import rsa
from cryptography.hazmat.primitives.serialization import pkcs12
from cryptography.x509.oid import NameOID
from fastapi.testclient import TestClient

from pokladna.db import Database
from pokladna.eet.cert_manager import CaeetRenewalClient, load_p12
from pokladna.eet.client import build_and_sign_soap, halere_to_eet_amount, parse_eet_response
from pokladna.eet.service import EetService, _alert_recipients
from pokladna.main import create_app


def _make_test_p12(eic: str = "CZ00000019", days_valid: int = 366, password: str = "Test1234") -> bytes:
    key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    now = datetime.now(timezone.utc)
    subject = x509.Name(
        [
            x509.NameAttribute(NameOID.COUNTRY_NAME, "CZ"),
            x509.NameAttribute(NameOID.COMMON_NAME, eic),
        ]
    )
    cert = (
        x509.CertificateBuilder()
        .subject_name(subject)
        .issuer_name(subject)
        .public_key(key.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(now - timedelta(days=1))
        .not_valid_after(now + timedelta(days=days_valid))
        .sign(key, hashes.SHA256())
    )
    return pkcs12.serialize_key_and_certificates(
        name=b"eet-test",
        key=key,
        cert=cert,
        cas=None,
        encryption_algorithm=serialization.BestAvailableEncryption(password.encode("utf-8")),
    )


def test_halere_to_eet_amount() -> None:
    assert halere_to_eet_amount(0) == "0.00"
    assert halere_to_eet_amount(100) == "1.00"
    assert halere_to_eet_amount(12550) == "125.50"
    assert halere_to_eet_amount(-50) == "-0.50"
    assert halere_to_eet_amount(-12500) == "-125.00"


def test_build_soap_and_parse_responses() -> None:
    p12 = _make_test_p12()
    loaded = load_p12(p12, "Test1234")
    assert loaded.eic == "CZ00000019"

    xml_bytes, msg_uuid = build_and_sign_soap(
        loaded,
        eic_popl="CZ00000019",
        id_jednotky=11,
        id_pokl="POKLADNA-1",
        porad_cis="202612-000001",
        dat_trzby="2026-12-08T10:00:00+01:00",
        celk_trzba_halere=25000,
        prvni_zaslani=True,
    )
    assert b"BinarySecurityToken" in xml_bytes
    assert b"SignatureValue" in xml_bytes
    assert b'celk_trzba="250.00"' in xml_bytes
    assert msg_uuid.encode("ascii") in xml_bytes

    ok_xml = b"""<?xml version="1.0" encoding="UTF-8"?>
    <soapenv:Envelope xmlns:soapenv="http://schemas.xmlsoap.org/soap/envelope/">
      <soapenv:Body>
        <Odpoved xmlns="http://fs.gov.cz/eet/schema/v4">
          <Hlavicka uuid_zpravy="123e4567-e89b-42d3-a456-426655440000" dat_prij="2026-12-08T10:00:01+01:00"/>
          <Potvrzeni pok="987a6be5-6af5-44f3-b4fc-987654321000-ff" test="true"/>
        </Odpoved>
      </soapenv:Body>
    </soapenv:Envelope>"""
    parsed = parse_eet_response(ok_xml, http_status=200, transaction_id="tx-1")
    assert parsed.ok is True
    assert parsed.pok == "987a6be5-6af5-44f3-b4fc-987654321000-ff"
    assert parsed.is_test is True

    temp_err_xml = b"""<?xml version="1.0" encoding="UTF-8"?>
    <soapenv:Envelope xmlns:soapenv="http://schemas.xmlsoap.org/soap/envelope/">
      <soapenv:Body>
        <Odpoved xmlns="http://fs.gov.cz/eet/schema/v4">
          <Hlavicka dat_odmit="2026-12-08T10:00:01+01:00"/>
          <Chyba kod="-1">Docasna technicka chyba</Chyba>
        </Odpoved>
      </soapenv:Body>
    </soapenv:Envelope>"""
    err = parse_eet_response(temp_err_xml, http_status=200)
    assert err.ok is False
    assert err.retryable is True


def test_offline_queue_retry_and_screensaver_alerts(tmp_path: Path) -> None:
    db = Database(db_path=tmp_path / "pos.db", backup_dir=tmp_path / "bkp")
    p12_bytes = _make_test_p12(days_valid=26)

    calls = {"count": 0, "prvni_values": []}

    def handler(request: httpx.Request) -> httpx.Response:
        calls["count"] += 1
        body_text = request.content.decode("utf-8")
        calls["prvni_values"].append('prvni_zaslani="true"' in body_text)
        if calls["count"] == 1:
            raise httpx.ConnectError("Simulated network outage")
        xml = b"""<?xml version="1.0" encoding="UTF-8"?>
        <soapenv:Envelope xmlns:soapenv="http://schemas.xmlsoap.org/soap/envelope/">
          <soapenv:Body>
            <Odpoved xmlns="http://fs.gov.cz/eet/schema/v4">
              <Hlavicka dat_prij="2026-12-08T10:05:00+01:00"/>
              <Potvrzeni pok="11111111-2222-4333-8444-555555555555-ff" test="true"/>
            </Odpoved>
          </soapenv:Body>
        </soapenv:Envelope>"""
        return httpx.Response(200, content=xml, headers={"X-Global-Transaction-Id": "tx-ok"})

    mock_http = httpx.Client(transport=httpx.MockTransport(handler))
    svc = EetService(db, eet_dir=tmp_path / "eet", http_client=mock_http)
    svc.upload_certificate("test.p12", p12_bytes, "Test1234")
    db.set_setting("eet_enabled", "1")
    db.set_setting("eet_env", "playground")
    db.set_setting("report_email_1", "majitel@example.cz")
    db.set_setting("report_email_2", "ucetni@example.cz")
    db.set_setting("smtp_host", "smtp.example.cz")

    # Ověř příjemce alertů: první kontakt + chlubna@gmail.com, bez účetní!
    assert _alert_recipients(db.get_all_settings()) == ["majitel@example.cz", "chlubna@gmail.com"]

    # Prodej se zařadí do fronty
    receipt, created = db.create_sale_receipt(
        items_input=[{"category_id": 1, "quantity": 1, "unit_price_kc": 150}],
        payment_method="cash",
    )
    assert created is True
    assert receipt["eet"]["status"] == "PENDING"

    # 1. pokus při výpadku sítě -> zůstane PENDING (retry)
    r1 = svc.process_queue_once()
    assert r1["retried"] == 1
    assert calls["prvni_values"] == [True]

    # Posuň created_at_utc do minulosti o 25 hodin -> musí se zobrazit alert na spořiči (>6h) i poslat e-mail (>24h)
    old_utc = (datetime.now(timezone.utc) - timedelta(hours=25)).isoformat(timespec="seconds")
    now_utc = datetime.now(timezone.utc).isoformat(timespec="seconds")
    with db.transaction() as conn:
        conn.execute(
            "UPDATE eet_submissions SET created_at_utc = ?, next_retry_at_utc = ? WHERE receipt_id = ?",
            (old_utc, now_utc, receipt["id"]),
        )

    st = svc.get_status_summary()
    kinds = {a["kind"] for a in st["screensaver_alerts"]}
    assert "queue" in kinds
    assert "cert_expiring" in kinds
    cert_alert = next(a for a in st["screensaver_alerts"] if a["kind"] == "cert_expiring")
    assert "automaticky obnoven" in cert_alert["blue"]

    with patch("pokladna.eet.service.send_email_smtp") as mock_mail:
        maint = svc.check_alerts_and_maintenance()
        assert maint["queue_email_sent"] is True
        mock_mail.assert_called_once()
        _, kwargs = mock_mail.call_args
        assert kwargs["recipients_override"] == ["majitel@example.cz", "chlubna@gmail.com"]

    # 2. pokus po obnovení sítě -> úspěšně odešle s prvni_zaslani="false" a uloží POK
    r2 = svc.process_queue_once()
    assert r2["sent"] == 1
    assert calls["prvni_values"] == [True, False]
    updated = db.get_receipt(receipt["id"])
    assert updated["eet"]["status"] == "SENT"
    assert updated["eet"]["pok"] == "11111111-2222-4333-8444-555555555555-ff"


def test_caeet_auto_renewal_flow(tmp_path: Path) -> None:
    db = Database(db_path=tmp_path / "pos.db", backup_dir=tmp_path / "bkp")
    old_p12 = _make_test_p12(days_valid=15, password="OldPass1")
    new_p12 = _make_test_p12(days_valid=366, password="NewPass2")
    req_id = "3fa85f64-5717-4562-b3fc-2c963f66afa6"
    steps: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        assert request.headers.get("Authorization", "").startswith("Bearer ")
        path = request.url.path
        steps.append(f"{request.method} {path}")
        if path.endswith("/request/not-finished"):
            return httpx.Response(200, json={"count": 0, "data": []})
        if path.endswith("/request/renew"):
            return httpx.Response(201, json={"reqId": req_id})
        if path.endswith(f"/request/{req_id}/status"):
            return httpx.Response(200, json={"reqId": req_id, "state": "ISSUED"})
        if path.endswith(f"/request/{req_id}/claim-download"):
            return httpx.Response(
                200,
                json={
                    "pkcs12": base64.b64encode(new_p12).decode("ascii"),
                    "password": "NewPass2",
                    "certificate": {
                        "sn": "123456",
                        "validFrom": "2026-12-08 00:00:00+00:00",
                        "validTo": "2027-12-09 00:00:00+00:00",
                        "state": "VALID",
                    },
                },
            )
        if path.endswith(f"/request/{req_id}/ack-download"):
            return httpx.Response(204)
        return httpx.Response(404)

    mock_http = httpx.Client(transport=httpx.MockTransport(handler))
    svc = EetService(db, eet_dir=tmp_path / "eet", http_client=mock_http)
    svc.upload_certificate("shop.p12", old_p12, "OldPass1")
    db.set_setting("eet_enabled", "1")

    res = svc.renew_certificate_now(force=False)
    assert res["renewed"] is True
    assert res["ack_ok"] is True
    assert res["cert"]["days_remaining"] >= 364
    assert any(s.endswith("/ack-download") for s in steps)

    # Starý certifikát byl archivován a nový je aktivní s novým heslem
    archive_files = list((tmp_path / "eet" / "archive").glob("*.p12"))
    assert len(archive_files) == 1
    reloaded = svc.load_active_cert()
    assert reloaded.days_remaining >= 364


def test_api_eet_endpoints(tmp_path: Path) -> None:
    db = Database(db_path=tmp_path / "pos.db", backup_dir=tmp_path / "bkp")
    svc = EetService(db, eet_dir=tmp_path / "eet")
    app = create_app(db=db, eet_service=svc, start_eet_worker=False)
    client = TestClient(app)

    p12 = _make_test_p12(days_valid=200, password="Pass1234")
    resp = client.post(
        "/api/eet/cert/upload",
        headers={"X-POS-PIN": "1234"},
        files={"file": ("my_eet.p12", p12, "application/x-pkcs12")},
        data={"password": "Pass1234"},
    )
    assert resp.status_code == 200, resp.text
    assert resp.json()["cert"]["eic"] == "CZ00000019"

    st = client.get("/api/eet/status")
    assert st.status_code == 200
    assert st.json()["cert"]["eic"] == "CZ00000019"

    # Ověř in-memory cache certifikátu (opakované načtení nevolá znovu load_p12_file)
    with patch("pokladna.eet.service.load_p12_file", wraps=svc.load_active_cert) as spy_load:
        c1 = svc.load_active_cert()
        c2 = svc.load_active_cert()
        assert c1 is c2
        assert spy_load.call_count == 0
