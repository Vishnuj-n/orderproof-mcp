create schema twiggy_private;
revoke all on schema twiggy_private from public;

create table twiggy_private.evaluation_customers (
    token_digest bytea primary key,
    customer_id uuid not null unique,
    profile jsonb not null
);

create table twiggy_private.commerce_state (
    customer_id uuid primary key,
    state jsonb not null
);
