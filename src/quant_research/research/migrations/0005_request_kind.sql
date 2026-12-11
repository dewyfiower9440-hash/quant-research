-- P14 = B (c3reg, 2026-12-12; ADR-081 addendum): every validation request states what it is, so the validator
-- reads a cell's top-M from the request's fold only for a cell request and never guesses the kind from a string.
-- 'cell' = the own S3 of a campaign cell (fold <run id>:<cell key>:<pull>); 'precheck' = anything else (judged on
-- all members of the universe). Null on rows written before (none in production at the migration): refused.
alter table validation_request add column kind text check (kind is null or kind in ('cell', 'precheck'));
