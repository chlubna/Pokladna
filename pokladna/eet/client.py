"""SOAP v4.1 klient pro EET 2.0 s WS-Security (XML-DSig RSA-SHA256 + Exclusive C14N)."""

from __future__ import annotations

import base64
import hashlib
import re
import uuid
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any

import httpx
from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.asymmetric import padding
from lxml import etree

from ..config import LOCAL_TZ
from .cert_manager import LoadedCertificate

EET_ENDPOINTS = {
    "playground": "https://pg.trzbyeet.gov.cz/eet/services/EETServiceSOAP/v4",
    "production": "https://trzbyeet.gov.cz/eet/services/EETServiceSOAP/v4",
}

SOAP_ACTION = "http://fs.gov.cz/eet/OdeslaniTrzby"

NS_SOAP = "http://schemas.xmlsoap.org/soap/envelope/"
NS_EET = "http://fs.gov.cz/eet/schema/v4"
NS_WSSE = "http://docs.oasis-open.org/wss/2004/01/oasis-200401-wss-wssecurity-secext-1.0.xsd"
NS_WSU = "http://docs.oasis-open.org/wss/2004/01/oasis-200401-wss-wssecurity-utility-1.0.xsd"
NS_DS = "http://www.w3.org/2000/09/xmldsig#"
NS_EC = "http://www.w3.org/2001/10/xml-exc-c14n#"

TOKEN_ENC = "http://docs.oasis-open.org/wss/2004/01/oasis-200401-wss-soap-message-security-1.0#Base64Binary"
TOKEN_VAL = "http://docs.oasis-open.org/wss/2004/01/oasis-200401-wss-x509-token-profile-1.0#X509v3"

_ALLOWED_STR_RE = re.compile(r"[^0-9a-zA-Z\.,:;/#\-_ ]+")


def halere_to_eet_amount(halere: int) -> str:
    """Převede haléře na částku dle XSD CastkaType (např. 12500 -> '125.00', -50 -> '-0.50', 0 -> '0.00')."""
    if halere == 0:
        return "0.00"
    sign = "-" if halere < 0 else ""
    abs_h = abs(int(halere))
    kc = abs_h // 100
    rem = abs_h % 100
    return f"{sign}{kc}.{rem:02d}"


def format_eet_datetime(dt: datetime | str | None = None) -> str:
    """Formátuje datum a čas dle ISO 8601 s lokální časovou zónou (+01:00 / +02:00)."""
    if dt is None:
        parsed = datetime.now(LOCAL_TZ)
    elif isinstance(dt, str):
        parsed = datetime.fromisoformat(dt).astimezone(LOCAL_TZ)
    else:
        parsed = dt.astimezone(LOCAL_TZ)
    return parsed.isoformat(timespec="seconds")


def sanitize_eet_code(value: str, max_len: int) -> str:
    cleaned = _ALLOWED_STR_RE.sub("", str(value or "").strip())
    return (cleaned or "1")[:max_len]


@dataclass
class EetResponse:
    ok: bool
    retryable: bool
    pok: str | None = None
    uuid_zpravy: str | None = None
    dat_prij: str | None = None
    dat_odmit: str | None = None
    error_code: int | None = None
    error_message: str | None = None
    is_test: bool = False
    warnings: list[dict[str, Any]] = field(default_factory=list)
    http_status: int | None = None
    transaction_id: str | None = None
    raw_response_xml: str | None = None

    def to_dict(self) -> dict[str, Any]:
        return {
            "ok": self.ok,
            "retryable": self.retryable,
            "pok": self.pok,
            "uuid_zpravy": self.uuid_zpravy,
            "dat_prij": self.dat_prij,
            "dat_odmit": self.dat_odmit,
            "error_code": self.error_code,
            "error_message": self.error_message,
            "is_test": self.is_test,
            "warnings": self.warnings,
            "http_status": self.http_status,
            "transaction_id": self.transaction_id,
        }


def build_and_sign_soap(
    cert: LoadedCertificate,
    *,
    eic_popl: str,
    id_jednotky: int | str,
    id_pokl: str,
    porad_cis: str,
    dat_trzby: datetime | str,
    celk_trzba_halere: int,
    prvni_zaslani: bool = True,
    overeni: bool = False,
    uuid_zpravy: str | None = None,
    dat_odesl: datetime | str | None = None,
) -> tuple[bytes, str]:
    """Sestaví a elektronicky podepíše SOAP v4.1 zprávu pro EET 2.0 (WS-Security + RSA-SHA256)."""
    msg_uuid = uuid_zpravy or str(uuid.uuid4())
    body_id = f"id-{uuid.uuid4().hex}"
    cert_id = f"X509-{uuid.uuid4().hex}"
    sig_id = f"SIG-{uuid.uuid4().hex}"
    ki_id = f"KI-{uuid.uuid4().hex}"
    str_id = f"STR-{uuid.uuid4().hex}"

    # 1. Envelope + Header + Body
    envelope = etree.Element(
        f"{{{NS_SOAP}}}Envelope",
        nsmap={"soapenv": NS_SOAP, "v4": NS_EET},
    )
    header = etree.SubElement(envelope, f"{{{NS_SOAP}}}Header")
    body = etree.SubElement(
        envelope,
        f"{{{NS_SOAP}}}Body",
        nsmap={"wsu": NS_WSU},
    )
    body.set(f"{{{NS_WSU}}}Id", body_id)

    trzba = etree.SubElement(body, f"{{{NS_EET}}}Trzba")
    hlavicka = etree.SubElement(trzba, f"{{{NS_EET}}}Hlavicka")
    hlavicka.set("uuid_zpravy", msg_uuid)
    hlavicka.set("dat_odesl", format_eet_datetime(dat_odesl))
    hlavicka.set("prvni_zaslani", "true" if prvni_zaslani else "false")
    if overeni:
        hlavicka.set("overeni", "true")

    data = etree.SubElement(trzba, f"{{{NS_EET}}}Data")
    data.set("eic_popl", str(eic_popl).strip().upper())
    data.set("id_jednotky", str(int(id_jednotky)))
    data.set("id_pokl", sanitize_eet_code(id_pokl, 20))
    data.set("porad_cis", sanitize_eet_code(porad_cis, 25))
    data.set("dat_trzby", format_eet_datetime(dat_trzby))
    data.set("celk_trzba", halere_to_eet_amount(celk_trzba_halere))

    # 2. Exclusive C14N a SHA-256 digest nad <soapenv:Body>
    body_c14n = etree.tostring(body, method="c14n", exclusive=True)
    digest_b64 = base64.b64encode(hashlib.sha256(body_c14n).digest()).decode("ascii")

    # 3. WS-Security hlavička
    security = etree.SubElement(
        header,
        f"{{{NS_WSSE}}}Security",
        nsmap={"wsse": NS_WSSE, "wsu": NS_WSU},
    )
    security.set(f"{{{NS_SOAP}}}mustUnderstand", "1")

    bst = etree.SubElement(security, f"{{{NS_WSSE}}}BinarySecurityToken")
    bst.set("EncodingType", TOKEN_ENC)
    bst.set("ValueType", TOKEN_VAL)
    bst.set(f"{{{NS_WSU}}}Id", cert_id)
    bst.text = cert.cert_der_b64

    signature = etree.SubElement(security, f"{{{NS_DS}}}Signature", nsmap={"ds": NS_DS})
    signature.set("Id", sig_id)

    signed_info = etree.SubElement(signature, f"{{{NS_DS}}}SignedInfo")
    c14n_method = etree.SubElement(signed_info, f"{{{NS_DS}}}CanonicalizationMethod")
    c14n_method.set("Algorithm", NS_EC)

    sig_method = etree.SubElement(signed_info, f"{{{NS_DS}}}SignatureMethod")
    sig_method.set("Algorithm", "http://www.w3.org/2001/04/xmldsig-more#rsa-sha256")

    reference = etree.SubElement(signed_info, f"{{{NS_DS}}}Reference")
    reference.set("URI", f"#{body_id}")
    transforms = etree.SubElement(reference, f"{{{NS_DS}}}Transforms")
    transform = etree.SubElement(transforms, f"{{{NS_DS}}}Transform")
    transform.set("Algorithm", NS_EC)

    digest_method = etree.SubElement(reference, f"{{{NS_DS}}}DigestMethod")
    digest_method.set("Algorithm", "http://www.w3.org/2001/04/xmlenc#sha256")
    digest_val = etree.SubElement(reference, f"{{{NS_DS}}}DigestValue")
    digest_val.text = digest_b64

    # 4. Exclusive C14N nad <ds:SignedInfo> a RSA-SHA256 podpis
    signed_info_c14n = etree.tostring(signed_info, method="c14n", exclusive=True)
    raw_sig = cert.private_key.sign(signed_info_c14n, padding.PKCS1v15(), hashes.SHA256())
    sig_val = etree.SubElement(signature, f"{{{NS_DS}}}SignatureValue")
    sig_val.text = base64.b64encode(raw_sig).decode("ascii")

    key_info = etree.SubElement(signature, f"{{{NS_DS}}}KeyInfo")
    key_info.set("Id", ki_id)
    str_el = etree.SubElement(key_info, f"{{{NS_WSSE}}}SecurityTokenReference")
    str_el.set(f"{{{NS_WSU}}}Id", str_id)
    ref_el = etree.SubElement(str_el, f"{{{NS_WSSE}}}Reference")
    ref_el.set("URI", f"#{cert_id}")
    ref_el.set("ValueType", TOKEN_VAL)

    xml_bytes = etree.tostring(envelope, xml_declaration=True, encoding="UTF-8")
    return xml_bytes, msg_uuid


def parse_eet_response(
    xml_bytes: bytes,
    *,
    http_status: int,
    transaction_id: str | None = None,
    overeni: bool = False,
) -> EetResponse:
    raw_text = xml_bytes.decode("utf-8", errors="replace")
    try:
        root = etree.fromstring(xml_bytes)
    except Exception as exc:
        return EetResponse(
            ok=False,
            retryable=http_status >= 500 or http_status == 429,
            error_message=f"Neplatná XML odpověď ze serveru EET (HTTP {http_status}): {exc}",
            http_status=http_status,
            transaction_id=transaction_id,
            raw_response_xml=raw_text[:4000],
        )

    odpoved = root.find(f".//{{{NS_EET}}}Odpoved")
    if odpoved is None:
        fault = root.find(".//{http://schemas.xmlsoap.org/soap/envelope/}Fault")
        fault_str = ""
        if fault is not None:
            fs = fault.find("faultstring")
            fault_str = (fs.text or "").strip() if fs is not None else "SOAP Fault"
        return EetResponse(
            ok=False,
            retryable=http_status >= 500 or http_status == 429,
            error_message=fault_str or f"Odpověď neobsahuje element Odpoved (HTTP {http_status}).",
            http_status=http_status,
            transaction_id=transaction_id,
            raw_response_xml=raw_text[:4000],
        )

    hlavicka = odpoved.find(f"{{{NS_EET}}}Hlavicka")
    uuid_zpravy = hlavicka.get("uuid_zpravy") if hlavicka is not None else None
    dat_prij = hlavicka.get("dat_prij") if hlavicka is not None else None
    dat_odmit = hlavicka.get("dat_odmit") if hlavicka is not None else None

    warnings: list[dict[str, Any]] = []
    for w in odpoved.findall(f"{{{NS_EET}}}Varovani"):
        warnings.append(
            {
                "code": int(w.get("kod_varov") or 0),
                "message": (w.text or "").strip(),
            }
        )

    potvrzeni = odpoved.find(f"{{{NS_EET}}}Potvrzeni")
    if potvrzeni is not None:
        return EetResponse(
            ok=True,
            retryable=False,
            pok=potvrzeni.get("pok"),
            uuid_zpravy=uuid_zpravy,
            dat_prij=dat_prij,
            is_test=(potvrzeni.get("test") in ("true", "1")),
            warnings=warnings,
            http_status=http_status,
            transaction_id=transaction_id,
            raw_response_xml=raw_text[:4000],
        )

    chyba = odpoved.find(f"{{{NS_EET}}}Chyba")
    if chyba is not None:
        kod = int(chyba.get("kod") or -999)
        msg = (chyba.text or "").strip()
        is_test = chyba.get("test") in ("true", "1")
        if overeni and kod == 0:
            return EetResponse(
                ok=True,
                retryable=False,
                uuid_zpravy=uuid_zpravy,
                dat_odmit=dat_odmit,
                error_code=0,
                error_message=msg,
                is_test=is_test,
                warnings=warnings,
                http_status=http_status,
                transaction_id=transaction_id,
                raw_response_xml=raw_text[:4000],
            )
        # Kódy -1 (dočasná technická chyba) a 8 (technická chyba nebo chyba dat) jsou opakovatelné
        retryable = kod in (-1, 8)
        return EetResponse(
            ok=False,
            retryable=retryable,
            uuid_zpravy=uuid_zpravy,
            dat_odmit=dat_odmit,
            error_code=kod,
            error_message=f"EET chyba {kod}: {msg}",
            is_test=is_test,
            warnings=warnings,
            http_status=http_status,
            transaction_id=transaction_id,
            raw_response_xml=raw_text[:4000],
        )

    return EetResponse(
        ok=False,
        retryable=True,
        uuid_zpravy=uuid_zpravy,
        error_message="Odpověď EET neobsahuje ani Potvrzeni, ani Chyba.",
        http_status=http_status,
        transaction_id=transaction_id,
        raw_response_xml=raw_text[:4000],
    )


class EetClient:
    """HTTPS/SOAP 1.1 klient pro EET 2.0 (Playground i Produkce)."""

    def __init__(self, env: str = "playground", timeout_sec: float = 5.0, endpoint_url: str | None = None) -> None:
        self.env = env if env in EET_ENDPOINTS else "playground"
        self.endpoint_url = endpoint_url or EET_ENDPOINTS[self.env]
        self.timeout_sec = timeout_sec

    def send_sale(
        self,
        cert: LoadedCertificate,
        *,
        eic_popl: str,
        id_jednotky: int | str,
        id_pokl: str,
        porad_cis: str,
        dat_trzby: datetime | str,
        celk_trzba_halere: int,
        prvni_zaslani: bool = True,
        overeni: bool = False,
        http_client: httpx.Client | None = None,
    ) -> EetResponse:
        xml_bytes, msg_uuid = build_and_sign_soap(
            cert,
            eic_popl=eic_popl,
            id_jednotky=id_jednotky,
            id_pokl=id_pokl,
            porad_cis=porad_cis,
            dat_trzby=dat_trzby,
            celk_trzba_halere=celk_trzba_halere,
            prvni_zaslani=prvni_zaslani,
            overeni=overeni,
        )
        headers = {
            "Content-Type": "text/xml; charset=utf-8",
            "SOAPAction": SOAP_ACTION,
        }
        own_client = http_client is None
        client = http_client or httpx.Client(timeout=self.timeout_sec, verify=True, http2=False)
        try:
            resp = client.post(self.endpoint_url, content=xml_bytes, headers=headers)
            tx_id = resp.headers.get("X-Global-Transaction-Id") or resp.headers.get("X-Global-Transaction-ID")
            parsed = parse_eet_response(
                resp.content,
                http_status=resp.status_code,
                transaction_id=tx_id,
                overeni=overeni,
            )
            if not parsed.uuid_zpravy:
                parsed.uuid_zpravy = msg_uuid
            return parsed
        except (httpx.TimeoutException, httpx.TransportError) as exc:
            return EetResponse(
                ok=False,
                retryable=True,
                uuid_zpravy=msg_uuid,
                error_message=f"Síťová chyba při komunikaci s EET: {exc}",
            )
        finally:
            if own_client:
                client.close()
