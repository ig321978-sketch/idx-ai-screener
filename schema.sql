-- Supabase / Postgres schema for IDX short-term momentum signals.
-- Unique (signal_date, ticker) prevents duplicate inserts in the same session.

create table if not exists stock_signals (
  id bigint generated always as identity primary key,
  signal_date date not null,
  ticker text not null,
  category text,
  tier integer,
  close_price numeric,
  pct_change numeric,
  ema5 numeric,
  ema10 numeric,
  ma20 numeric,
  sar_value numeric,
  rsi14 numeric,
  close_strength_pct numeric,
  vol_ratio_10 numeric,
  tx_value_bn numeric,
  ai_recommendation text,
  ai_summary text,
  created_at timestamptz not null default now(),
  unique (signal_date, ticker)
);

-- Expand an existing table created by a previous schema.
alter table stock_signals add column if not exists category text;
alter table stock_signals add column if not exists pct_change numeric;
alter table stock_signals add column if not exists ema5 numeric;
alter table stock_signals add column if not exists ema10 numeric;
alter table stock_signals add column if not exists close_strength_pct numeric;
alter table stock_signals add column if not exists vol_ratio_10 numeric;
alter table stock_signals add column if not exists tx_value_bn numeric;
alter table stock_signals add column if not exists ai_recommendation text;

create unique index if not exists stock_signals_signal_date_ticker_uidx
  on stock_signals (signal_date, ticker);

create index if not exists stock_signals_signal_date_idx
  on stock_signals (signal_date desc);

create index if not exists stock_signals_ticker_idx
  on stock_signals (ticker);

-- Open and closed holdings for the intraday exit monitor.
-- A ticker may appear only once while status is OPEN.

create table if not exists active_positions (
  id bigint generated always as identity primary key,
  ticker text not null,
  category text not null,
  buy_price numeric not null,
  buy_date date not null,
  sl_price numeric not null,
  tp1_price numeric not null,
  tp2_price numeric not null,
  highest_price numeric not null,
  tp1_notified boolean not null default false,
  tp2_notified boolean not null default false,
  last_alert_type text,
  last_alert_at timestamptz,
  status text not null default 'OPEN',
  created_at timestamptz not null default now(),
  updated_at timestamptz not null default now(),
  constraint active_positions_status_chk check (status in ('OPEN', 'CLOSED')),
  constraint active_positions_category_chk check (category in ('BLUECHIP', 'MIDCAP_AGGRESSIVE'))
);

create unique index if not exists active_positions_open_ticker_uidx
  on active_positions (ticker)
  where status = 'OPEN';

create index if not exists active_positions_status_idx
  on active_positions (status);

create index if not exists active_positions_ticker_idx
  on active_positions (ticker);
