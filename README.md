# pg-lockcheck

[![ci](https://github.com/Kage7047/pg-lockcheck/actions/workflows/ci.yml/badge.svg)](https://github.com/Kage7047/pg-lockcheck/actions/workflows/ci.yml)

Does this Postgres migration block writes? Linters answer from rules. pg-lockcheck measures it. It runs the
migration on a throwaway server holding your schema and data, while writers hammer the table, and reports how
long any write sat waiting for a lock.

```bash
pg-lockcheck migration.sql --setup examples/setup.sql \
  --write "update orders set total = total + 1 where id = (select 1 + (random() * 2999999)::int)"
```

```json
{ "migration_seconds": 1.328, "max_lock_wait_seconds": 0.0, "writes": 15030, "blocks_writes": false }
```

Exit code: 0 safe, 1 blocks writes, 2 no verdict: the migration failed (for example on `lock_timeout`),
the `--hold` query failed, or no write ever succeeded. A check that did not run is never reported as safe.

## What it measured

`examples/setup.sql` creates an `orders` table of 3M rows. Four writers update random orders throughout. A
migration "blocks writes" when any write waits on a lock for more than 0.1 s (`--max-lock-wait`).

| migration | long transaction already open | longest lock wait for a write | migration took | verdict |
|---|---|---|---|---|
| `create index` | no | 2.73 s | 2.98 s | blocks writes |
| `create index concurrently` | no | 0.00 s | 10.61 s | safe |
| `add column ... default clock_timestamp()` | no | 16.76 s | 16.85 s | blocks writes: a volatile default rewrites the table |
| `add column`, then `set default` | no | 0.00 s | 1.89 s | safe |
| `add foreign key` | no | 0.77 s | 0.80 s | blocks writes while it validates |
| `add foreign key ... not valid` + `validate`, **one transaction** | no | 0.83 s | 0.87 s | blocks writes |
| `add foreign key ... not valid` + `validate`, **two transactions** | no | 0.00 s | 2.22 s | safe |
| `add column` (no default) | no | 0.00 s | 1.31 s | safe |
| `add column` (no default) | **yes** | 2.99 s | 3.01 s | blocks writes |
| `set lock_timeout = '50ms'` + `add column` | **yes** | 0.04 s | 0.06 s | safe: the migration fails fast, retry later |
| `alter column ... type bigint` | no | 15.80 s | 18.69 s | blocks writes: no safe one-step version |

Two rows are what rule-based checks miss:

1. **The safe foreign-key pattern is only safe in two transactions.** `NOT VALID` then `VALIDATE` is the
   textbook fix. Run in one transaction, as many migration tools run a file, the first statement's lock is
   held through the whole validation, and writes block anyway. A line `-- commit` in the migration file
   splits it into separate transactions, so you can measure both.
2. **"Instant" is not instant if a long transaction is open.** `add column` without a default changes only
   the catalog and takes no lock wait at all on its own. But it needs an `ACCESS EXCLUSIVE` lock. If a report query or a `pg_dump`
   holds the table open, the `ALTER` waits for it, and every write queues behind the `ALTER`. A 3-second
   report became a 3-second write outage. `--hold "select count(*) from orders"` reproduces it, and
   `lock_timeout` is the fix: the migration fails in 50 ms instead, and you retry it.

## On a real migration

I ran it on a migration from [NudgeLink](https://nudgelink.co), the product I build. Migration 102 adds an
assignee column to `leads`, with a foreign key and an index, in one Alembic transaction. It had already shipped.
The setup is the real `leads` schema (dumped from a throwaway database migrated to the revision before) with
1M synthetic rows, no production data. Four writers update random leads throughout
([`examples/nudgelink/`](examples/nudgelink/)).

| migration | longest lock wait for a write | migration took | verdict |
|---|---|---|---|
| as shipped: `add column` + `add foreign key` + `create index`, one transaction | 16.17 s | 16.19 s | blocks writes |
| `add column` + FK `not valid`, then `validate`, then `create index concurrently` | 0.00 s | 44.43 s | safe |

Three things the measurement showed that review of the migration did not:

1. **`lock_timeout` did not help.** The migration set `lock_timeout = '20s'`, which sounds protective. It only
   limits how long the migration waits to get a lock, not how long it holds one. The index build held it for 16 s.
2. **The column lock is held until commit.** `add column` is instant on its own, but its `ACCESS EXCLUSIVE` lock
   lasts until the transaction ends, so in one transaction with the index build, reads of `leads` stop too.
   (The tool samples writes only. This part is how Postgres locks work, not something this run measured.)
3. **The safe version takes 2.7 times longer and nobody notices.** The rewrite is slower end to end, and every write
   kept going. The same codebase already did this right in an earlier migration on `messages`, so the fix is a
   rule that every migration follows, not knowledge someone has.

## How it measures

- Writers run your `--write` statement in a loop (`--writers 4`), each on its own connection.
- A sampler polls `pg_stat_activity` every 10 ms for writers whose `wait_event_type` is `Lock`, and keeps
  the longest wait. That is the verdict. Plain write latency also includes CPU and disk noise, so it is
  reported (`max_write_seconds`) but not judged.
- With `--hold SQL`, a transaction runs that query first and stays open for `--hold-seconds`.
- The server listens on a Unix socket only and is deleted afterwards.

One trap found while building this: the first write statement used `where id = 1 + (random() * 2999999)::int`.
`random()` is volatile, so Postgres evaluated it per row and scanned the whole table for every "single-row"
update. Every migration then looked like it blocked. A scalar subquery draws one id and uses the index.

## Limits

- The verdict is only as good as your `--setup` data. Lock behaviour depends on the table size: the
  same `create index` blocks for milliseconds on 10k rows and for minutes on 100M. Generate data at
  production scale, or restore a sanitized copy.
- It measures one migration on one table's writes. Reads blocked by `ACCESS EXCLUSIVE` are not sampled yet.
- Tested on Postgres 16 and 17. The first CI run on 17 showed the scale point above: on a fast runner the
  one-transaction foreign key validated 1M rows in 0.1 s, under the budget. The catalogue now uses 3M rows.

## Development

```bash
uv venv && uv pip install -e ".[dev]"
PG_LOCKCHECK_PG_BIN=/usr/lib/postgresql/16/bin pytest -v   # starts a real Postgres with 3M rows
python tests/test_catalogue.py                             # prints the table above
ruff check . && ruff format --check . && mypy
```
