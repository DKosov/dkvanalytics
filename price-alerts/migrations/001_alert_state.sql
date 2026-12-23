create table if not exists alert_state (
  id integer primary key,
  address text not null default '',
  rules jsonb not null default '[]'::jsonb,
  hot jsonb not null default '{}'::jsonb
);

insert into alert_state (id, address, rules)
values (1, '', '[]'::jsonb)
on conflict (id) do nothing;

create table if not exists alert_log (
  id text primary key,
  rule_id text not null,
  time_ms bigint not null,
  ticker text not null,
  message text not null,
  value double precision not null,
  threshold double precision not null
);
