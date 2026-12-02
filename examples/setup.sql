create table customers (id int primary key);
insert into customers select generate_series(1, 1000);
create table orders (
  id bigint primary key,
  customer_id int not null,
  total numeric not null,
  created_at timestamptz not null default now()
);
insert into orders select i, 1 + i % 1000, i % 100, now() from generate_series(1, 1000000) i;
