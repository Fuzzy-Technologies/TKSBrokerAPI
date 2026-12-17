"""Exercise the actual checkout defaults in concurrent, socket-disabled pytest sessions."""

import os
import shutil
import subprocess
import sys
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
PROBE = '''import os
from pathlib import Path

import pytest


@pytest.mark.parametrize("case", range(12))
def test_PrivateCache(case, tmp_path, monkeypatch, worker_id):
    """Reuse the same cache name and reject duplicate scheduling."""

    assert "PROBE_CASE" not in os.environ
    if worker_id != "master":
        for name in ("OPENBLAS_NUM_THREADS", "MKL_NUM_THREADS", "OMP_NUM_THREADS", "NUMBA_NUM_THREADS",
                     "VECLIB_MAXIMUM_THREADS", "NUMEXPR_NUM_THREADS"):
            assert os.environ[name] == "1"

    monkeypatch.setenv("PROBE_CASE", str(case))
    monkeypatch.chdir(tmp_path)
    cache = Path("dump.json")
    assert not cache.exists()
    cache.write_text(str(case), encoding="utf-8")
    result = Path(os.environ["PROBE_OUTPUT"]) / str(case)

    with result.open("x", encoding="utf-8") as output:
        output.write(f"{worker_id} {os.getpid()} {tmp_path}")
'''


def PytestEnvironment() -> dict[str, str]:
    """Prevent a parent pytest session from configuring the child controller."""

    environment = dict(os.environ)

    for key in ("PYTHONPATH", "PYTHONHOME", "PYTEST_ADDOPTS", "PROBE_CASE", "PYTEST_XDIST_WORKER",
                "PYTEST_XDIST_WORKER_COUNT", "PYTEST_XDIST_TESTRUNUID"):
        environment.pop(key, None)

    return environment


def test_ParallelCheckoutIsolation(tmp_path: Path) -> None:
    """Compare two simultaneous default sessions with the serial override."""

    tests = tmp_path / "tests"
    tests.mkdir()
    shutil.copyfile(ROOT / "pytest.ini", tmp_path / "pytest.ini")
    shutil.copyfile(ROOT / "tests/conftest.py", tests / "conftest.py")
    (tests / "test_probe.py").write_text(PROBE, encoding="utf-8")

    def Run(name: str) -> set[str]:
        """Record one distinct cache directory per scheduled case."""

        output = tmp_path / name
        output.mkdir()
        # Exercise the CPU cap even when the runner advertises more workers.
        environment = dict(PytestEnvironment(), PROBE_OUTPUT=str(output), PYTEST_XDIST_AUTO_NUM_WORKERS="5")

        options = {"serial": ["-n", "0", "tests"], "debug": ["--trace", "tests"]}.get(name, [])
        serial = name in ("serial", "debug")
        result = subprocess.run(
            [sys.executable, "-I", "-X", "cpu_count=2", "-m", "pytest", "-q", "--disable-socket",
             "-p", "no:cacheprovider", *options],
            cwd=tmp_path, env=environment, capture_output=True, text=True, timeout=60,
            input="continue\n" * 12 if name == "debug" else None,
        )
        assert result.returncode == 0, result.stdout + result.stderr
        records = [path.read_text(encoding="utf-8").split(" ", 2) for path in output.iterdir()]
        assert {path.name for path in output.iterdir()} == {str(case) for case in range(12)}
        assert {worker for worker, _, _ in records} == ({"master"} if serial else {"gw0", "gw1"})
        assert len({pid for _, pid, _ in records}) == (1 if serial else 2)

        return {directory for _, _, directory in records}

    serial = Run("serial")
    debug = Run("debug")

    with ThreadPoolExecutor(max_workers=2) as pool:
        first, second = pool.map(Run, ("first", "second"))

    assert len(serial | debug | first | second) == 48


def test_BenchmarksRequireSerialExecution(tmp_path: Path) -> None:
    """Reject explicit worker targets and accept the serial override."""

    shutil.copyfile(ROOT / "tests/conftest.py", tmp_path / "conftest.py")
    (tmp_path / "test_performance.py").write_text('''import pytest


@pytest.mark.performance
def test_ExecutesInMainProcess(worker_id):
    """Run the benchmark in the main pytest process."""

    assert worker_id == "master", "A distributed worker executed the benchmark"
''', encoding="utf-8")
    environment = PytestEnvironment()
    command = [sys.executable, "-I", "-m", "pytest", "-q", "--disable-socket", "--run-performance",
               "--dist", "load", "--tx", "2*popen", "test_performance.py"]
    distributed = subprocess.run(command, cwd=tmp_path, env=environment, capture_output=True, text=True, timeout=60)

    assert distributed.returncode == 4, distributed.stdout + distributed.stderr
    assert "Run performance checks in isolation with -n 0" in distributed.stderr

    serial = subprocess.run([*command, "-n", "0"], cwd=tmp_path, env=environment, capture_output=True, text=True,
                            timeout=60)

    assert serial.returncode == 0, serial.stdout + serial.stderr
