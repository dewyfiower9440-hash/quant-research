"""Resource gate of research processes (plan §8: one worker <= 2 GB).

Shared by tools/run_backtest.py and tools/run_director.py so both pause (never fail) when the host is busy.
"""

from __future__ import annotations

import shutil
from collections.abc import Callable
from pathlib import Path

from quant_research.adapters.jobhost import memory_sample
from quant_research.bulk.guard import GB, Limits, Sample, resource_gate


def research_gate(data_root: Path, *, max_process_mem: int = 2 * GB) -> Callable[[], tuple[bool, str]]:
    limits = Limits(max_process_mem=max_process_mem)

    def gate() -> tuple[bool, str]:
        mem = memory_sample()
        sample = Sample(shutil.disk_usage(data_root).free, 0, mem["available_ram"], mem["private"])
        return resource_gate(sample, limits)

    return gate
