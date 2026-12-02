"""pg-lockcheck --setup schema.sql --write "update ..." migration.sql"""

from __future__ import annotations

import argparse
import dataclasses
import json
import os
import shutil
import sys
from pathlib import Path

import psycopg

from pg_lockcheck.check import cluster, measure


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="pg-lockcheck", description="Does this migration block writes? Measured.")
    parser.add_argument("migration", type=Path, help="SQL file; a line '-- commit' splits it into transactions")
    parser.add_argument("--setup", type=Path, required=True, help="SQL that creates the tables and fills them")
    parser.add_argument("--write", required=True, help="one write statement, run in a loop by every writer")
    parser.add_argument("--writers", type=int, default=4)
    parser.add_argument("--hold", help="SQL for a long transaction that is already open when the migration starts")
    parser.add_argument("--hold-seconds", type=float, default=3.0)
    parser.add_argument("--max-lock-wait", type=float, default=0.1, help="seconds a write may wait on a lock (0.1)")
    parser.add_argument("--pg-bin", help="directory with initdb and pg_ctl (or set PG_LOCKCHECK_PG_BIN)")
    args = parser.parse_args(argv)

    found = args.pg_bin or os.environ.get("PG_LOCKCHECK_PG_BIN") or shutil.which("initdb")
    if not found:
        parser.error("no Postgres binaries: pass --pg-bin or set PG_LOCKCHECK_PG_BIN")
    pg_bin = Path(found) if Path(found).is_dir() else Path(found).parent

    with cluster(pg_bin) as dsn:
        with psycopg.connect(dsn, autocommit=True) as conn:
            conn.execute(args.setup.read_text())
            conn.execute("vacuum analyze")
        try:
            result = measure(
                dsn,
                args.migration.read_text(),
                args.write,
                writers=args.writers,
                hold_sql=args.hold,
                hold_seconds=args.hold_seconds,
                limit_seconds=args.max_lock_wait,
            )
        except RuntimeError as e:  # the check could not run as asked: no verdict, never "safe"
            print(f"pg-lockcheck: {e}", file=sys.stderr)
            return 2
    print(json.dumps({**dataclasses.asdict(result), "blocks_writes": result.blocks_writes}, indent=2))
    if result.migration_error:
        print(f"pg-lockcheck: the migration failed: {result.migration_error}", file=sys.stderr)
        return 2
    return 1 if result.blocks_writes else 0


if __name__ == "__main__":
    sys.exit(main())
