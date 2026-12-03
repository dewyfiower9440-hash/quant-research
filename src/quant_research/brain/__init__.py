"""Research brain parts built beside the funnel (v3.1 track B, 2026-12-01).

Design: working/2026-11-27-research-brain-review.md.

Pure decision / bookkeeping code with no I/O except the thin writers named as such. Nothing here reads holdout data,
changes the funnel, or decides a threshold on its own: every threshold is an argument without a default, to be
pre-registered (ADR) after the V0'/V1 measurement.
"""
