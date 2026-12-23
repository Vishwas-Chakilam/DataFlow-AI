"""Connections and imports against real servers, through the API as people use it."""

from __future__ import annotations

import datetime as dt
import io
import json
import logging
import uuid

import polars as pl
import psycopg
import pytest
from conftest import ADMIN, PG, S3, needs
from servers import HOST, SECRET, SERVERS

from luna_connect.databases import DATABASES, Login, Pull
from luna_connect.egress import Target
from luna_connect.table import Bounds
from luna_domain.errors import ErrorCode, LunaError
from luna_platform.db import tx
from luna_platform.storage import storage

PASSWORD = "r3ader-pa55"  # noqa: S105


@pytest.fixture(scope="module")
def shop():
    """A customer's database, and an account that may only read part of it."""
    with psycopg.connect(ADMIN + "/postgres", autocommit=True) as conn:
        conn.execute("DROP DATABASE IF EXISTS shop WITH (FORCE)")
        conn.execute("DROP ROLE IF EXISTS reader")
        conn.execute("CREATE DATABASE shop")
        conn.execute(f"CREATE ROLE reader LOGIN PASSWORD '{PASSWORD}'")
    with psycopg.connect(ADMIN + "/shop", autocommit=True) as conn:
        conn.execute("""
            CREATE SCHEMA sales;
            CREATE DOMAIN sales.cents AS numeric(38,18);
            CREATE TABLE sales."Order lines" (
              id bigint PRIMARY KEY, code text, price numeric(38,18), rate double precision, cash money, day date, at timestamptz, "50% ""off"" " boolean,
              tags text[], extra jsonb, fee sales.cents, photo bytea, token uuid);
            INSERT INTO sales."Order lines" VALUES
              (9007199254740993, '007', 12345678901234567890.123456789012345678, 0.1, 1234.56, '2027-02-28', '2027-01-01 01:02:03.456789+05', true, '{a,b}', '{"k": 1}', 1.5, '\\x00', gen_random_uuid()),
              (9007199254740994, 'é, "x"', NULL, 1e-300, NULL, 'infinity', NULL, false, NULL, NULL, NULL, NULL, NULL);
            CREATE TABLE sales.hidden (id int); CREATE TABLE sales.empty (id int);
            CREATE TABLE sales.events (id int, at timestamptz, note text); INSERT INTO sales.events SELECT i, now(), 'n' || i FROM generate_series(1, 1200) i;
            CREATE TABLE sales.mostly (open int, closed int);
            GRANT USAGE ON SCHEMA sales TO reader; GRANT SELECT ON sales."Order lines", sales.events, sales.empty TO reader; GRANT SELECT (open) ON sales.mostly TO reader;""")
        yield conn


def details(ca: str, **change) -> dict:
    return {"name": "Shop", "kind": "postgresql", "host": HOST, "port": PG, "database": "shop", "username": "reader", "password": PASSWORD, "tls": "verify", "ca_pem": ca} | change


@pytest.fixture(scope="module")
def connection(people, shop, ca) -> dict:
    return people["admin"]("POST", "/connections", details(ca), 201)


def version_of(import_id: str) -> dict:
    with tx() as conn:
        return conn.execute("SELECT v.* FROM dataset_versions v JOIN imports i ON i.dataset_version_id = v.id WHERE i.id = %s", (import_id,)).fetchone()


def frame(import_id: str) -> pl.DataFrame:
    body = storage()._s3.get_object(Bucket="luna", Key=version_of(import_id)["storage_key"])["Body"].read()
    return pl.read_parquet(io.BytesIO(body))


async def test_a_check_lists_only_what_the_account_may_read(people, connection, drain):
    assert connection["check_status"] == "running" and connection["has_ca"] and not {"password", "secret", "ca_pem"} & connection.keys()
    await drain()
    seen = people["analyst"]("GET", f"/connections/{connection['id']}")
    assert seen["check_status"] == "ok", seen
    tables = {t["table"]: {c["name"]: c for c in t["columns"]} for t in people["analyst"]("GET", f"/connections/{connection['id']}/tables")}
    assert set(tables) == {"Order lines", "events", "empty", "mostly"} and set(tables["mostly"]) == {"open"}
    lines = tables["Order lines"]
    assert not lines["photo"]["readable"] and lines["id"]["marks_new_rows"] and lines["at"]["marks_new_rows"] and not lines["code"]["marks_new_rows"]


async def test_values_arrive_exactly(people, connection, project, drain):
    source = people["analyst"]("POST", f"/projects/{project}/sources", {"connection_id": connection["id"], "name": "lines", "schema_name": "sales", "table_name": "Order lines"}, 201)
    await drain()
    got = people["analyst"]("GET", f"/projects/{project}/sources")[0]["last_import"]
    assert (got["status"], got["row_count"]) == ("imported", 2), got
    first, second = sorted(frame(got["id"]).to_dicts(), key=lambda r: r["id"])
    assert "photo" not in first
    assert first["id"] == "9007199254740993" and first["code"] == "007" and first["price"] == "12345678901234567890.123456789012345678"
    assert first["rate"] == "0.1" and first["cash"] == "1234.56" and first["fee"] == "1.500000000000000000" and first["at"] == "2026-12-31 20:02:03.456789+00"
    assert first['50% "off" '] == "true" and json.loads(first["extra"]) == {"k": 1} and first["day"] == "2027-02-28"
    assert second["code"] == 'é, "x"' and second["price"] is None and float(second["rate"]) == 1e-300
    version = people["viewer"]("GET", f"/dataset-versions/{got['dataset_version_id']}")
    assert version["status"] == "ready", version  # the ordinary inspection accepted it
    assert version["origin"]["connection"] == "Shop" and version["origin"]["table"] == "sales.Order lines" and version["origin"]["rows"] == 2
    people["analyst"]("POST", f"/sources/{source['id']}/imports", expect=202)
    await drain()
    assert people["analyst"]("GET", f"/sources/{source['id']}/imports")[0]["status"] == "unchanged"


async def test_new_rows_only(people, connection, project, shop, drain):
    analyst = people["analyst"]
    source = analyst("POST", f"/projects/{project}/sources", {
        "connection_id": connection["id"], "name": "events", "schema_name": "sales", "table_name": "events", "columns": ["id", "note"], "cursor_column": "id", "start_after": "1000"}, 201)
    await drain()

    async def again() -> dict:
        analyst("POST", f"/sources/{source['id']}/imports", expect=202)
        await drain()
        return analyst("GET", f"/sources/{source['id']}/imports?limit=1")[0]

    first = analyst("GET", f"/sources/{source['id']}/imports")[0]
    assert first["row_count"] == 200 and frame(first["id"]).columns == ["id", "note"]
    assert (await again())["status"] == "unchanged"
    shop.execute("INSERT INTO sales.events VALUES (1201, now(), 'new'), (NULL, now(), 'no position')")
    second = await again()
    assert (second["status"], second["row_count"]) == ("imported", 1) and frame(second["id"]).rows() == [("1201", "new")]
    versions = analyst("GET", f"/projects/{project}/datasets")
    assert [v["number"] for v in versions] == [2, 1] and all(v["origin"]["new_rows_only"] for v in versions)
    shop.execute("DELETE FROM sales.events WHERE id > 1200 OR id IS NULL")


async def test_refusals_carry_reasons_and_no_secret(people, project, connection, ca, shop, drain, caplog):
    caplog.set_level(logging.DEBUG)
    admin, analyst = people["admin"], people["analyst"]
    cases = {
        "wrong-password": ({"password": "wr0ng-pa55"}, "source_login_failed"), "no-database": ({"database": "nope"}, "source_not_found"),
        "unknown-authority": ({"ca_pem": None}, "source_tls_failed"), "not-a-postgres": ({"port": S3}, None),
    }
    for name, (change, _) in cases.items():
        admin("POST", "/connections", details(ca, name=name) | change, 201)
    await drain()
    for item in admin("GET", "/connections")["connections"]:
        if item["name"] in cases:
            assert item["check_status"] == "failed", item
            with tx() as conn:
                code = conn.execute("SELECT check_code FROM connections WHERE id = %s", (item["id"],)).fetchone()["check_code"]
            assert code == (cases[item["name"]][1] or code)
            admin("DELETE", f"/connections/{item['id']}", expect=204)
    analyst("POST", f"/projects/{project}/sources", {"connection_id": connection["id"], "name": "x", "schema_name": "sales", "table_name": "hidden"}, 422)
    analyst("POST", f"/projects/{project}/sources", {"connection_id": connection["id"], "name": "x", "schema_name": "sales", "table_name": "events; DROP TABLE x"}, 422)
    source = analyst("POST", f"/projects/{project}/sources", {"connection_id": connection["id"], "name": "empty", "schema_name": "sales", "table_name": "empty"}, 201)
    await drain()
    failed = analyst("GET", f"/sources/{source['id']}/imports")[0]
    assert failed["error_code"] == "empty_file" and analyst("GET", f"/projects/{project}/datasets") == []
    with tx() as conn:
        everything = "".join(str(conn.execute(f"SELECT coalesce(string_agg(t::text, ' '), '') AS x FROM {t} t").fetchone()["x"])  # noqa: S608
                             for t in ("audit_events", "outbox", "connections", "imports", "import_sources"))
        assert conn.execute("SELECT count(*) AS n FROM uploads WHERE status = 'reserved'").fetchone()["n"] == 0
    for text in (everything, caplog.text):
        assert PASSWORD not in text and "wr0ng" not in text and PASSWORD.encode().hex() not in text


def test_the_session_cannot_write(shop, ca):
    with DATABASES["postgresql"](Target(HOST, PG, "127.0.0.1"), Login("postgres", SECRET, "shop", "verify", ca)) as db:
        for statement in ("CREATE TABLE x (a int)", "DELETE FROM sales.events", "SELECT nextval('x')"):
            with pytest.raises(LunaError), db.guard():
                db.conn.execute(statement)
            db.conn.rollback()


def test_the_certificate_must_name_the_server(shop, ca):
    with pytest.raises(LunaError, check=lambda e: e.code is ErrorCode.SOURCE_TLS_FAILED):
        DATABASES["postgresql"](Target("other.example.test", PG, "127.0.0.1"), Login("reader", PASSWORD, "shop", "verify", ca))


def test_every_route_for_every_role(people, connection, project, ca):
    from conftest import ROLES

    nothing, path = "00000000-0000-0000-0000-000000000000", f"/connections/{connection['id']}"
    use = ("analyst", "reviewer", "developer", "admin")
    for method, url, body, may in (
        ("GET", "/connections", None, use), ("GET", path, None, use), ("GET", path + "/tables", None, use), ("GET", f"/projects/{project}/sources", None, use),
        ("GET", f"/sources/{nothing}/imports", None, use), ("POST", f"/projects/{project}/sources", {}, use), ("POST", f"/sources/{nothing}/imports", None, use),
        ("DELETE", f"/sources/{nothing}", None, use), ("POST", "/connections", details(ca, name="x", port=1), ("admin",)), ("PUT", path, {}, ("admin",)),
        ("POST", f"/connections/{nothing}/check", None, ("admin",)), ("DELETE", f"/connections/{nothing}", None, ("admin",)),
        ("POST", "/connection-hosts", {"host": "localhost", "port": 1}, ("admin",)), ("DELETE", f"/connection-hosts/{nothing}", None, ("admin",)),
    ):
        for role in ROLES:
            if body == {}:  # past the shape check, so that the role decides
                body = {"connection_id": nothing, "name": "x", "table_name": "x"} if "sources" in url else {k: v for k, v in details(ca, expected_revision=0).items() if k != "kind"}
            status = people[role].http.request(method, "/api/v1" + url, json=body).status_code
            assert (status != 403) == (role in may), (method, url, role, status)
        assert people["outside"].http.request(method, "/api/v1" + url, json=body).status_code == 401
    for role in ("analyst", "reviewer", "developer"):
        listed = people[role]("GET", "/connections")
        seen = [people[role]("GET", path), *listed["connections"]]
        assert listed["hosts"] == [] and all(c["username"] is None and c["has_ca"] is None for c in seen) and "reader" not in str(seen)
    assert people["admin"]("GET", path)["username"] == "reader" and len(people["admin"]("GET", "/connections")["hosts"]) >= 2


async def test_editing(people, connection, ca, drain):
    admin, path = people["admin"], f"/connections/{connection['id']}"
    for method, end in (("GET", ""), ("GET", "/tables"), ("POST", "/check")):
        people["stranger"](method, path + end, expect=404)
    now = admin("GET", path)
    body = {k: v for k, v in details(ca, expected_revision=now["revision"]).items() if k not in ("kind", "password")}
    assert "password" in admin("PUT", path, body | {"username": "other"}, 422)["message"]
    admin("PUT", path, body | {"tls": "off"}, 422)
    admin("PUT", path, body | {"host": "evil.example.test", "password": "x"}, 422)
    renamed = admin("PUT", path, body | {"name": "Shop (main)"})
    assert renamed["revision"] == now["revision"] + 1
    admin("PUT", path, body, 409)
    await drain()
    assert admin("GET", path)["check_status"] == "ok"  # the untouched password still opens
    kept = {k: v for k, v in body.items() if k != "ca_pem"} | {"expected_revision": renamed["revision"]}
    admin("PUT", path, kept | {"ca_pem": None}, 422)  # what the password is sent over changes, so it is needed again
    assert admin("PUT", path, kept)["has_ca"]  # left out means unchanged
    await drain()
    assert admin("GET", path)["check_status"] == "ok"
    admin("POST", "/connections", details(ca, name="Elsewhere", port=1), 422)
    public = {"name": "Open files", "host": HOST, "port": S3, "database": "/", "username": "", "tls": "verify"}
    made = admin("POST", "/connections", public | {"kind": "web"}, 201)
    admin("PUT", f"/connections/{made['id']}", public | {"expected_revision": 1, "tls": "off"}, 422)
    assert admin("PUT", f"/connections/{made['id']}", public | {"expected_revision": 1, "tls": "off", "password": ""})["tls"] == "off"  # nothing secret to enter again
    admin("DELETE", f"/connections/{made['id']}", expect=204)
    admin("POST", "/connections", details(ca), 409)


async def test_only_an_admin_approves_servers(people, connection, ca, drain):
    admin = people["admin"]
    for host in ("localhost", "127.0.0.1", "::1", "169.254.169.254", "postgres", "temporal", "elsewhere.example.test"):  # the last is above this installation's limit
        assert admin("POST", "/connection-hosts", {"host": host, "port": PG}, 422)["code"] == "address_not_allowed"
    assert "approve" in admin("POST", "/connections", details(ca, name="New", port=9999), 422)["message"]
    extra = admin("POST", "/connection-hosts", {"host": HOST.upper() + ".", "port": 9999}, 201)
    assert extra["host"] == HOST and admin("POST", "/connection-hosts", {"host": HOST, "port": 9999}, 201)["id"] == extra["id"]
    people["stranger"]("DELETE", f"/connection-hosts/{extra['id']}", expect=404)
    assert people["stranger"]("GET", "/connections") | {"message": None} == {"enabled": True, "message": None, "hosts": [], "connections": []}
    admin("DELETE", f"/connection-hosts/{extra['id']}", expect=204)
    used = next(h for h in admin("GET", "/connections")["hosts"] if h["port"] == PG)
    admin("DELETE", f"/connection-hosts/{used['id']}", expect=204)
    path = f"/connections/{connection['id']}"
    admin("POST", path + "/check", expect=202)
    await drain()
    assert "not approved" in admin("GET", path)["check_message"]  # existing connections stop too
    admin("POST", "/connection-hosts", {"host": HOST, "port": PG}, 201)
    admin("POST", path + "/check", expect=202)
    await drain()
    assert admin("GET", path)["check_status"] == "ok"


async def test_rotation_keeps_passwords_usable(people, connection, drain, monkeypatch):
    from luna_platform import sealing, settings

    monkeypatch.setenv("LUNA_CONNECTION_KEYS", f"{'b2' * 32},{'a1' * 32}")
    settings.connector_settings.cache_clear()
    try:
        assert sealing.rotate() >= 1 and sealing.rotate() == 0
        monkeypatch.setenv("LUNA_CONNECTION_KEYS", "b2" * 32)
        settings.connector_settings.cache_clear()
        people["admin"]("POST", f"/connections/{connection['id']}/check", expect=202)
        await drain()
        assert people["analyst"]("GET", f"/connections/{connection['id']}")["check_status"] == "ok"
        monkeypatch.setenv("LUNA_CONNECTION_KEYS", f"{'a1' * 32},{'b2' * 32}")
        settings.connector_settings.cache_clear()
        sealing.rotate()
    finally:
        monkeypatch.setenv("LUNA_CONNECTION_KEYS", "a1" * 32)
        settings.connector_settings.cache_clear()


async def test_storage_quota_applies(people, connection, project, drain):
    with tx() as conn:
        before = conn.execute("UPDATE tenants SET quota_bytes = 1 WHERE slug = 'north' RETURNING (SELECT quota_bytes FROM tenants WHERE slug = 'north') AS n").fetchone()["n"]
    try:
        source = people["analyst"]("POST", f"/projects/{project}/sources", {"connection_id": connection["id"], "name": "e", "schema_name": "sales", "table_name": "events"}, 201)
        await drain()
        assert people["analyst"]("GET", f"/sources/{source['id']}/imports")[0]["error_code"] == "quota_exceeded"
    finally:
        with tx() as conn:
            conn.execute("UPDATE tenants SET quota_bytes = %s WHERE slug = 'north'", (before,))


async def test_newest_file_in_a_bucket(people, project, drain):
    s3, bucket = storage()._s3, f"files-{uuid.uuid4().hex[:8]}"
    s3.create_bucket(Bucket=bucket)
    s3.put_object(Bucket=bucket, Key="daily/a.csv", Body=b"id,v\n1,2\n")
    s3.put_object(Bucket=bucket, Key="daily/notes.txt", Body=b"x")
    s3.put_object(Bucket=bucket, Key="other/z.csv", Body=b"id,v\n9,9\n")
    made = people["admin"]("POST", "/connections", {
        "name": "Bucket", "kind": "s3", "host": HOST, "port": S3, "database": bucket, "username": "tests", "password": SECRET, "tls": "off"}, 201)
    analyst = people["analyst"]
    source = analyst("POST", f"/projects/{project}/sources", {"connection_id": made["id"], "name": "daily", "table_name": "daily/"}, 201)
    await drain()
    history = f"/sources/{source['id']}/imports"
    assert analyst("GET", history)[0]["status"] == "imported"
    assert storage()._s3.get_object(Bucket="luna", Key=version_of(analyst("GET", history)[0]["id"])["storage_key"])["Body"].read() == b"id,v\n1,2\n"
    for expected in ("unchanged", "imported"):
        if expected == "imported":
            s3.put_object(Bucket=bucket, Key="daily/b.jsonl", Body=b'{"id": 1}\n')
        analyst("POST", history, expect=202)
        await drain()
        assert analyst("GET", history)[0]["status"] == expected
    assert analyst("GET", f"/projects/{project}/datasets")[0]["origin"]["table"] == "daily/b.jsonl"
    wrong = people["admin"]("POST", "/connections", {
        "name": "Wrong", "kind": "s3", "host": HOST, "port": S3, "database": bucket, "username": "tests", "password": "no", "tls": "off"}, 201)
    await drain()
    assert people["admin"]("GET", f"/connections/{wrong['id']}")["check_status"] == "failed"


async def test_a_kind_without_a_tested_reader_is_not_offered(people, ca):
    people["admin"]("POST", "/connections", details(ca, name="x", kind="sqlserver"), 422)


MYSQL_TABLE = """CREATE TABLE sold (id bigint unsigned PRIMARY KEY, code varchar(20), price decimal(65,30), rate double, small float, day date, at datetime(6),
                 stamp timestamp(3) NULL, flag bit(8), extra json, `50% ``off``` int, photo blob, zero int(6) zerofill) CHARACTER SET utf8mb4"""


@pytest.mark.parametrize("name", [pytest.param(n, marks=needs(n)) for n in ("mysql", "mariadb")])
def test_mysql_and_mariadb(name, ca, tmp_path):
    import pymysql

    port = SERVERS[name][0]
    with pymysql.connect(host="127.0.0.1", port=port, user="root", password=SECRET, autocommit=True) as conn, conn.cursor() as cursor:
        for statement in ("DROP DATABASE IF EXISTS shop", "CREATE DATABASE shop", "USE shop", MYSQL_TABLE, "CREATE TABLE hidden (id int)", "SET time_zone = '+05:00'",
                          "DROP USER IF EXISTS reader", f"CREATE USER reader IDENTIFIED BY '{PASSWORD}' REQUIRE SSL", "GRANT SELECT ON shop.sold TO reader"):
            cursor.execute(statement)
        cursor.execute("INSERT INTO sold VALUES (18446744073709551615, '007', 12345678901234567890.123456789012345678901234567890, 0.1, 16777216, '2027-02-28',"
                       " '2027-01-01 01:02:03.456789', '2027-01-01 01:02:03.456', b'101', '{\"k\": 1}', 5, x'00', 42), (2, 'é, \"x\"', NULL, 1e-300, 0.5, NULL, NULL, NULL, NULL, NULL, NULL, NULL, NULL)")
    target, login = Target(HOST, port, "127.0.0.1"), Login("reader", PASSWORD, "shop", "verify", ca)
    with DATABASES["mysql"](target, login) as db:
        (table,) = db.catalog()
        assert table["table"] == "sold" and [c["name"] for c in table["columns"] if not c["readable"]] == ["photo"]
        with pytest.raises(LunaError), db.guard():
            db.conn.cursor().execute("CREATE TABLE x (a int)")
    with DATABASES["mysql"](target, login) as db:
        written, position = db.pull(Pull("shop", "sold", [], "id", "1"), tmp_path / "a", Bounds())
    assert written.rows == 2 and position == "18446744073709551615"
    second, first = sorted(pl.read_parquet(tmp_path / "a").to_dicts(), key=lambda r: len(r["id"]))
    assert first["id"] == position and first["code"] == "007" and first["price"] == "12345678901234567890.123456789012345678901234567890"
    assert (first["rate"], float(first["small"]), first["at"], first["stamp"]) == ("0.1", 16777216, "2027-01-01 01:02:03.456789", "2026-12-31 20:02:03.456")
    assert first["flag"] == "5" and first["50% `off`"] == "5" and first["zero"] in ("42", "000042") and json.loads(first["extra"]) == {"k": 1}
    assert second["code"] == 'é, "x"' and float(second["rate"]) == 1e-300 and second["price"] is None
    for field in ("at", "stamp", "day"):
        with DATABASES["mysql"](target, login) as db:
            _, upper = db.pull(Pull("shop", "sold", ["id"], field), tmp_path / field, Bounds())
        with DATABASES["mysql"](target, login) as db:
            assert db.pull(Pull("shop", "sold", ["id"], field, upper), tmp_path / f"{field}2", Bounds()) is None
    for change, code in (({"password": "wr0ng"}, ErrorCode.SOURCE_LOGIN_FAILED), ({"ca_pem": None}, ErrorCode.SOURCE_TLS_FAILED), ({"database": "nope"}, None), ({"tls": "off"}, None)):
        with pytest.raises(LunaError) as caught:
            DATABASES["mysql"](target, Login(**(vars(login) | change)))
        assert code in (None, caught.value.code) and "wr0ng" not in str(caught.value)
    with pytest.raises(LunaError, check=lambda e: e.code is ErrorCode.SOURCE_TLS_FAILED):
        DATABASES["mysql"](Target("other.example.test", port, "127.0.0.1"), login)


def test_positions_of_every_type(shop, ca, tmp_path):
    shop.execute("DROP TABLE IF EXISTS sales.p; CREATE TABLE sales.p (a int, b numeric(30,10), c date, d timestamp, e timestamptz); GRANT SELECT ON sales.p TO reader")
    shop.execute("INSERT INTO sales.p VALUES (1, 1.0000000001, '2027-01-01', '2027-01-01 00:00:00.000001', '2027-01-01 00:00:00.000001+09'), (2, 1.0000000002, '2027-01-02',"
                 " '2027-01-01 00:00:00.000002', '2027-01-01 00:00:00.000002+09')")
    for column in "abcde":
        def pull(after: str | None, column: str = column):
            with DATABASES["postgresql"](Target(HOST, PG, "127.0.0.1"), Login("reader", PASSWORD, "shop", "verify", ca)) as db:
                return db.pull(Pull("sales", "p", ["a"], column, after), tmp_path / f"{column}{after is None}", Bounds())

        written, upper = pull(None)
        assert written.rows == 2 and pull(upper) is None
    assert dt.datetime.fromisoformat(upper).tzinfo
