"""The catalogue: common migrations and their safe rewrites, measured on 3M rows under write load.

Run `python tests/test_catalogue.py` to print the table in the README.
"""

from __future__ import annotations

import contextlib
import itertools
import os
import shutil
from collections.abc import Iterator
from pathlib import Path

import psycopg
import pytest

from pg_lockcheck.check import Result, cluster, measure

EXAMPLES = Path(__file__).parent.parent / "examples"
# the subquery draws one random id, so the update uses the primary key; a bare random() scans every row
WRITE = "update orders set total = total + 1 where id = (select 1 + (random() * 2999999)::int)"
HOLD = "select count(*) from orders"  # a report query, still in its transaction when the migration starts

# (migration file, a long transaction already open?, blocks writes?)
CASES = [
    ("index.sql", False, True),
    ("index-concurrently.sql", False, False),
    ("add-column-volatile-default.sql", False, True),
    ("add-column-then-default.sql", False, False),
    ("fk.sql", False, True),
    ("fk-not-valid-one-transaction.sql", False, True),
    ("fk-not-valid-then-validate.sql", False, False),
    ("add-column.sql", False, False),
    ("add-column.sql", True, True),
    ("add-column-lock-timeout.sql", True, False),
    ("column-type.sql", False, True),
]
_ids = itertools.count()


def pg_bin() -> Path:
    found = os.environ.get("PG_LOCKCHECK_PG_BIN") or shutil.which("initdb")
    if not found:
        pytest.fail("set PG_LOCKCHECK_PG_BIN to a directory with initdb and pg_ctl")
    return Path(found) if Path(found).is_dir() else Path(found).parent


@contextlib.contextmanager
def base_server() -> Iterator[str]:
    """A throwaway server holding the 3M-row `base` database that every case copies."""
    with cluster(pg_bin()) as dsn:
        with psycopg.connect(dsn, autocommit=True) as conn:
            conn.execute("create database base")
        with psycopg.connect(dsn.replace("dbname=postgres", "dbname=base"), autocommit=True) as conn:
            conn.execute((EXAMPLES / "setup.sql").read_text())  # type: ignore[arg-type]
            conn.execute("vacuum analyze")
        yield dsn


@pytest.fixture(scope="session")
def server() -> Iterator[str]:
    with base_server() as dsn:
        yield dsn


def run_case(server: str, migration: str, hold: bool) -> Result:
    db = f"case{next(_ids)}"
    with psycopg.connect(server, autocommit=True) as conn:
        conn.execute(f"create database {db} template base")  # a fresh 3M-row copy for every case
        try:
            return measure(
                server.replace("dbname=postgres", f"dbname={db}"),
                (EXAMPLES / "migrations" / migration).read_text(),
                WRITE,
                hold_sql=HOLD if hold else None,
            )
        finally:
            conn.execute(f"drop database {db} with (force)")


@pytest.mark.parametrize(("migration", "hold", "blocks"), CASES)
def test_catalogue(server: str, migration: str, hold: bool, blocks: bool) -> None:
    result = run_case(server, migration, hold)
    assert result.blocks_writes is blocks, result
    assert result.writes > 0


def test_lock_timeout_fails_fast_instead_of_queueing_writes(server: str) -> None:
    result = run_case(server, "add-column-lock-timeout.sql", hold=True)
    assert result.migration_error is not None
    assert "lock timeout" in result.migration_error
    assert result.migration_seconds < 1  # failed in ~50 ms; retry it later


def test_the_lock_queue_stall_lasts_as_long_as_the_open_transaction(server: str) -> None:
    result = run_case(server, "add-column.sql", hold=True)
    assert result.migration_error is None
    assert result.max_lock_wait_seconds > 2.5  # the 3 s report query, plus the ALTER, decide how long writes wait


def test_a_failed_hold_query_gives_no_verdict(server: str) -> None:
    with pytest.raises(RuntimeError, match="hold query failed"):
        measure(server, "select 1", "select 1", hold_sql="select * from no_such_table", settle_seconds=0.1)


def test_a_broken_write_statement_gives_no_verdict(server: str) -> None:
    with pytest.raises(RuntimeError, match="no write succeeded"):
        measure(server, "select 1", "insert into no_such_table values (1)", settle_seconds=0.1)


if __name__ == "__main__":
    with base_server() as dsn:
        print("| migration | long transaction open | longest lock wait for a write | migration took | verdict |")
        print("|---|---|---|---|---|")
        for migration, hold, _ in CASES:
            r = run_case(dsn, migration, hold)
            verdict = "blocks writes" if r.blocks_writes else "safe"
            if r.migration_error:
                verdict += " (migration failed fast: retry later)"
            print(
                f"| `{migration}` | {'yes' if hold else 'no'} | {r.max_lock_wait_seconds:.2f} s | "
                f"{r.migration_seconds:.2f} s | {verdict} |"
            )
