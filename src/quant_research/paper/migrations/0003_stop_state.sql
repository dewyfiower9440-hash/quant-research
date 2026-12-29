-- tradepath2d (ADR-092): what the stop rules of the event engine keep per position, per strategy and symbol:
-- the side and entry of the position it holds (read again from the fills at every decision: the fills are the
-- truth), its ATR stop price, whether a stop has fired and the position is still to be closed (`stop_hit`), the
-- side that may not be entered again until the signal changes (`blocked`), and the newest decision the rules
-- were applied at (`evaluated_ns`: a cursor, moved without a journal entry; every other change is journaled as a
-- `note` with ref `stop:<spec_hash>:<symbol>`). A table is added, nothing existing is touched.
create table stop_state (
    spec_hash text not null,
    symbol text not null,
    side integer not null check (side in (-1, 0, 1)),
    entry_decision_ns integer,
    entry_price real,
    stop_price real,
    stop_hit integer not null default 0 check (stop_hit in (0, 1)),
    blocked integer not null default 0 check (blocked in (-1, 0, 1)),
    evaluated_ns integer not null,
    updated_ns integer not null,
    primary key (spec_hash, symbol)
);
