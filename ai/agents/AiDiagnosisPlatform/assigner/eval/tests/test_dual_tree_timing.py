"""离线比较双树串行和并行判域的耗时。"""

from time import perf_counter

from ai.agents.AiDiagnosisPlatform.assigner.tests.test_dual_tree_perf import (
    _run_parallel_domains,
)


def test_parallel_domains_are_faster_than_serial():
    started = perf_counter()
    _run_parallel_domains(False, delay=0.15)
    serial_seconds = perf_counter() - started

    started = perf_counter()
    _run_parallel_domains(True, delay=0.15)
    parallel_seconds = perf_counter() - started

    assert serial_seconds > 0.65
    assert parallel_seconds < serial_seconds * 0.6
