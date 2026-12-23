"""MongoDB and web addresses, against a real MongoDB and a real web server."""

from __future__ import annotations

import datetime as dt
import json

import polars as pl
import pytest
from conftest import needs
from servers import CERTS, HOST, SECRET, SERVERS

from luna_connect.databases import Login, Pull
from luna_connect.documents import MongoDB
from luna_connect.egress import Target
from luna_connect.table import Bounds
from luna_connect.web import Address, Web
from luna_domain.errors import ErrorCode, LunaError

PASSWORD = "r3ader-pa55"  # noqa: S105
MONGO, WEB = SERVERS["mongodb"][0], SERVERS["web"][0]


def refused(code: ErrorCode):
    return pytest.raises(LunaError, check=lambda e: e.code is code)


@pytest.fixture(scope="module")
def shop(ca):
    import pymongo
    from bson import Binary, Decimal128, Int64, ObjectId

    with pymongo.MongoClient("127.0.0.1", MONGO, username="root", password=SECRET, directConnection=True) as client:
        client.drop_database("shop")
        db = client["shop"]
        db.orders.insert_many([
            {"_id": ObjectId("65a000000000000000000001"), "n": Int64(9007199254740993), "code": "007", "price": Decimal128("12345678901234567890.1234567890"), "rate": 0.1, "paid": True,
             "at": dt.datetime(2027, 1, 1, 1, 2, 3, 456000, dt.UTC), "customer": {"city": "Lyon", "tags": ["a", {"b": 1.5}]}, "photo": Binary(b"x"), "none": None},
            {"_id": ObjectId("65a000000000000000000002"), "n": 2, "code": 'é, "x"', "late.field": "only here", "$odd": 1},
        ])
        db.hidden.insert_one({"a": 1})
        db.mixed.insert_many([{"p": 1}, {"p": dt.datetime(2027, 1, 1, tzinfo=dt.UTC)}])
        for holder, name in (("admin", "reader"), ("shop", "local")):
            if client[holder].command("usersInfo", name)["users"]:
                client[holder].command("dropUser", name)
            client[holder].command("createUser", name, pwd=PASSWORD, roles=[{"role": "read", "db": "shop"}])
        yield db


def mongo(ca: str | None, host: str = HOST, **change) -> MongoDB:
    return MongoDB(Target(host, MONGO, "127.0.0.1"), Login(**({"username": "reader", "password": PASSWORD, "database": "shop", "tls": "verify", "ca_pem": ca} | change)))


@needs("mongodb")
def test_documents_become_rows(shop, ca, tmp_path):
    with mongo(ca) as source:
        tables = {t["table"]: {c["name"]: c for c in t["columns"]} for t in source.catalog()}
        assert set(tables) == {"orders", "hidden", "mixed"}
        orders = tables["orders"]
        assert orders["n"]["type"] == "whole number" and orders["_id"]["marks_new_rows"] and not orders["photo"]["readable"] and not tables["mixed"]["p"]["marks_new_rows"]
        written, position = source.pull(Pull("shop", "orders", []), tmp_path / "a", Bounds())
    assert written.rows == 2 and position is None
    first, second = pl.read_parquet(tmp_path / "a").to_dicts()
    assert first["n"] == "9007199254740993" and first["code"] == "007" and first["price"] == "12345678901234567890.1234567890" and first["rate"] == "0.1"
    assert first["paid"] == "true" and first["at"] == "2027-01-01T01:02:03.456000+00:00" and first["_id"] == "65a000000000000000000001" and "photo" not in first
    assert json.loads(first["customer"]) == {"city": "Lyon", "tags": ["a", {"b": 1.5}]} and first["late.field"] is None
    assert second["late.field"] == "only here" and second["$odd"] == "1" and second["code"] == 'é, "x"' and second["price"] is None


@needs("mongodb")
def test_new_documents_only(shop, ca, tmp_path):
    for field, more in (("_id", {}), ("n", {"n": 9007199254740994}), ("at", {"at": dt.datetime(2027, 2, 1, tzinfo=dt.UTC)})):
        def pull(after: str | None, field: str = field):
            with mongo(ca) as source:
                return source.pull(Pull("shop", "orders", ["_id"], field, after), tmp_path / f"p{abs(hash((field, after)))}", Bounds())

        _, upper = pull(None)
        assert pull(upper) is None
        made = shop.orders.insert_one(dict(more)).inserted_id
        written, _ = pull(upper)
        assert written.rows == 1
        shop.orders.delete_one({"_id": made})
    with mongo(ca) as source:
        assert source.pull(Pull("shop", "orders", [], "at", "2026-12-31"), tmp_path / "b", Bounds())[0].rows == 1  # what a person types to start from
        with refused(ErrorCode.VALIDATION_FAILED):
            source.pull(Pull("shop", "mixed", [], "p"), tmp_path / "c", Bounds())
        with refused(ErrorCode.COLUMN_NOT_FOUND):
            source.pull(Pull("shop", "orders", ["code", "gone"]), tmp_path / "d", Bounds())


@needs("mongodb")
def test_mongodb_refusals(shop, ca):
    mongo(ca, username="local").__exit__()  # an account kept in the database itself
    mongo(None, tls="unverified").__exit__()
    mongo(None, tls="off").__exit__()
    for change, code in (({"password": "wr0ng"}, ErrorCode.SOURCE_LOGIN_FAILED), ({"ca": None}, ErrorCode.SOURCE_TLS_FAILED), ({"host": "other.example.test"}, ErrorCode.SOURCE_TLS_FAILED)):
        with refused(code) as caught:
            mongo(**({"ca": ca} | change))
        assert "wr0ng" not in str(caught.value) and caught.value.__cause__ is None
    with mongo(ca, database="other") as source, refused(ErrorCode.SOURCE_LOGIN_FAILED):
        source.catalog()
    with mongo(ca) as source, pytest.raises(Exception, match="not authorized"):
        source.db.orders.insert_one({"a": 1})


# --- web --------------------------------------------------------------------------------------

@pytest.fixture(scope="module")
def site():
    folder = CERTS / "web"
    (folder / "sales.csv").write_bytes(b"id,v\n1,2\n")
    (folder / "report.export").write_bytes(b"id,v\n3,4\n")
    (folder / "page").write_bytes(b"<html>")
    (folder / "one.json").write_text('{"total": 2, "items": [{"id": 9007199254740993, "price": 0.10, "nested": {"a": [1.50, null]}, "ok": true}, {"id": 2, "late": "x"}]}')
    (folder / "two.json").write_text('{"items": [], "errors": []}')
    api = folder / "api"
    (api / "links.json").write_text('{"data": {"rows": [{"id": 1}]}, "next": "/api/links2"}')
    (api / "links2.json").write_text('{"data": {"rows": [{"id": 2}]}, "next": null}')
    (api / "leak.json").write_text('{"items": [{"id": 1}], "next": "https://elsewhere.example.test/x"}')
    for page, body in ((1, '[{"id": 1}, {"id": 2}]'), (2, '[{"id": 3}]'), (3, "[]")):
        (api / f"numbered.p{page}.json").write_text(body)
    (api / "numbered.json").write_text('[{"id": 1}, {"id": 2}]')
    (api / "same.json").write_text('[{"id": 1}]')
    return folder


def web(ca: str | None, host: str = HOST, **change) -> Web:
    return Web(Target(host, WEB, "127.0.0.1"), Login(**({"username": "X-API-Key", "password": "k3y-for-tests", "database": "/", "tls": "verify", "ca_pem": ca} | change)))


@needs("web")
def test_files_at_an_address(site, ca, tmp_path):
    source = web(ca, username="", password="")
    assert source.catalog() == []
    for path, body, kind in (("/sales.csv", b"id,v\n1,2\n", "csv"), ("report.export", b"id,v\n3,4\n", "csv"), ("/sales.csv?x=a b", b"id,v\n1,2\n", "csv")):
        got = source.fetch(Address(path), tmp_path / "f", Bounds())
        assert (tmp_path / "f").read_bytes() == body and got.file_format == kind and got.rows is None
    for path, code in (("/missing.csv", ErrorCode.SOURCE_NOT_FOUND), ("/moved.csv", ErrorCode.SOURCE_FAILED), ("/page", ErrorCode.UNSUPPORTED_FORMAT), ("/api/links", ErrorCode.SOURCE_LOGIN_FAILED)):
        with refused(code):
            source.fetch(Address(path), tmp_path / "f", Bounds())
    for other, code in ((web(None), ErrorCode.SOURCE_TLS_FAILED), (web(ca, "other.example.test"), ErrorCode.SOURCE_TLS_FAILED)):
        with refused(code):
            other.catalog()
    assert web(None, tls="unverified").catalog() == []


@needs("web")
def test_json_answers(site, ca, tmp_path):
    def rows(path: str, base: str = "/", **options) -> list[dict]:
        got = web(ca, database=base).fetch(Address(path, **options), tmp_path / "j", Bounds())
        table = pl.read_parquet(tmp_path / "j").to_dicts()
        assert got.file_format == "parquet" and got.rows == len(table)
        return table

    first, second = rows("one.json")
    assert first == {"id": "9007199254740993", "price": "0.10", "nested": '{"a": [1.50, null]}', "ok": "true", "late": None} and second["late"] == "x"
    assert [r["id"] for r in rows("links", "/api", records_at="data.rows", paging="next_link")] == ["1", "2"]
    assert [r["id"] for r in rows("links", "/api", records_at="data.rows")] == ["1"]
    assert [r["id"] for r in rows("/numbered?page=1", "/api/", paging="page_number")] == ["1", "2", "3"]
    assert [r["id"] for r in rows("same", "/api", paging="page_number")] == ["1"]  # it ignores the page, and is read once
    for path, options, code in (("two.json", {}, ErrorCode.SOURCE_FAILED), ("one.json", {"records_at": "nope"}, ErrorCode.SOURCE_FAILED), ("api/leak", {"paging": "next_link"}, ErrorCode.ADDRESS_NOT_ALLOWED)):
        with refused(code):
            rows(path, **options)


async def test_a_web_address_from_connection_to_dataset(people, project, site, ca, drain):
    from conftest import is_up

    if not is_up("web"):
        pytest.skip("servers.py up web")
    admin, analyst = people["admin"], people["analyst"]
    admin("POST", "/connection-hosts", {"host": HOST, "port": WEB}, 201)
    body = {"name": "Orders API", "kind": "web", "host": HOST, "port": WEB, "database": "/api", "username": "X-API-Key", "password": "k3y-for-tests", "tls": "verify", "ca_pem": ca}
    for change in ({"username": "Bad Header"}, {"username": "Host"}, {"password": "a\nb"}, {"username": ""}):
        admin("POST", "/connections", body | change, 422)
    made = admin("POST", "/connections", body, 201)["id"]
    await drain()
    assert admin("GET", f"/connections/{made}")["check_status"] == "ok"
    fields = {"connection_id": made, "name": "links", "table_name": "/links"}
    analyst("POST", f"/projects/{project}/sources", fields, 422)
    source = analyst("POST", f"/projects/{project}/sources", fields | {"web": {"records_at": "data.rows", "paging": "next_link"}}, 201)["id"]
    await drain()
    done = analyst("GET", f"/sources/{source}/imports")[0]
    assert (done["status"], done["row_count"]) == ("imported", 2), done
    version = analyst("GET", f"/dataset-versions/{done['dataset_version_id']}")
    assert version["status"] == "ready" and version["origin"]["connection"] == "Orders API" and version["origin"]["table"] == "/links"
    analyst("POST", f"/sources/{source}/imports", expect=202)
    await drain()
    assert analyst("GET", f"/sources/{source}/imports")[0]["status"] == "unchanged"


@needs("mongodb")
async def test_mongodb_from_connection_to_dataset(people, project, shop, ca, drain):
    admin, analyst = people["admin"], people["analyst"]
    admin("POST", "/connection-hosts", {"host": HOST, "port": MONGO}, 201)
    made = admin("POST", "/connections", {
        "name": "Documents", "kind": "mongodb", "host": HOST, "port": MONGO, "database": "shop", "username": "reader", "password": PASSWORD, "tls": "verify", "ca_pem": ca}, 201)["id"]
    await drain()
    source = analyst("POST", f"/projects/{project}/sources", {"connection_id": made, "name": "orders", "schema_name": "shop", "table_name": "orders", "cursor_column": "_id"}, 201)["id"]
    await drain()
    done = analyst("GET", f"/sources/{source}/imports")[0]
    assert done["status"] == "imported" and analyst("GET", f"/dataset-versions/{done['dataset_version_id']}")["status"] == "ready"
    analyst("POST", f"/sources/{source}/imports", expect=202)
    await drain()
    assert analyst("GET", f"/sources/{source}/imports")[0]["status"] == "unchanged"
