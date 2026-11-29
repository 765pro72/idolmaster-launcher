"""Create the CGSS offline loopback certificate files on the receiving PC."""

from datetime import datetime, timedelta, timezone
from ipaddress import ip_address
from pathlib import Path
import os
import tempfile

from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import rsa
from cryptography.x509.oid import ExtendedKeyUsageOID, NameOID


def generate(directory):
    directory.mkdir(parents=True, exist_ok=True)
    root = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "CGSS Offline Local Root")])
    host = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "127.0.0.1")])
    root_key = rsa.generate_private_key(public_exponent=65537, key_size=3072)
    server_key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    now = datetime.now(timezone.utc)

    def builder(subject, key, days, is_ca):
        return (x509.CertificateBuilder().subject_name(subject).issuer_name(root)
                .public_key(key.public_key()).serial_number(x509.random_serial_number())
                .not_valid_before(now - timedelta(days=1)).not_valid_after(now + timedelta(days=days))
                .add_extension(x509.BasicConstraints(ca=is_ca, path_length=0 if is_ca else None), critical=True))

    root_cert = (builder(root, root_key, 3650, True)
                 .add_extension(x509.KeyUsage(True, False, False, False, False, True, True, False, False), critical=True)
                 .sign(root_key, hashes.SHA256()))
    names = x509.SubjectAlternativeName([x509.IPAddress(ip_address("127.0.0.1")), x509.DNSName("localhost")])
    server_cert = (builder(host, server_key, 825, False)
                   .add_extension(names, critical=False)
                   .add_extension(x509.ExtendedKeyUsage([ExtendedKeyUsageOID.SERVER_AUTH]), critical=False)
                   .add_extension(x509.KeyUsage(True, False, True, False, False, False, False, False, False), critical=True)
                   .sign(root_key, hashes.SHA256()))

    for prefix, key, cert in (("ca", root_key, root_cert), ("server", server_key, server_cert)):
        files = {
            f"{prefix}-key.pem": key.private_bytes(serialization.Encoding.PEM,
                                                  serialization.PrivateFormat.PKCS8, serialization.NoEncryption()),
            f"{prefix}-cert.pem": cert.public_bytes(serialization.Encoding.PEM),
        }
        for filename, data in files.items():
            with tempfile.NamedTemporaryFile(dir=directory, delete=False) as stream:
                pending = Path(stream.name)
                stream.write(data)
            try:
                os.replace(pending, directory / filename)
            finally:
                pending.unlink(missing_ok=True)


if __name__ == "__main__":
    generate(Path(__file__).resolve().parent / "certs")
