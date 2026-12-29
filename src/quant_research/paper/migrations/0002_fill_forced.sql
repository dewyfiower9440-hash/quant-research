-- tradepath2c (ADR-091): a fill the paper process booked without a quote, closing a position that had to be closed
-- (a dead bar, a symbol that left the universe) at the last close it knew, for the backtest's forced-exit cost.
-- A column is added, nothing is rebuilt: old fills read 0, the journal and its hashes are untouched, and the
-- triggers that keep `fill` immutable stay as they are.
alter table fill add column forced integer not null default 0 check (forced in (0, 1));
