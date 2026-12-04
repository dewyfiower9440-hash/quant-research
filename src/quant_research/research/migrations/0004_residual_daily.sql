-- ADR-057 (T1-3): the residual daily series of a run against the equal-weight market of its universe (one beta
-- over the span); the pooled residual SR of the cross step joins two of them. Null on rows written before.
alter table backtest_run add column resid_daily blob;
