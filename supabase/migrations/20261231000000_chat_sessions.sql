-- Chat session snapshots private to the server role (never store confirmation IDs or tokens).
create table twiggy_private.chat_sessions (
    customer_id uuid primary key,
    state jsonb not null,
    updated_at timestamptz not null default now()
);

create index chat_sessions_updated_at_idx on twiggy_private.chat_sessions (updated_at);

alter table twiggy_private.chat_sessions enable row level security;
