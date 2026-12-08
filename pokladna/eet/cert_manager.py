"""Správa pokladních certifikátů EET 2.0 (.p12) a automatická obnova přes CAEET API JWT."""

from __future__ import annotations

import base64
import hashlib
import os
import shutil
import subprocess
import time
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import httpx
import jwt
from cryptography import x509
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.rsa import RSAPrivateKey
from cryptography.hazmat.primitives.serialization import pkcs12
from cryptography.x509.oid import NameOID

CAEET_API_URLS = {
    "playground": "https://ca.test.caeet.gov.cz/api",
    "zkus": "https://ca.zkus.caeet.gov.cz/api",
    "production": "https://ca.caeet.gov.cz/api",
}


def _b64url(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode("ascii")


@dataclass
class LoadedCertificate:
    private_key: RSAPrivateKey
    certificate: x509.Certificate
    additional_certs: list[x509.Certificate]
    eic: str
    serial_number: str
    not_valid_before_utc: datetime
    not_valid_after_utc: datetime
    cert_der_b64: str
    x5t_s256: str
    description: str = ""

    @property
    def days_remaining(self) -> int:
        now = datetime.now(timezone.utc)
        delta = self.not_valid_after_utc - now
        return int(delta.total_seconds() // 86400)

    @property
    def is_expired(self) -> bool:
        return datetime.now(timezone.utc) >= self.not_valid_after_utc

    def to_public_dict(self) -> dict[str, Any]:
        return {
            "eic": self.eic,
            "serial_number": self.serial_number,
            "not_valid_before_utc": self.not_valid_before_utc.isoformat(timespec="seconds"),
            "not_valid_after_utc": self.not_valid_after_utc.isoformat(timespec="seconds"),
            "days_remaining": self.days_remaining,
            "is_expired": self.is_expired,
            "description": self.description,
            "x5t_s256": self.x5t_s256,
        }


def _load_p12_via_openssl_legacy(p12_bytes: bytes, password: str) -> tuple[Any, Any, list[Any]]:
    """Fallback pro legacy 3DES-CBC .p12 na systémech s OpenSSL 3 bez výchozího legacy provideru."""
    pass_arg = f"pass:{password}"
    proc = subprocess.run(
        ["openssl", "pkcs12", "-legacy", "-nodes", "-passin", pass_arg],
        input=p12_bytes,
        capture_output=True,
        timeout=15,
        check=False,
    )
    if proc.returncode != 0:
        err = proc.stderr.decode("utf-8", errors="replace").strip()
        raise ValueError(f"Nelze otevřít PKCS#12 certifikát (ani v legacy režimu): {err}")

    pem_data = proc.stdout
    private_key = serialization.load_pem_private_key(pem_data, password=None)
    certs = x509.load_pem_x509_certificates(pem_data)
    if not certs:
        raise ValueError("Soubor .p12 neobsahuje žádný X.509 certifikát.")

    # Najdi koncový certifikát odpovídající privátnímu klíči
    pub_bytes = private_key.public_key().public_bytes(
        serialization.Encoding.DER, serialization.PublicFormat.SubjectPublicKeyInfo
    )
    leaf = None
    others: list[x509.Certificate] = []
    for c in certs:
        c_pub = c.public_key().public_bytes(
            serialization.Encoding.DER, serialization.PublicFormat.SubjectPublicKeyInfo
        )
        if c_pub == pub_bytes and leaf is None:
            leaf = c
        else:
            others.append(c)
    if leaf is None:
        leaf = certs[0]
        others = certs[1:]
    return private_key, leaf, others


def load_p12(p12_bytes: bytes, password: str) -> LoadedCertificate:
    """Načte PKCS#12 (.p12) pokladní certifikát EET 2.0 (včetně legacy 3DES-CBC)."""
    if not p12_bytes:
        raise ValueError("Soubor certifikátu je prázdný.")
    pwd_bytes = password.encode("utf-8") if password is not None else b""

    try:
        private_key, cert, additional = pkcs12.load_key_and_certificates(p12_bytes, pwd_bytes)
        additional_list = list(additional or [])
    except Exception as primary_exc:
        try:
            private_key, cert, additional_list = _load_p12_via_openssl_legacy(p12_bytes, password)
        except Exception:
            raise ValueError(f"Nepodařilo se načíst certifikát .p12 (zkontrolujte heslo): {primary_exc}") from primary_exc

    if private_key is None or cert is None:
        raise ValueError("Soubor .p12 musí obsahovat privátní klíč i certifikát.")
    if not isinstance(private_key, RSAPrivateKey):
        raise ValueError("Pokladní certifikát EET 2.0 musí používat RSA klíč.")

    cn_attrs = cert.subject.get_attributes_for_oid(NameOID.COMMON_NAME)
    eic = str(cn_attrs[0].value).strip() if cn_attrs else ""

    # OID 2.5.4.13 = description (v EET 2.0 certifikátech)
    desc_attrs = cert.subject.get_attributes_for_oid(x509.ObjectIdentifier("2.5.4.13"))
    if not desc_attrs:
        desc_attrs = cert.subject.get_attributes_for_oid(NameOID.ORGANIZATIONAL_UNIT_NAME)
    description = str(desc_attrs[0].value).strip() if desc_attrs else ""

    der_bytes = cert.public_bytes(serialization.Encoding.DER)
    cert_der_b64 = base64.b64encode(der_bytes).decode("ascii")
    x5t_s256 = _b64url(hashlib.sha256(der_bytes).digest())

    not_before = cert.not_valid_before_utc
    not_after = cert.not_valid_after_utc

    return LoadedCertificate(
        private_key=private_key,
        certificate=cert,
        additional_certs=additional_list,
        eic=eic,
        serial_number=str(cert.serial_number),
        not_valid_before_utc=not_before,
        not_valid_after_utc=not_after,
        cert_der_b64=cert_der_b64,
        x5t_s256=x5t_s256,
        description=description,
    )


def load_p12_file(path: str | Path, password: str) -> LoadedCertificate:
    p = Path(path)
    if not p.exists():
        raise FileNotFoundError(f"Soubor certifikátu neexistuje: {p}")
    return load_p12(p.read_bytes(), password)


def save_p12_secure(p12_bytes: bytes, target_path: Path, archive_dir: Path | None = None) -> Path:
    """Atomicky uloží .p12 soubor s právy 0600 a případně archivuje předchozí verzi."""
    target_path = Path(target_path)
    target_path.parent.mkdir(parents=True, exist_ok=True)
    try:
        os.chmod(target_path.parent, 0o700)
    except OSError:
        pass

    if target_path.exists() and archive_dir is not None:
        archive_dir = Path(archive_dir)
        archive_dir.mkdir(parents=True, exist_ok=True)
        stamp = datetime.now(timezone.utc).strftime("%Y%m%d_%H%M%S")
        arch_file = archive_dir / f"{target_path.stem}_{stamp}{target_path.suffix}"
        shutil.copy2(target_path, arch_file)
        try:
            os.chmod(arch_file, 0o600)
        except OSError:
            pass

    tmp_path = target_path.with_suffix(target_path.suffix + ".tmp")
    tmp_path.write_bytes(p12_bytes)
    try:
        os.chmod(tmp_path, 0o600)
    except OSError:
        pass
    os.replace(tmp_path, target_path)
    return target_path


class CaeetRenewalClient:
    """Klient pro automatickou obnovu pokladního certifikátu přes CAEET API JWT (OpenAPI 3.1)."""

    def __init__(self, env: str = "production", base_url: str | None = None, timeout_sec: float = 15.0) -> None:
        self.base_url = (base_url or CAEET_API_URLS.get(env, CAEET_API_URLS["production"])).rstrip("/")
        self.timeout_sec = timeout_sec

    @staticmethod
    def build_jwt(cert: LoadedCertificate, ttl_seconds: int = 240) -> str:
        """Vytvoří RS256 JWT dle specifikace caeetapi_jwt.yml (exp - iat <= 300 s, header x5t#S256)."""
        now = int(time.time())
        ttl = max(30, min(ttl_seconds, 290))
        headers = {
            "alg": "RS256",
            "typ": "JWT",
            "x5t#S256": cert.x5t_s256,
        }
        payload = {
            "iat": now,
            "exp": now + ttl,
        }
        return jwt.encode(payload, cert.private_key, algorithm="RS256", headers=headers)

    def _headers(self, cert: LoadedCertificate) -> dict[str, str]:
        return {
            "Authorization": f"Bearer {self.build_jwt(cert)}",
            "Accept": "application/json",
        }

    def renew_certificate(
        self,
        current_cert: LoadedCertificate,
        max_wait_seconds: int = 90,
        http_client: httpx.Client | None = None,
    ) -> dict[str, Any]:
        """Provede kompletní 4krokovou obnovu certifikátu (včetně navázání na nedokončenou žádost).

        Pozor: ack-download se volá až po ověření, že nový .p12 jde otevřít vráceným heslem.
        Vrací dict: {"req_id", "p12_bytes", "password", "loaded_cert", "certificate_meta", "ack_done"}.
        """
        if current_cert.is_expired:
            raise ValueError("Současný certifikát již expiroval; automatická obnova není možná, obnovte jej ručně v DIS+.")

        own_client = http_client is None
        client = http_client or httpx.Client(timeout=self.timeout_sec, verify=True)
        try:
            # 1. Zkontroluj nedokončené žádosti, abychom nevytvářeli duplikáty
            req_id: str | None = None
            nf_resp = client.get(f"{self.base_url}/request/not-finished", headers=self._headers(current_cert))
            if nf_resp.status_code == 200:
                nf_data = nf_resp.json()
                items = nf_data.get("data") or []
                if items:
                    req_id = str(items[0])

            # 2. Pokud neexistuje rozpracovaná žádost, založ novou
            if not req_id:
                r_resp = client.post(f"{self.base_url}/request/renew", headers=self._headers(current_cert))
                if r_resp.status_code != 201:
                    raise RuntimeError(f"POST /request/renew selhalo (HTTP {r_resp.status_code}): {r_resp.text[:300]}")
                req_id = str(r_resp.json()["reqId"])

            # 3. Polling stavu žádosti
            deadline = time.monotonic() + max_wait_seconds
            state = "INPROCESS"
            while True:
                st_resp = client.get(f"{self.base_url}/request/{req_id}/status", headers=self._headers(current_cert))
                if st_resp.status_code != 200:
                    raise RuntimeError(f"GET /request/{req_id}/status selhalo (HTTP {st_resp.status_code}): {st_resp.text[:300]}")
                st_data = st_resp.json()
                state = str(st_data.get("state", ""))
                if state in ("ISSUED", "DELIVERING"):
                    break
                if state == "REJECTED":
                    reason = st_data.get("rejectedReason") or "Žádost byla zamítnuta CA EET."
                    raise RuntimeError(f"Žádost o obnovu certifikátu zamítnuta: {reason}")
                if state == "FINISHED":
                    raise RuntimeError(f"Žádost {req_id} je již ukončena (FINISHED) bez dostupného certifikátu.")
                if time.monotonic() >= deadline:
                    raise TimeoutError(f"CA EET nevydala certifikát do {max_wait_seconds} s (stav: {state}).")
                poll_sec = int(st_data.get("pollAfterSeconds") or st_resp.headers.get("Retry-After") or 2)
                time.sleep(max(1, min(poll_sec, 10)))

            # 4. Stažení PKCS#12 a hesla
            dl_resp = client.post(f"{self.base_url}/request/{req_id}/claim-download", headers=self._headers(current_cert))
            if dl_resp.status_code != 200:
                raise RuntimeError(
                    f"POST /request/{req_id}/claim-download selhalo (HTTP {dl_resp.status_code}): {dl_resp.text[:300]}"
                )
            dl_data = dl_resp.json()
            p12_b64 = dl_data["pkcs12"]
            new_password = str(dl_data["password"])
            p12_bytes = base64.b64decode(p12_b64)

            # Ověření, že stažený .p12 je validní a lze ho otevřít
            new_loaded = load_p12(p12_bytes, new_password)

            return {
                "req_id": req_id,
                "p12_bytes": p12_bytes,
                "password": new_password,
                "loaded_cert": new_loaded,
                "certificate_meta": dl_data.get("certificate") or {},
            }
        finally:
            if own_client:
                client.close()

    def ack_download(
        self,
        current_cert: LoadedCertificate,
        req_id: str,
        http_client: httpx.Client | None = None,
    ) -> bool:
        """Potvrdí CA EET úspěšné uložení nového certifikátu (server poté smaže dočasný .p12)."""
        own_client = http_client is None
        client = http_client or httpx.Client(timeout=self.timeout_sec, verify=True)
        try:
            resp = client.post(f"{self.base_url}/request/{req_id}/ack-download", headers=self._headers(current_cert))
            return resp.status_code == 204
        finally:
            if own_client:
                client.close()
