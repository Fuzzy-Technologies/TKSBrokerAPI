"""Exercise the release handoff using local files and no registry credentials."""

import hashlib
import json
import runpy
import sys
from pathlib import Path

import pytest

SCRIPT = Path(__file__).resolve().parents[1] / ".github" / "scripts" / "release_receipt.py"
WHEEL = "tksbrokerapi-2.0.281-py3-none-any.whl"
SOURCE = "tksbrokerapi-2.0.281.tar.gz"
IMAGE = "release-image.tar"


@pytest.fixture
def release(tmp_path, monkeypatch):
    """Prepare a synthetic build and run each step with isolated job outputs."""

    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("GITHUB_SHA", "a" * 40)
    monkeypatch.setenv("GITHUB_RUN_ID", "123")
    monkeypatch.setenv("RELEASE_VERSION", "2.0.281")
    monkeypatch.setenv("GITHUB_OUTPUT", "outputs")
    monkeypatch.delenv("EXPECTED_RECEIPT", raising=False)
    Path("dist").mkdir()
    Path("dist", WHEEL).write_bytes(b"wheel")
    Path("dist", SOURCE).write_bytes(b"source")
    Path(IMAGE).write_bytes(b"container")

    def Run(action):
        """Run each job with the corresponding local image path and summary."""

        monkeypatch.setenv("GITHUB_STEP_SUMMARY", action + ".md")
        image = Path(IMAGE) if action == "record" else Path("download", IMAGE)
        monkeypatch.setattr(sys, "argv", [str(SCRIPT), action, str(image)])
        runpy.run_path(str(SCRIPT), run_name="__main__")

    Run("record")
    receipt = Path("outputs").read_text().strip().removeprefix("receipt=")
    monkeypatch.setenv("EXPECTED_RECEIPT", receipt)
    Path("download").mkdir()
    Path(IMAGE).rename(Path("download", IMAGE))

    return Run, receipt


def test_RecordAndVerify(release):
    """Keep the original commit and all checksums available after an interrupted release."""

    run, receipt = release
    run("verify")
    assert json.loads(receipt) == {
        "schema": 1,
        "version": "2.0.281",
        "run_id": "123",
        "commit": "a" * 40,
        "sha256": {
            WHEEL: hashlib.sha256(b"wheel").hexdigest(),
            SOURCE: hashlib.sha256(b"source").hexdigest(),
            IMAGE: hashlib.sha256(b"container").hexdigest(),
        },
    }, "The release record lost its source identity or one of the checked file hashes"

    for step in ("record", "verify"):
        assert receipt in Path(step + ".md").read_text(), "Recovery requires evidence outside the release directory"


@pytest.mark.parametrize("filename", [f"dist/{WHEEL}", f"dist/{SOURCE}", f"download/{IMAGE}", "dist/extra.whl"])
def test_RejectChangedFiles(release, filename):
    """Detect replacements with identical names as well as added distributions."""

    run, receipt = release
    Path(filename).write_bytes(b"replacement")

    with pytest.raises(ValueError):
        run("verify")

    assert not Path("verify.md").exists(), "Verification was reported before checking the release files"
    assert receipt in Path("record.md").read_text(), "A failed verification overwrote the recorded build"


@pytest.mark.parametrize(("key", "value"), [
    ("GITHUB_RUN_ID", "124"),
    ("GITHUB_SHA", "b" * 40),
    ("GITHUB_SHA", "a" * 7),
    ("RELEASE_VERSION", "2.0.dev281"),
    ("RELEASE_VERSION", "2.0.282"),
    ("EXPECTED_RECEIPT", ""),
])
def test_RejectUnrelatedBuild(release, monkeypatch, key, value):
    """Reject a missing reference or a valid file set from another revision or run."""

    run, _ = release
    monkeypatch.setenv(key, value)

    with pytest.raises(ValueError):
        run("verify")


@pytest.mark.parametrize("filename", [f"dist/{WHEEL}", f"dist/{SOURCE}", f"download/{IMAGE}"])
def test_RejectEmptyInputs(release, filename):
    """Truncated artifacts must never serve as a new checked reference."""

    run, _ = release
    Path("download", IMAGE).rename(IMAGE)
    path = Path(IMAGE) if filename.endswith(IMAGE) else Path(filename)
    path.write_bytes(b"")
    previous = Path("outputs").read_bytes()

    with pytest.raises(ValueError, match="nonempty"):
        run("record")

    assert Path("outputs").read_bytes() == previous, "An empty file became the trusted build output"
