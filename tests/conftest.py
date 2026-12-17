"""Run the offline suite with ``python -m pytest -q --disable-socket /path/to/checkout/tests``.

Install the project's development requirements first. Add
``--run-performance -m performance`` to run only the performance checks.
"""

import os
from pathlib import Path

import pytest


def pytest_addoption(parser):
    """Expose the opt-in switch for elapsed-time assertions."""

    parser.addoption(
        "--run-performance",
        action="store_true",
        help="run performance tests, which are skipped by default",
    )


@pytest.hookimpl(tryfirst=True)
def pytest_cmdline_main(config):
    """Choose workers for full runs before xdist creates its process pool."""

    options = config.option

    # xdist invokes this hook again in each worker after resetting its -n option.
    if hasattr(config, "workerinput") or "PYTEST_XDIST_WORKER" in os.environ:
        return

    if not hasattr(options, "numprocesses") or options.collectonly:
        return

    if options.run_performance:
        has_distributed_targets = (
            options.numprocesses is None and options.tx and (options.distload or options.dist != "no")
        )

        if options.numprocesses or has_distributed_targets:
            raise pytest.UsageError("Run performance checks in isolation with -n 0")

    limit = min(4, os.process_cpu_count() or 1)

    if options.numprocesses is None:
        if limit == 1 or options.run_performance or options.keyword or options.markexpr or options.tx:
            return

        # Interactive debugging requires access to the terminal in the main process.
        if options.usepdb or options.trace or options.capture == "no":
            return

        # pytest-cov chooses its controller earlier. Coverage jobs request -n auto explicitly.
        if getattr(options, "cov_source", None):
            return

        suite = Path(__file__).resolve().parent

        if not any(Path(arg).resolve() == suite for arg in config.args):
            return

        options.numprocesses = "auto"

    if options.numprocesses == "auto" and options.maxprocesses is None:
        options.maxprocesses = limit

    if options.numprocesses and options.dist == "no":
        options.dist = "worksteal"

    if options.maxworkerrestart is None:
        options.maxworkerrestart = 0


def pytest_configure(config):
    """Register suite markers and keep worker-local numerical pools bounded."""

    config.addinivalue_line("markers", "performance: measures runtime against a performance budget")
    config.addinivalue_line("markers", "full_catalog: use every instrument for aggregate and snapshot checks")

    if hasattr(config, "workerinput"):
        for name in ("OPENBLAS_NUM_THREADS", "MKL_NUM_THREADS", "OMP_NUM_THREADS", "NUMBA_NUM_THREADS",
                     "VECLIB_MAXIMUM_THREADS", "NUMEXPR_NUM_THREADS"):
            os.environ[name] = "1"


def pytest_collection_modifyitems(config, items):
    """Keep hardware-dependent thresholds out of the default offline regression run."""

    if config.getoption("--run-performance"):
        return

    skip_performance = pytest.mark.skip(reason="requires --run-performance")

    for item in items:
        if item.get_closest_marker("performance") is not None:
            item.add_marker(skip_performance)
