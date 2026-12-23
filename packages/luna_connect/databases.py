"""Read-only readers for PostgreSQL, MySQL or MariaDB, and SQL Server.

A person chooses a table and columns; nobody supplies SQL. Every statement here is a SELECT built from
names the server itself listed, quoted for that server. The source converts each value to text, so its
own rules keep the precision, and cells longer than inspection accepts are cut just past that length,
where inspection still sets them aside.
"""

from __future__ import annotations

import contextlib
import ssl
import tempfile
import threading
from collections.abc import Callable, Iterator
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import botocore

from luna_domain.contracts import Limits
from luna_domain.errors import ErrorCode, LunaError

from .egress import CONNECT_SECONDS, Target
from .table import Bounds, Written, batches_of, write_table

STATEMENT_SECONDS = 900
CELL = Limits().max_cell_chars + 1
MOST_COLUMNS = 20_000  # listed by one check, over all tables
WORDS = {
    ErrorCode.SOURCE_LOGIN_FAILED: "The server refused this account. Check the user name, the password and what the account may open.",
    ErrorCode.SOURCE_TLS_FAILED: "A secure connection could not be made. Check the server's certificate, or give the certificate of the authority that issued it.",
    ErrorCode.SOURCE_NOT_FOUND: "The server has no database, table or bucket with this name, or the account may not read it.",
    ErrorCode.SOURCE_UNREACHABLE: "The server did not answer. Check the address, the port and the network between them.",
    ErrorCode.SOURCE_FAILED: "The server stopped the request. Check that the account may read this table.",
}


def failure(code: ErrorCode) -> LunaError:
    return LunaError(code, WORDS[code])


@dataclass(frozen=True)
class Login:
    username: str
    password: str
    database: str
    tls: str  # verify | unverified | off
    ca_pem: str | None = None
    region: str | None = None

    def __repr__(self) -> str:
        return "Login(...)"


@dataclass(frozen=True)
class Column:
    schema: str
    table: str
    name: str
    type: str


def default_ca() -> str:
    """The system's certificate authorities, or the list that ships with botocore."""
    return ssl.get_default_verify_paths().cafile or str(Path(botocore.__file__).parent / "cacert.pem")


@contextlib.contextmanager
def ca_file(login: Login) -> Iterator[str]:
    if not login.ca_pem:
        yield default_ca()
        return
    with tempfile.TemporaryDirectory(prefix="luna-ca-") as folder:
        path = Path(folder) / "ca.pem"
        path.write_text(login.ca_pem, encoding="ascii")
        yield str(path)


def tls_context(login: Login) -> ssl.SSLContext:
    context = ssl.create_default_context(cadata=login.ca_pem) if login.ca_pem else ssl.create_default_context(cafile=default_ca())
    if login.tls == "unverified":
        context.check_hostname, context.verify_mode = False, ssl.CERT_NONE
    return context


class Database:
    """One open, read-only connection. Subclasses say how their server spells things."""

    ends = '""'
    # Column type -> what a stored position is cast to, for the types that can mark new rows.
    positions: dict[str, str] = {}
    binary: frozenset[str] = frozenset()
    listing = ""

    def __init__(self, target: Target, login: Login):
        self.conn: Any = None
        with self.guard():
            self.conn = self.open(target, login)

    def open(self, target: Target, login: Login) -> Any:
        raise NotImplementedError

    def code_of(self, exc: Exception) -> ErrorCode:
        raise NotImplementedError

    def text(self, column: Column, name: str) -> str:
        """SQL that writes this column as exact text."""
        raise NotImplementedError

    def rows(self) -> Any:
        """A cursor that streams instead of loading the whole result."""
        return self.conn.cursor()

    @contextlib.contextmanager
    def guard(self) -> Iterator[None]:
        """Driver messages quote values, names and addresses, so only a code and fixed words leave here."""
        try:
            yield
        except LunaError:
            raise
        except Exception as exc:
            raise failure(self.code_of(exc)) from None

    def __enter__(self) -> Database:
        return self

    def __exit__(self, *_: object) -> None:
        with contextlib.suppress(Exception):
            self.conn.rollback()
        with contextlib.suppress(Exception):
            self.conn.close()

    def quote(self, name: str) -> str:
        start, end = self.ends
        return start + name.replace(end, end * 2).replace("%", "%%") + end

    def run(self, cursor: Any, sql: str, params: tuple = ()) -> Any:
        """Drivers only treat % as special when there are parameters."""
        cursor.execute(sql if params else sql.replace("%%", "%"), params or None)
        return cursor

    def columns(self, schema: str | None = None, table: str | None = None) -> list[Column]:
        with self.guard():
            cursor = self.conn.cursor()
            only = (schema, table) if table is not None else ("", "")
            found = self.run(cursor, self.listing, (only[1], *only)).fetchall()
            cursor.close()
            return [Column(*(str(v) for v in row[:3]), type=str(row[3]).lower()) for row in found]

    def readable(self, column: Column) -> bool:
        return column.type not in self.binary

    def catalog(self) -> list[dict]:
        tables: dict[tuple[str, str], list[dict]] = {}
        for c in self.columns():
            tables.setdefault((c.schema, c.table), []).append(
                {"name": c.name, "type": c.type, "readable": self.readable(c), "marks_new_rows": c.type in self.positions})
        return [{"schema": s, "table": t, "columns": columns} for (s, t), columns in tables.items()]

    def pull(self, source: Pull, path: Path, bounds: Bounds) -> tuple[Written, str | None] | None:
        """Write the rows that are new to `path`. Returns None when the position column shows there are none."""
        known = {c.name: c for c in self.columns(source.schema, source.table)}
        if not known:
            raise failure(ErrorCode.SOURCE_NOT_FOUND)
        wanted = source.columns or [n for n, c in known.items() if self.readable(c)]
        missing = [n for n in {*wanted, *([source.position] if source.position else [])} if n not in known]
        if missing:
            raise LunaError(ErrorCode.COLUMN_NOT_FOUND, f"The table no longer has these columns: {', '.join(sorted(missing))}.")
        if any(not self.readable(known[n]) for n in wanted):
            raise LunaError(ErrorCode.UNSUPPORTED_FORMAT, "A chosen column holds binary data, which cannot be analyzed.")
        if not wanted or len(wanted) > bounds.limits.max_columns:
            raise LunaError(ErrorCode.LIMIT_EXCEEDED, f"Choose between 1 and {bounds.limits.max_columns} columns.")
        table = ".".join(self.quote(p) for p in (source.schema, source.table))
        where, params, upper = "", (), None
        with self.guard():
            if source.position:
                column = known[source.position]
                if column.type not in self.positions:
                    raise LunaError(ErrorCode.VALIDATION_FAILED, "The column that marks new rows must hold whole numbers, dates or times.")
                name, bound = self.quote(column.name), f"CAST(%s AS {self.positions[column.type]})"
                cursor = self.conn.cursor()
                after, params = (f" WHERE {name} > {bound}", (source.after,)) if source.after is not None else ("", ())
                found = self.run(cursor, f"SELECT {self.text(column, f'MAX({name})')} FROM {table}{after}", params).fetchone()  # noqa: S608  quoted, from the catalog
                cursor.close()
                if found is None or found[0] is None:
                    return None
                # Rows written while this one runs wait for the next import, so none is read twice or lost between two.
                upper = str(found[0])
                where, params = f"{after} {'AND' if after else 'WHERE'} {name} <= {bound}", (*params, upper)
            fields = ", ".join(self.text(known[n], self.quote(n)) for n in wanted)
            cursor = self.rows()
            self.run(cursor, f"SELECT {fields} FROM {table}{where}", params)  # noqa: S608
            return write_table(path, wanted, batches_of(cursor), bounds), upper


@dataclass(frozen=True)
class Pull:
    schema: str
    table: str
    columns: list[str]
    position: str | None = None
    after: str | None = None


class PostgreSQL(Database):
    positions = {
        "smallint": "bigint", "integer": "bigint", "bigint": "bigint", "numeric": "numeric", "date": "date",
        "timestamp without time zone": "timestamp", "timestamp with time zone": "timestamptz",
    }
    binary = frozenset({"bytea"})
    listing = f"""
        SELECT n.nspname, c.relname, a.attname, format_type(CASE WHEN t.typbasetype <> 0 THEN t.typbasetype ELSE t.oid END, NULL)
          FROM pg_class c JOIN pg_namespace n ON n.oid = c.relnamespace
          JOIN pg_attribute a ON a.attrelid = c.oid AND a.attnum > 0 AND NOT a.attisdropped JOIN pg_type t ON t.oid = a.atttypid
         WHERE c.relkind IN ('r','v','m','p','f') AND NOT c.relispartition AND n.nspname !~ '^(pg_|information_schema$)'
           AND has_schema_privilege(n.oid, 'USAGE') AND has_column_privilege(c.oid, a.attnum, 'SELECT')
           AND (%s = '' OR (n.nspname = %s AND c.relname = %s)) ORDER BY 1, 2, a.attnum LIMIT {MOST_COLUMNS}"""  # noqa: S608  a fixed number

    def open(self, target: Target, login: Login) -> Any:
        import psycopg

        with ca_file(login) as ca:
            conn = psycopg.connect(
                host=target.host, hostaddr=target.address, port=target.port, dbname=login.database, user=login.username, password=login.password,
                sslmode={"verify": "verify-full", "unverified": "require", "off": "disable"}[login.tls], sslrootcert=ca if login.tls == "verify" else "",
                gssencmode="disable", passfile="", connect_timeout=CONNECT_SECONDS, application_name="dataflowai-import", autocommit=False,
            )
        conn.read_only, conn.isolation_level = True, psycopg.IsolationLevel.REPEATABLE_READ
        conn.execute("SELECT set_config(k, v, true) FROM unnest(%s::text[], %s::text[]) AS s(k, v)", (
            ["search_path", "TimeZone", "DateStyle", "IntervalStyle", "extra_float_digits", "statement_timeout", "lock_timeout"],
            ["pg_catalog", "UTC", "ISO, YMD", "iso_8601", "1", f"{STATEMENT_SECONDS}s", "10s"]))
        return conn

    def rows(self) -> Any:
        return self.conn.cursor(name="luna")

    def text(self, column: Column, name: str) -> str:
        return f"left(({name}{'::numeric' if column.type == 'money' else ''})::text, {CELL})"

    def code_of(self, exc: Exception) -> ErrorCode:
        state, words = getattr(exc, "sqlstate", None) or "", str(exc)
        if state.startswith("28") or "authentication failed" in words or "pg_hba.conf" in words:
            return ErrorCode.SOURCE_LOGIN_FAILED
        if state in ("3D000", "42P01", "3F000") or ("database" in words and "does not exist" in words):
            return ErrorCode.SOURCE_NOT_FOUND
        if "SSL" in words or "certificate" in words:
            return ErrorCode.SOURCE_TLS_FAILED
        return ErrorCode.SOURCE_FAILED if state else ErrorCode.SOURCE_UNREACHABLE


class MySQL(Database):
    ends = "``"
    positions = {t: "DECIMAL(65, 0)" for t in ("tinyint", "smallint", "mediumint", "int", "bigint")} | {
        "decimal": "DECIMAL(65, 30)", "date": "DATE", "datetime": "DATETIME(6)", "timestamp": "DATETIME(6)"}
    binary = frozenset({
        "binary", "varbinary", "tinyblob", "blob", "mediumblob", "longblob", "vector", "geometry", "point", "linestring", "polygon", "multipoint",
        "multilinestring", "multipolygon", "geometrycollection", "geomcollection",
    })
    listing = f"""
        SELECT table_schema, table_name, column_name, data_type FROM information_schema.columns
         WHERE table_schema NOT IN ('mysql', 'information_schema', 'performance_schema', 'sys')
           AND (%s = '' OR (table_schema = %s AND table_name = %s)) ORDER BY table_schema, table_name, ordinal_position LIMIT {MOST_COLUMNS}"""  # noqa: S608  a fixed number

    def open(self, target: Target, login: Login) -> Any:
        import pymysql

        conn = pymysql.connect(
            host=target.host, port=target.port, user=login.username, password=login.password, database=login.database, charset="utf8mb4",
            connect_timeout=CONNECT_SECONDS, read_timeout=120, write_timeout=30, local_infile=False, defer_connect=True,
            # Given a context, the driver refuses a server that offers no encryption instead of going on without.
            **({"ssl_disabled": True} if login.tls == "off" else {"ssl": tls_context(login)}),
        )
        conn.connect(target.dial())
        with conn.cursor() as cursor:
            cursor.execute("SET time_zone = '+00:00'")
            cursor.execute("SET SESSION TRANSACTION ISOLATION LEVEL REPEATABLE READ")
            cursor.execute("SET SESSION TRANSACTION READ ONLY")
            cursor.execute("START TRANSACTION WITH CONSISTENT SNAPSHOT")
        return conn

    def rows(self) -> Any:
        from pymysql.cursors import SSCursor

        return self.conn.cursor(SSCursor)

    def text(self, column: Column, name: str) -> str:
        # Shown directly, a FLOAT is rounded to six digits and a BIT is a raw byte. Arithmetic gives the stored number.
        name = {"float": f"({name} + 0E0)", "double": f"({name} + 0E0)", "bit": f"({name} + 0)"}.get(column.type, name)
        return f"LEFT(CAST({name} AS CHAR), {CELL})"

    def code_of(self, exc: Exception) -> ErrorCode:
        number = exc.args[0] if exc.args else None
        if number in (1044, 1045, 1251, 1698, 2059):
            return ErrorCode.SOURCE_LOGIN_FAILED
        if number in (1049, 1146):
            return ErrorCode.SOURCE_NOT_FOUND
        if number == 2026 or isinstance(exc, ssl.SSLError) or isinstance(getattr(exc, "original_exception", None), ssl.SSLError):
            return ErrorCode.SOURCE_TLS_FAILED
        return ErrorCode.SOURCE_UNREACHABLE if isinstance(exc, OSError) or number in (2003, 2006, 2013) else ErrorCode.SOURCE_FAILED


def certificate_names(certificate: Any, host: str) -> bool:
    """Whether a certificate is for this host, by its subject alternative names only, as browsers do."""
    import ipaddress

    from cryptography import x509

    try:
        names = certificate.to_cryptography().extensions.get_extension_for_class(x509.SubjectAlternativeName).value
    except x509.ExtensionNotFound:
        return False
    with contextlib.suppress(ValueError):
        return ipaddress.ip_address(host) in names.get_values_for_type(x509.IPAddress)
    host = host.lower()
    return any(n.lower() == host or (n.startswith("*.") and n[2:].lower() == host.partition(".")[2]) for n in names.get_values_for_type(x509.DNSName))


_TDS = threading.Lock()


def _prepare_tds(tls: str) -> Any:
    """python-tds 1.17.1 checks host names through a call that pyOpenSSL has removed, always verifies, and
    follows a server's redirect to any other address. All three are replaced before it is used."""
    import socket

    import pytds
    import pytds.tls
    from OpenSSL import SSL

    class NoDialling:
        """The socket module, except that the driver cannot open a connection of its own."""

        def __getattr__(self, name: str) -> Any:
            return getattr(socket, name)

        def create_connection(self, *_: Any, **__: Any) -> Any:
            raise ConnectionRefusedError("redirects are not followed")

    def context(cafile: str) -> Any:
        made = SSL.Context(SSL.TLS_CLIENT_METHOD)
        made.set_min_proto_version(SSL.TLS1_2_VERSION)
        made.set_max_proto_version(SSL.TLS1_2_VERSION)  # inside this protocol, 1.3 needs a mode the driver lacks
        made.load_verify_locations(cafile=cafile)
        made.set_verify(SSL.VERIFY_PEER if tls == "verify" else SSL.VERIFY_NONE, lambda *args: bool(args[4]) or tls != "verify")
        return made

    pytds.socket = NoDialling()  # type: ignore[attr-defined]
    pytds.tls.create_context = context
    pytds.tls.validate_host = lambda cert, name: certificate_names(cert, name.decode())
    return pytds


class SQLServer(Database):
    """SQL Server has no read-only transaction, so the account's grants are what keeps it read-only."""

    ends = "[]"
    positions = {t: "decimal(38, 0)" for t in ("tinyint", "smallint", "int", "bigint")} | {
        t: t for t in ("date", "datetime", "smalldatetime", "datetime2", "datetimeoffset")}
    binary = frozenset({"binary", "varbinary", "image", "timestamp", "rowversion", "geography", "geometry", "hierarchyid", "sql_variant"})
    listing = f"""
        SELECT TOP {MOST_COLUMNS} TABLE_SCHEMA, TABLE_NAME, COLUMN_NAME, DATA_TYPE FROM INFORMATION_SCHEMA.COLUMNS
         WHERE (%s = '' OR (TABLE_SCHEMA = %s AND TABLE_NAME = %s)) ORDER BY TABLE_SCHEMA, TABLE_NAME, ORDINAL_POSITION"""  # noqa: S608  a fixed number
    styles = {"float": ("nvarchar(60)", 3), "real": ("nvarchar(60)", 3), "date": ("nvarchar(40)", 23)} | {
        t: ("nvarchar(40)", 126) for t in ("datetime", "smalldatetime", "datetime2", "datetimeoffset")}

    def open(self, target: Target, login: Login) -> Any:
        with ca_file(login) as ca, _TDS:  # the replacements hold for the whole process, so one connects at a time
            pytds = _prepare_tds(login.tls)
            return pytds.connect(
                dsn=target.host, port=target.port, database=login.database, user=login.username, password=login.password, sock=target.dial(),
                cafile=None if login.tls == "off" else ca, validate_host=login.tls == "verify", login_timeout=CONNECT_SECONDS, timeout=STATEMENT_SECONDS,
                appname="dataflowai-import", autocommit=False,
            )

    def text(self, column: Column, name: str) -> str:
        if column.type in self.styles:
            kind, style = self.styles[column.type]
            return f"CONVERT({kind}, {name}, {style})"
        if column.type in ("money", "smallmoney"):
            name = f"CAST({name} AS decimal(19, 4))"
        return f"LEFT(CAST({name} AS nvarchar(max)), {CELL})"

    def code_of(self, exc: Exception) -> ErrorCode:
        words, kind = str(exc), type(exc)
        if kind.__module__.startswith("OpenSSL") or "ertificate" in words or "encryption" in words:
            return ErrorCode.SOURCE_TLS_FAILED
        number = getattr(exc, "number", None) or getattr(exc, "msg_no", None)
        if number == 4060:
            return ErrorCode.SOURCE_NOT_FOUND
        if kind.__name__ == "LoginError" or number == 18456:
            return ErrorCode.SOURCE_LOGIN_FAILED
        if number == 208:
            return ErrorCode.SOURCE_NOT_FOUND
        return ErrorCode.SOURCE_UNREACHABLE if isinstance(exc, OSError) else ErrorCode.SOURCE_FAILED


DATABASES: dict[str, Callable[[Target, Login], Database]] = {"postgresql": PostgreSQL, "mysql": MySQL, "sqlserver": SQLServer}
