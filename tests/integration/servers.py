"""Throwaway servers for the integration tests, on loopback ports only.

    python tests/integration/servers.py up postgres storage     also: temporal, mysql, mariadb, mongodb, web
    pytest tests/integration                                    tests whose server is not up are skipped
    python tests/integration/servers.py down                    removes exactly these containers
"""

from __future__ import annotations

import datetime as dt
import os
import subprocess
import sys
import tempfile
from pathlib import Path

from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.x509.oid import NameOID

HOST = "db.example.test"  # what the certificate names; the tests connect to 127.0.0.1
SECRET = "only-for-tests"  # noqa: S105
CERTS = Path(tempfile.gettempdir()) / "dfconnect-certs"
COPY = "mkdir -p /srv/tls && cp /certs/server.* /srv/tls/ && chown -R {user} /srv/tls && chmod 600 /srv/tls/server.key && exec docker-entrypoint.sh {command}"
MYSQL = "--ssl-cert=/srv/tls/server.crt --ssl-key=/srv/tls/server.key"
SERVERS: dict[str, tuple[int, list[str]]] = {
    "postgres": (15432, [
        "--memory=256m", "-p=127.0.0.1:15432:5432", f"-e=POSTGRES_PASSWORD={SECRET}", "--entrypoint=sh",
        "postgres:17-alpine@sha256:84962f84a57fd2e6333de040999ad81cb6497e10bbf428579955fec06c5db325", "-c",
        COPY.format(user="postgres", command="postgres -c ssl=on -c ssl_cert_file=/srv/tls/server.crt -c ssl_key_file=/srv/tls/server.key")]),
    "storage": (18333, [
        "--memory=384m", "-p=127.0.0.1:18333:8333", "-e=AWS_ACCESS_KEY_ID=tests", f"-e=AWS_SECRET_ACCESS_KEY={SECRET}",
        "chrislusf/seaweedfs:latest@sha256:99e4fa17c0e5e449e75faa67957a6216b4c342f9c5ab868474c25d5f028c3aef",
        "server", "-dir=/data", "-ip.bind=0.0.0.0", "-s3", "-s3.port=8333", "-master.volumeSizeLimitMB=64"]),
    "temporal": (17533, [
        "--memory=256m", "-p=127.0.0.1:17533:7233", "temporalio/temporal:latest@sha256:6a61f3ebaed5f315cec908d140fc2837d2f81ff8bacd006cbbcb9ad7285ed1fa",
        "server", "start-dev", "--ip", "0.0.0.0", "--headless", "--log-level", "error"]),
    "mysql": (13306, [
        "--memory=640m", "-p=127.0.0.1:13306:3306", f"-e=MYSQL_ROOT_PASSWORD={SECRET}", "--entrypoint=sh", "mysql:8.4@sha256:40cbe63f35f4ebcf8261d4bf3eceabce8a7d0043fef38b36315206a0c91a60ea", "-c",
        COPY.format(user="mysql", command=f"mysqld {MYSQL} --innodb-buffer-pool-size=64M --performance-schema=OFF")]),
    "mariadb": (13307, [
        "--memory=384m", "-p=127.0.0.1:13307:3306", f"-e=MARIADB_ROOT_PASSWORD={SECRET}", "--entrypoint=sh", "mariadb:11.4@sha256:a106fece95d9c406df814614fb6c7922df0687a04b38810c794223e12758eca0", "-c",
        COPY.format(user="mysql", command=f"mariadbd {MYSQL} --innodb-buffer-pool-size=64M")]),
    "mongodb": (17017, [
        "--memory=512m", "-p=127.0.0.1:17017:27017", "-e=MONGO_INITDB_ROOT_USERNAME=root", f"-e=MONGO_INITDB_ROOT_PASSWORD={SECRET}", "--entrypoint=sh", "mongo:8.0@sha256:409c6c0c62512e19f2b24460e17d5114ed147d555ef4b782d72c902cb816c81c", "-c",
        COPY.format(user="mongodb", command="mongod --bind_ip_all --wiredTigerCacheSizeGB 0.25 --tlsMode preferTLS --tlsCertificateKeyFile /srv/tls/server.pem --tlsCAFile /certs/ca.crt --tlsAllowConnectionsWithoutCertificates")]),
    "web": (18443, [
        "--memory=32m", "-p=127.0.0.1:18443:8443", "--entrypoint=sh",
        "nginxinc/nginx-unprivileged:alpine@sha256:b5047b9b76845eac124358373c6852377c52e4b05834a47647e955dd91cb8f1e", "-c",
        "cp /certs/nginx.conf /etc/nginx/conf.d/default.conf && exec nginx -g 'daemon off;'"]),
}
# Files, and an API that needs a header and answers in pages, from a real web server.
WEB = """
server {
  listen 8443 ssl;  ssl_certificate /certs/server.crt;  ssl_certificate_key /certs/server.key;
  root /certs/web;  default_type application/octet-stream;
  types { text/csv export; application/json json; }
  location = /moved.csv { return 302 https://elsewhere.example.test/x.csv; }
  location /api/ {
    if ($http_x_api_key != "k3y-for-tests") { return 401; }
    default_type application/json;
    try_files $uri.p$arg_page.json $uri.json =404;
  }
}
"""


def certificates() -> None:
    """An authority of our own, and a server certificate for HOST from it."""
    CERTS.mkdir(exist_ok=True)
    now, keys = dt.datetime.now(dt.UTC), [ec.generate_private_key(ec.SECP256R1()) for _ in range(2)]
    issuer = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "Test authority")])
    for path, key, name, extension in (
        ("ca.crt", keys[0], issuer, x509.BasicConstraints(ca=True, path_length=0)),
        ("server.crt", keys[1], x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, HOST)]), x509.SubjectAlternativeName([x509.DNSName(HOST)])),
    ):
        certificate = (
            x509.CertificateBuilder().subject_name(name).issuer_name(issuer).public_key(key.public_key()).serial_number(x509.random_serial_number())
            .not_valid_before(now - dt.timedelta(hours=1)).not_valid_after(now + dt.timedelta(days=30)).add_extension(extension, critical=path == "ca.crt")
            .add_extension(x509.SubjectKeyIdentifier.from_public_key(key.public_key()), critical=False)
            .add_extension(x509.AuthorityKeyIdentifier.from_issuer_public_key(keys[0].public_key()), critical=False)
            .add_extension(x509.KeyUsage(path != "ca.crt", False, False, False, False, path == "ca.crt", path == "ca.crt", False, False), critical=True)
            .sign(keys[0], hashes.SHA256()))
        (CERTS / path).write_bytes(certificate.public_bytes(serialization.Encoding.PEM))
    key = keys[1].private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8, serialization.NoEncryption())
    (CERTS / "server.key").write_bytes(key)
    (CERTS / "server.pem").write_bytes(key + (CERTS / "server.crt").read_bytes())
    (CERTS / "nginx.conf").write_text(WEB)
    (CERTS / "web/api").mkdir(parents=True, exist_ok=True)


def main(command: str = "", *names: str) -> int:
    if command == "up" and names:
        if not (CERTS / "nginx.conf").exists():
            certificates()
        for name in names:
            code = subprocess.call(["docker", "run", "-d", "--name", f"dfconnect-{name}", "-v", f"{CERTS.as_posix()}:/certs:ro", *SERVERS[name][1]],
                                   env=os.environ | {"MSYS_NO_PATHCONV": "1"})
            if code:
                return code
        return 0
    if command == "down":
        return subprocess.call(["docker", "rm", "-fv", *(f"dfconnect-{n}" for n in names or SERVERS)])
    print(__doc__)
    return 2


if __name__ == "__main__":
    sys.exit(main(*sys.argv[1:]))
