"""Eigene kleine Zertifizierungsstelle für die Anmeldung per Client-Zertifikat."""

import datetime as dt
import os
import secrets
import time

from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.hazmat.primitives.serialization import pkcs12
from cryptography.x509.oid import ExtendedKeyUsageOID, NameOID

from . import config, db

CLIENT_DAYS = 2 * 365
CA_DAYS = 20 * 365


def _name(cn: str) -> x509.Name:
    return x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, cn)])


def _builder(subject: str, issuer: str, public_key, serial: int, days: int) -> x509.CertificateBuilder:
    now = dt.datetime.now(dt.UTC)
    return (
        x509.CertificateBuilder()
        .subject_name(_name(subject))
        .issuer_name(_name(issuer))
        .public_key(public_key)
        .serial_number(serial)
        .not_valid_before(now - dt.timedelta(minutes=5))
        .not_valid_after(now + dt.timedelta(days=days))
    )


CA_CN = "Privatradio Geräte-CA"


def ensure_ca() -> None:
    key_file, cert_file = config.CA_DIR / "ca.key", config.CA_DIR / "ca.crt"
    if not cert_file.exists():
        config.CA_DIR.mkdir(mode=0o700, exist_ok=True)
        key = ec.generate_private_key(ec.SECP256R1())
        cert = (
            _builder(CA_CN, CA_CN, key.public_key(), x509.random_serial_number(), CA_DAYS)
            .add_extension(x509.BasicConstraints(ca=True, path_length=0), critical=True)
            .add_extension(
                x509.KeyUsage(
                    digital_signature=False, content_commitment=False, key_encipherment=False,
                    data_encipherment=False, key_agreement=False, key_cert_sign=True, crl_sign=True,
                    encipher_only=False, decipher_only=False,
                ),
                critical=True,
            )
            .add_extension(x509.SubjectKeyIdentifier.from_public_key(key.public_key()), critical=False)
            .sign(key, hashes.SHA256())
        )  # fmt: skip
        fd = os.open(key_file, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        with os.fdopen(fd, "wb") as f:
            f.write(
                key.private_bytes(
                    serialization.Encoding.PEM,
                    serialization.PrivateFormat.PKCS8,
                    serialization.NoEncryption(),
                )
            )
        cert_file.write_bytes(cert.public_bytes(serialization.Encoding.PEM))
    (config.CA_PUBLIC_DIR / "ca.crt").write_bytes(cert_file.read_bytes())


def issue(user_id: int, user_name: str, label: str) -> tuple[bytes, str]:
    """Stellt ein Geräte-Zertifikat aus. Liefert die .p12-Datei und das zugehörige Import-Passwort."""
    ca_key = serialization.load_pem_private_key((config.CA_DIR / "ca.key").read_bytes(), None)
    ca = x509.load_pem_x509_certificate((config.CA_DIR / "ca.crt").read_bytes())
    key = ec.generate_private_key(ec.SECP256R1())
    serial = x509.random_serial_number()
    cn = f"{user_name} ({label})"[:64]
    cert = (
        _builder(cn, CA_CN, key.public_key(), serial, CLIENT_DAYS)
        .add_extension(x509.BasicConstraints(ca=False, path_length=None), critical=True)
        .add_extension(x509.ExtendedKeyUsage([ExtendedKeyUsageOID.CLIENT_AUTH]), critical=False)
        .add_extension(
            x509.AuthorityKeyIdentifier.from_issuer_public_key(ca_key.public_key()), critical=False
        )
        .sign(ca_key, hashes.SHA256())
    )
    password = secrets.token_hex(4)
    # Bewusst das alte 3DES-Format: macOS und ältere Android-Geräte importieren kein anderes. Die Datei
    # schützt nur den Transport zum Gerät; bei Verlust wird das Zertifikat in der Web-UI gesperrt.
    encryption = (
        serialization.PrivateFormat.PKCS12.encryption_builder()
        .kdf_rounds(50000)
        .key_cert_algorithm(pkcs12.PBES.PBESv1SHA1And3KeyTripleDESCBC)
        .hmac_hash(hashes.SHA1())
        .build(password.encode())
    )
    bundle = pkcs12.serialize_key_and_certificates(cn.encode(), key, cert, [ca], encryption)
    now = time.time()
    with db.connect() as con:
        con.execute(
            "INSERT INTO certs (serial, user_id, label, created_at, expires_at) VALUES (?, ?, ?, ?, ?)",
            (str(serial), user_id, label, now, now + CLIENT_DAYS * 86400),
        )
    return bundle, password
