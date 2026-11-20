"""Shared harness constants (no I/O, signals, or executors)."""

from domain import WORKLOADS as WORKLOADS
from domain import Workload

PRIMARY_WORKLOAD = Workload.ONE.value
LEGACY_WORKLOADS = ("one", "ten", "token")
SERIES_BLOCKS = 30
RATIO_MIN_VERIFIED = SERIES_BLOCKS - 1
DEADLINE = 120
DEADLINE_MS = DEADLINE * 1000
WARM_RUNS = 3
EXEC_PROBE_RUNS = 5
BURST_DEADLINE = 180
ARTIFACT_KEY = {"tesser": "snapshot", "modal": "image", "e2b": "template", "namespace": "image"}
