"""Run a migration on a throwaway Postgres under write load, and time every write while it runs."""

from __future__ import annotations

import contextlib
import subprocess
import tempfile
import threading
import time
from collections.abc import Iterator
from dataclasses import dataclass
from pathlib import Path

import psycopg

WRITER = "pg-lockcheck-writer"
LOCK_WAIT = """
select coalesce(max(extract(epoch from clock_timestamp() - query_start)), 0)
from pg_stat_activity where application_name = %s and wait_event_type = 'Lock'
"""
COMMIT = "-- commit"  # a line by itself: the statements before and after it run in separate transactions


@contextlib.contextmanager
def cluster(pg_bin: Path) -> Iterator[str]:
    """A throwaway Postgres on a Unix socket only (no TCP), deleted afterwards. Yields a superuser DSN."""
    # under /tmp: a Unix socket path must fit in 107 bytes, and $TMPDIR can be longer
    with tempfile.TemporaryDirectory(prefix="lc-", dir="/tmp") as tmp:
        data = Path(tmp) / "data"
        subprocess.run(  # noqa: S603
            [pg_bin / "initdb", "-D", data, "-U", "check", "--auth=trust", "-E", "UTF8", "--no-sync"],
            check=True,
            capture_output=True,
        )
        opts = f"-c listen_addresses='' -c unix_socket_directories={tmp} -c fsync=off -c max_connections=50"
        subprocess.run(  # noqa: S603
            [pg_bin / "pg_ctl", "-D", data, "-w", "-o", opts, "-l", Path(tmp) / "log", "start"],
            check=True,
            capture_output=True,
        )
        try:
            yield f"host={tmp} user=check dbname=postgres"
        finally:
            subprocess.run([pg_bin / "pg_ctl", "-D", data, "-m", "immediate", "stop"], capture_output=True)  # noqa: S603


@dataclass
class Result:
    migration_seconds: float
    migration_error: str | None
    writes: int
    max_lock_wait_seconds: float  # the longest any write sat waiting for a lock: the stall the migration caused
    max_write_seconds: float  # the slowest write for any reason (lock, CPU, I/O): context, not the verdict
    failed_writes: int
    limit_seconds: float

    @property
    def blocks_writes(self) -> bool:
        return self.max_lock_wait_seconds > self.limit_seconds or self.failed_writes > 0


def measure(
    dsn: str,
    migration: str,
    write_sql: str,
    *,
    writers: int = 4,
    hold_sql: str | None = None,
    hold_seconds: float = 3.0,
    limit_seconds: float = 0.1,
    settle_seconds: float = 0.5,
) -> Result:
    """Time `write_sql` in a loop on `writers` connections while `migration` runs.

    With `hold_sql`, a transaction runs it first and stays open for `hold_seconds`: a long report or
    pg_dump that an "instant" ALTER has to queue behind, with every write queued behind the ALTER.
    """
    stop = threading.Event()
    latencies: list[float] = []
    errors: list[str] = []
    lock = threading.Lock()

    def writer() -> None:
        with psycopg.connect(dsn, autocommit=True, application_name=WRITER) as conn:
            while not stop.is_set():
                started = time.monotonic()
                try:
                    conn.execute(write_sql)
                except psycopg.Error as e:  # a failed write is an outage too: count it, keep writing
                    with lock:
                        errors.append(str(e).strip())
                    continue
                with lock:
                    latencies.append(time.monotonic() - started)

    lock_wait = [0.0]

    def sampler() -> None:
        # latency mixes lock waits with CPU and I/O noise; pg_stat_activity says which writes wait on a lock
        with psycopg.connect(dsn, autocommit=True) as conn:
            while not stop.is_set():
                row = conn.execute(LOCK_WAIT, (WRITER,)).fetchone()
                lock_wait[0] = max(lock_wait[0], float(row[0]) if row else 0.0)
                time.sleep(0.01)

    hold_error: list[str] = []

    def holder(ready: threading.Event) -> None:
        try:
            with psycopg.connect(dsn) as conn:  # one open transaction, committed when the block ends
                conn.execute(hold_sql)  # type: ignore[arg-type]
                ready.set()
                time.sleep(hold_seconds)
        except psycopg.Error as e:
            hold_error.append(str(e).strip())
            ready.set()

    threads = [threading.Thread(target=writer) for _ in range(writers)] + [threading.Thread(target=sampler)]
    for t in threads:
        t.start()
    try:
        time.sleep(settle_seconds)
        if hold_sql:
            ready = threading.Event()
            threads.append(threading.Thread(target=holder, args=(ready,)))
            threads[-1].start()
            ready.wait(10)
            if hold_error:  # without the open transaction the scenario did not happen: no verdict
                raise RuntimeError(f"the hold query failed, so the migration was not run: {hold_error[0]}")

        error = None
        started = time.monotonic()
        try:
            with psycopg.connect(dsn, autocommit=True) as conn:
                for step in migration.split(f"\n{COMMIT}\n"):
                    conn.execute(step)
        except psycopg.Error as e:
            error = str(e).strip()
        migration_seconds = time.monotonic() - started
        time.sleep(settle_seconds)
    finally:
        stop.set()
        for t in threads:
            t.join()
    if not latencies:  # every write failed, before the migration too: the write statement is broken
        raise RuntimeError(f"no write succeeded, so nothing was measured: {errors[0] if errors else 'no writes ran'}")

    return Result(
        migration_seconds=round(migration_seconds, 3),
        migration_error=error,
        writes=len(latencies),
        max_lock_wait_seconds=round(lock_wait[0], 3),
        max_write_seconds=round(max(latencies, default=0.0), 3),
        failed_writes=len(errors),
        limit_seconds=limit_seconds,
    )
