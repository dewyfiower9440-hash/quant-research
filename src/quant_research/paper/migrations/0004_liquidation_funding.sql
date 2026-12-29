-- tradepath3a (ADR-093): the event engine's liquidation and funding cash flow in the paper ledger. Columns and a
-- table are added, nothing existing is rebuilt: old rows read null / 0, the journal and its hashes are untouched.
--
-- stop_state.liq_price: the liquidation price of the position the row describes (null = none placed yet);
-- stop_state.liq_evaluated_ns: the open time of the newest mark minute the liquidation check has read (a cursor,
-- moved without a journal entry, like evaluated_ns). The table is used for EVERY strategy from here on.
alter table stop_state add column liq_price real;
alter table stop_state add column liq_evaluated_ns integer;

-- a fill the paper process booked at a liquidation price because the mark reached it (never a quote order)
alter table fill add column liquidated integer not null default 0 check (liquidated in (0, 1));

-- one row per strategy, symbol and settlement: the cash flow -qty * price * rate (a long pays a positive rate).
-- price_source: 'mark' = the 1m mark open of the settlement's minute (the engine's first choice), 'record' = the
-- mark price the exchange's settlement record carries (the paper process's own fallback).
create table funding_payment (
    spec_hash text not null,
    symbol text not null,
    event_ns integer not null,
    rate real not null,
    price real not null,
    price_source text not null check (price_source in ('mark', 'record')),
    qty real not null,
    amount real not null,
    booked_ns integer not null,
    primary key (spec_hash, symbol, event_ns)
);
create trigger funding_payment_immutable before update on funding_payment
begin select raise(abort, 'funding payments are immutable'); end;
create trigger funding_payment_no_delete before delete on funding_payment
begin select raise(abort, 'funding payments are never deleted'); end;
