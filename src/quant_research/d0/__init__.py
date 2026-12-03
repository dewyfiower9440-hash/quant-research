"""D0 rolling-window collector: its own package and its own processes, apart from the T0 collector (`capture/`).

Nothing here imports `quant_research.capture`: a D0 fault must never stop T0. Run: `python -m quant_research.d0.cli`.
"""
