-- Supabase / Postgres schema for IDX screener signals.
-- Unique (ticker, signal_date) prevents duplicate inserts in the same session.

create table if not exists stock_signals (
  id bigint generated always as identity primary key,
  signal_date date not null,
  ticker text not null,
  tier integer,
  close_price numeric,
  ma10 numeric,
  ma20 numeric,
  sar_value numeric,
  rsi14 numeric,
  vol_ratio numeric,
  ai_summary text,
  created_at timestamptz not null default now(),
  unique (ticker, signal_date)
);

create index if not exists stock_signals_signal_date_idx
  on stock_signals (signal_date desc);

create index if not exists stock_signals_ticker_idx
  on stock_signals (ticker);
