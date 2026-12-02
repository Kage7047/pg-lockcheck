alter table orders add column seen_at timestamptz;
-- commit
alter table orders alter column seen_at set default clock_timestamp();
