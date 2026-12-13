"""Run the offline suite with ``python -m pytest -q --disable-socket /path/to/checkout/tests``.

Install the project's development requirements and pytest-socket first. Add
``--run-performance -m performance`` to run only the performance checks.
"""

import pytest


def pytest_addoption(parser):
    """Expose the opt-in switch for elapsed-time assertions."""

    parser.addoption(
        "--run-performance",
        action="store_true",
        help="run performance tests, which are skipped by default",
    )


def pytest_configure(config):
    """Register the marker even when only the tests are copied for wheel validation."""

    config.addinivalue_line("markers", "performance: measures runtime against a performance budget")


def pytest_collection_modifyitems(config, items):
    """Keep hardware-dependent thresholds out of the default offline regression run."""

    if config.getoption("--run-performance"):
        return

    skip_performance = pytest.mark.skip(reason="requires --run-performance")

    for item in items:
        if item.get_closest_marker("performance") is not None:
            item.add_marker(skip_performance)
