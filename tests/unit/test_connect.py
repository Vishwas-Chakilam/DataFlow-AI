"""Connections: settings, sealing, the address rules, what one import may use, and certificate names."""

from __future__ import annotations

import datetime as dt
import ipaddress
import socket
import threading
import uuid
from functools import lru_cache
from types import SimpleNamespace

import polars as pl
import pytest
from cryptography import x509
from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.x509.oid import NameOID

from luna_connect import egress
from luna_connect.bucket import Bucket
from luna_connect.databases import DATABASES, Column, Login, MySQL, PostgreSQL, SQLServer, certificate_names
from luna_connect.egress import Target
from luna_connect.table import Bounds, write_table
from luna_domain.contracts import Limits
from luna_domain.errors import ErrorCode, LunaError
from luna_platform import sealing, settings

K1, K2 = "a1" * 32, "b2" * 32
ENV = {
    "LUNA_ENV": "local", "LUNA_AUTH_MODE": "local", "LUNA_DATABASE_URL": "postgresql://u:p@postgres:5432/luna", "LUNA_S3_ENDPOINT": "http://storage:8333",
    "LUNA_S3_BUCKET": "x", "LUNA_S3_ACCESS_KEY": "x", "LUNA_S3_SECRET_KEY": "x", "LUNA_TEMPORAL_ADDRESS": "temporal:7233", "LUNA_SIGNING_KEY": "k" * 32,
    "LUNA_CONNECTOR_ALLOW": "db.example.test:5432, [2001:db8::5]:5432,postgres:5432,meta.example.test:80", "LUNA_CONNECTION_KEYS": K1,
}


def fresh() -> None:
    for cached in (settings.settings, settings.connector_settings, egress.own_networks):
        cached.cache_clear()


@pytest.fixture(autouse=True)
def environment(monkeypatch):
    for name, value in ENV.items():
        monkeypatch.setenv(name, value)
    monkeypatch.setattr(egress, "_attached", lambda: [ipaddress.ip_network("172.30.0.0/16")])
    fresh()
    yield
    fresh()


def refused(code: ErrorCode):
    return pytest.raises(LunaError, check=lambda e: e.code is code)


# --- settings and sealing ---------------------------------------------------------------------

@pytest.mark.parametrize("change", [
    {"LUNA_CONNECTION_KEYS": ""}, {"LUNA_CONNECTION_KEYS": "short"}, {"LUNA_CONNECTION_KEYS": f"{K1},"}, {"LUNA_CONNECTOR_ALLOW": "db.example.test"},
    {"LUNA_CONNECTOR_ALLOW": "*.example.test:5432"}, {"LUNA_CONNECTOR_ALLOW": "10.0.0.0/8:5432"}, {"LUNA_CONNECTOR_ALLOW": "**"}, {"LUNA_CONNECTOR_ALLOW": "db.example.test:0"},
])
def test_incomplete_connector_settings_are_refused(monkeypatch, change):
    for name, value in change.items():
        monkeypatch.setenv(name, value)
    with pytest.raises(RuntimeError):
        settings.load_connector_settings()


def test_the_feature_is_off_without_a_list(monkeypatch):
    monkeypatch.delenv("LUNA_CONNECTOR_ALLOW")
    monkeypatch.delenv("LUNA_CONNECTION_KEYS")
    fresh()
    assert not settings.connector_settings().allow
    with refused(ErrorCode.CONNECTOR_OFF):
        egress.resolve("db.example.test", 5432)
    with refused(ErrorCode.CONNECTOR_OFF):
        sealing.seal("secret", row())


def test_only_the_connector_runs_without_the_signing_key(monkeypatch):
    monkeypatch.delenv("LUNA_SIGNING_KEY")
    monkeypatch.setenv("LUNA_WORKER_ROLES", "connect")
    assert settings.load_settings().signing_key == ""
    monkeypatch.setenv("LUNA_WORKER_ROLES", "connect,control")
    with pytest.raises(RuntimeError):
        settings.load_settings()


def row(**change) -> dict:
    return {"tenant_id": uuid.UUID(int=1), "id": uuid.UUID(int=2), "kind": "postgresql", "host": "db.example.test", "port": 5432, "username": "reader", "tls": "verify"} | change


def sealed(**change) -> dict:
    secret, key = sealing.seal("pa55-wörd", row())
    return row() | {"secret": secret, "key_id": key} | change


def test_a_password_opens_only_where_it_was_entered():
    assert sealing.unseal(sealed()) == "pa55-wörd"
    assert sealed()["secret"] != sealed()["secret"] and b"pa55" not in sealed()["secret"]
    for change in ({"tenant_id": uuid.UUID(int=9)}, {"id": uuid.UUID(int=9)}, {"host": "evil.example.test"}, {"port": 1}, {"username": "x"}, {"tls": "off"}, {"kind": "mysql"}):
        with refused(ErrorCode.SOURCE_LOGIN_FAILED) as caught:
            sealing.unseal(sealed(**change))
        assert "pa55" not in str(caught.value)


def test_a_new_key_seals_and_the_old_one_still_opens(monkeypatch):
    old = sealed()
    monkeypatch.setenv("LUNA_CONNECTION_KEYS", f"{K2},{K1}")
    fresh()
    assert sealing.unseal(old) == "pa55-wörd" and sealed()["key_id"] != old["key_id"]
    monkeypatch.setenv("LUNA_CONNECTION_KEYS", K2)
    fresh()
    with refused(ErrorCode.SOURCE_LOGIN_FAILED):
        sealing.unseal(old)


def test_nothing_prints_a_secret():
    assert K1 not in repr(settings.connector_settings()) and bytes.fromhex(K1).__repr__() not in repr(settings.connector_settings())
    assert "hunter2" not in repr(Login("u", "hunter2", "d", "verify"))


# --- where it may connect ---------------------------------------------------------------------

def answers(monkeypatch, *replies: list[str]):
    """Each lookup of a customer's name gets the next reply; the stack's own names never resolve."""
    left, asked = list(replies), []

    def lookup(host, port, **_):
        if host not in ("db.example.test", "meta.example.test", "2001:db8::5", "host.docker.internal"):
            raise socket.gaierror()
        asked.append(host)
        return [(socket.AF_INET6 if ":" in a else socket.AF_INET, socket.SOCK_STREAM, 6, "", (a, port)) for a in left.pop(0)]

    monkeypatch.setattr(egress.socket, "getaddrinfo", lookup)
    return asked


def test_an_allowed_server_gives_its_checked_address(monkeypatch):
    answers(monkeypatch, ["10.1.2.3"], ["2001:db8::5"])
    assert egress.resolve("DB.example.test.", 5432) == Target("db.example.test", 5432, "10.1.2.3")
    assert egress.resolve("2001:db8::5", 5432).address == "2001:db8::5"


def test_the_limit_can_be_open_but_never_reaches_the_stack(monkeypatch):
    monkeypatch.setenv("LUNA_CONNECTOR_ALLOW", "*")
    fresh()
    answers(monkeypatch, ["192.168.65.254"], ["8.8.8.8"], ["127.0.0.1"])
    assert egress.resolve("host.docker.internal", 5432).address == "192.168.65.254"  # a database on the computer that runs the stack
    assert egress.resolve("db.example.test", 1).address == "8.8.8.8"
    for host in ("db.example.test", "localhost", "postgres", "temporal", "127.0.0.1", "::1", "169.254.169.254"):
        with refused(ErrorCode.ADDRESS_NOT_ALLOWED):
            egress.resolve(host, 5432)
    limits = settings.ConnectorSettings(frozenset({settings.split_address("*:5432"), settings.split_address("a.test:*")}), ())
    assert limits.permits("any.test", 5432) and limits.permits("a.test", 9) and not limits.permits("any.test", 9)


@pytest.mark.parametrize("host,port", [("db.example.test", 5433), ("other.example.test", 5432), ("10.1.2.3", 5432)])
def test_only_listed_servers(monkeypatch, host, port):
    assert answers(monkeypatch) == []
    with refused(ErrorCode.ADDRESS_NOT_ALLOWED):
        egress.resolve(host, port)


def test_the_stacks_own_names_are_refused_even_when_listed():
    with refused(ErrorCode.ADDRESS_NOT_ALLOWED):
        egress.resolve("postgres", 5432)


@pytest.mark.parametrize("address", [
    "127.0.0.1", "127.8.8.8", "0.0.0.0", "169.254.169.254", "169.254.1.1", "100.100.100.200", "168.63.129.16", "224.0.0.1", "255.255.255.255", "192.0.0.192",
    "::1", "::", "fe80::1", "fe80::1%2", "fd00:ec2::254", "ff02::1", "::ffff:127.0.0.1", "::ffff:169.254.169.254", "64:ff9b::7f00:1", "64:ff9b::a9fe:a9fe",
    "2002:7f00:1::", "172.30.0.9", "::ffff:172.30.0.9",
])
def test_protected_addresses_are_refused(monkeypatch, address):
    monkeypatch.setattr(egress, "own_networks", lru_cache(lambda: frozenset({ipaddress.ip_network("172.30.0.0/16")})))
    answers(monkeypatch, [address], ["10.1.2.3", address])
    for _ in range(2):  # alone, and behind a good address
        with refused(ErrorCode.ADDRESS_NOT_ALLOWED):
            egress.resolve("db.example.test", 5432)


def test_the_network_shared_with_the_stack_is_refused(monkeypatch):
    def lookup(host, port, **_):
        if host in ("postgres", "db.example.test"):
            return [(socket.AF_INET, socket.SOCK_STREAM, 6, "", ("172.30.0.2" if host == "postgres" else "172.30.200.7", port))]
        raise socket.gaierror()

    monkeypatch.setattr(egress.socket, "getaddrinfo", lookup)
    with refused(ErrorCode.ADDRESS_NOT_ALLOWED):
        egress.resolve("db.example.test", 5432)


def test_a_name_that_changes_its_answer_gains_nothing(monkeypatch):
    """DNS rebinding: the second answer is never asked for, because drivers get the checked address."""
    asked, dialled = answers(monkeypatch, ["10.1.2.3"], ["127.0.0.1"]), []
    target = egress.resolve("db.example.test", 5432)

    def dial(address, *_):
        dialled.append(address)
        raise ConnectionRefusedError

    monkeypatch.setattr(egress.socket, "create_connection", dial)
    login = Login("u", "p", "d", "verify")
    for kind in ("mysql", "sqlserver"):
        with refused(ErrorCode.SOURCE_UNREACHABLE):
            DATABASES[kind](target, login)
    with Bucket(target, login) as bucket, refused(ErrorCode.SOURCE_UNREACHABLE):
        bucket.catalog()
    assert set(dialled) == {("10.1.2.3", 5432)} and asked == ["db.example.test"]

    given = {}
    monkeypatch.setattr("psycopg.connect", lambda **kw: given.update(kw) or (_ for _ in ()).throw(OSError()))
    with refused(ErrorCode.SOURCE_UNREACHABLE):
        PostgreSQL(target, login)
    assert (given["hostaddr"], given["host"], given["sslmode"]) == ("10.1.2.3", "db.example.test", "verify-full")


def test_a_sql_server_cannot_redirect_the_driver(monkeypatch):
    from luna_connect.databases import _prepare_tds

    with pytest.raises(ConnectionRefusedError):
        _prepare_tds("verify").socket.create_connection(("10.9.9.9", 1433), 1)


# --- what one import may use ------------------------------------------------------------------

def test_text_arrives_unchanged_and_order_does_not_matter(tmp_path):
    rows = [("9007199254740993", "0.10"), ("007", None), ("", "é\n,\"")]
    first = write_table(tmp_path / "a", ["id", "v"], iter([rows[:2], rows[2:]]), Bounds())
    again = write_table(tmp_path / "b", ["id", "v"], iter([rows[::-1]]), Bounds())
    other = write_table(tmp_path / "c", ["id", "v"], iter([[*rows[:2], (None, "é\n,\"")]]), Bounds())
    assert first == again and first.rows == 3 and first.fingerprint != other.fingerprint
    assert pl.read_parquet(tmp_path / "a").rows() == rows


@pytest.mark.parametrize("limits,seconds,code", [
    ({"max_rows": 1000}, 900, ErrorCode.LIMIT_EXCEEDED), ({"max_expanded_bytes": 50_000}, 900, ErrorCode.LIMIT_EXCEEDED),
    ({"max_upload_bytes": 5_000}, 900, ErrorCode.LIMIT_EXCEEDED), ({}, -1, ErrorCode.JOB_TIMEOUT),
])
def test_going_over_a_limit_is_an_error(tmp_path, limits, seconds, code):
    def endless():
        while True:
            yield [(uuid.uuid4().hex,) for _ in range(500)]

    source = endless() if "max_upload_bytes" not in limits else ([(uuid.uuid4().hex,) for _ in range(500)] for _ in range(4))
    with refused(code):
        write_table(tmp_path / "a", ["id"], source, Bounds(Limits().model_copy(update=limits), seconds))


def test_a_cancelled_import_stops_at_the_next_batch(tmp_path):
    stop = threading.Event()

    def batches():
        yield [("1",)]
        stop.set()
        yield [("2",)]
        raise AssertionError("read on after it was cancelled")

    with refused(ErrorCode.JOB_TIMEOUT):
        write_table(tmp_path / "a", ["id"], batches(), Bounds(stop=stop))


# --- SQL text ---------------------------------------------------------------------------------

@pytest.mark.parametrize("kind,name,quoted", [(PostgreSQL, 'a"; DROP', '"a""; DROP"'), (MySQL, "a`b", "`a``b`"), (SQLServer, "a]b", "[a]]b]"), (MySQL, "50%", "`50%%`")])
def test_names_are_quoted(kind, name, quoted):
    assert kind.quote(kind.__new__(kind), name) == quoted


def test_sql_server_text_keeps_precision():
    make = lambda t: SQLServer.text(SQLServer.__new__(SQLServer), Column("dbo", "t", "c", t), "[c]")  # noqa: E731
    assert make("float") == "CONVERT(nvarchar(60), [c], 3)" and make("datetime2") == "CONVERT(nvarchar(40), [c], 126)"
    assert "decimal(19, 4)" in make("money") and make("int").startswith("LEFT(CAST([c] AS nvarchar(max))")


# --- certificates -----------------------------------------------------------------------------

def certificate(*names: x509.GeneralName):
    key = ec.generate_private_key(ec.SECP256R1())
    subject = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "db.example.test")])
    now = dt.datetime.now(dt.UTC)
    builder = (x509.CertificateBuilder().subject_name(subject).issuer_name(subject).public_key(key.public_key()).serial_number(1)
               .not_valid_before(now).not_valid_after(now + dt.timedelta(days=1)))
    if names:
        builder = builder.add_extension(x509.SubjectAlternativeName(names), critical=False)
    return SimpleNamespace(to_cryptography=lambda: builder.sign(key, hashes.SHA256()))


def test_certificate_names():
    cert = certificate(x509.DNSName("DB.example.test"), x509.DNSName("*.wild.test"), x509.IPAddress(ipaddress.ip_address("10.0.0.5")))
    for good in ("db.example.test", "a.wild.test", "10.0.0.5"):
        assert certificate_names(cert, good)
    for bad in ("example.test", "a.b.wild.test", "wild.test", "10.0.0.6", "db.example.test.evil.test"):
        assert not certificate_names(cert, bad)
    assert not certificate_names(certificate(), "db.example.test")  # the common name alone does not count
