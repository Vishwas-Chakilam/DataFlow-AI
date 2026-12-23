"""Apply db/migrations in order, once each."""

from __future__ import annotations

import hashlib
import sys
from pathlib import Path

import psycopg

from .settings import settings
from .storage import storage

LOCK = 7_301_944


def apply(directory: Path) -> list[str]:
    applied = []
    with psycopg.connect(settings().database_url, autocommit=True) as conn:
        conn.execute("SELECT pg_advisory_lock(%s)", (LOCK,))
        conn.execute("CREATE TABLE IF NOT EXISTS schema_migrations (name text PRIMARY KEY, sha256 text NOT NULL, applied_at timestamptz NOT NULL DEFAULT now())")
        done = dict(conn.execute("SELECT name, sha256 FROM schema_migrations").fetchall())
        for path in sorted(directory.glob("*.sql")):
            sql = path.read_text(encoding="utf-8")
            digest = hashlib.sha256(sql.encode()).hexdigest()
            if path.name in done:
                if done[path.name] != digest:
                    raise RuntimeError(f"{path.name} changed after it was applied")
                continue
            with conn.transaction():
                conn.execute(sql)  # type: ignore[arg-type]
                conn.execute("INSERT INTO schema_migrations (name, sha256) VALUES (%s, %s)", (path.name, digest))
            applied.append(path.name)
    return applied


if __name__ == "__main__":
    names = apply(Path(sys.argv[1]))
    storage().ensure_bucket()
    print({"applied": names})
