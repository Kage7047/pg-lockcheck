# A real migration: NudgeLink 102

`setup.sql` is the `leads` table from NudgeLink's schema at revision 101 (types, indexes, constraints, trigger),
with `clients` and `linkedin_accounts` cut down to their keys, and 1M synthetic leads. `lead_ids` lets a writer
pick a random lead through an index.

```bash
W="update leads set relevance_score = relevance_score + 1 where id = (select id from lead_ids where n = (select 1 + (random() * 999999)::int))"
pg-lockcheck examples/nudgelink/102_as_written.sql --setup examples/nudgelink/setup.sql --write "$W"
pg-lockcheck examples/nudgelink/102_rewrite.sql   --setup examples/nudgelink/setup.sql --write "$W"
```

Measured on Postgres 16.16 in a `postgres:16` container (`--shm-size=1g`: the default 64 MB is too small for
`vacuum analyze` on 1M rows).
