"""Manually check a local Linux image by full image ID. No registry or broker access.

Run python .github/scripts/check_docker_shell.py sha256:<64 hex digits>
after building a candidate with the offline terminal workspace and CLI.
"""

import argparse
import errno
import json
import os
import re
import subprocess
import sys
from pathlib import Path
from tempfile import TemporaryDirectory

_PRIVATE = "synthetic-credential-for-isolation-check"
_SNAPSHOT = {
    "version": 1, "name": "overview_snapshot", "extensions": {},
    "data": {
        "account_id": "fixture", "provider": "demo", "environment": "sandbox",
        "base_currency": "RUB", "nav": {"$decimal": "0"},
        "observed_at": {"$utc": "2026-12-12T00:00:00.000000Z"},
        "calendar": [], "orders": [], "positions": [], "source_ids": [],
    },
}


def _CheckSession(interrupt: bool) -> None:
    """Run the actual installed command on a Linux PTY, independent of the host TTY."""

    import pty
    import signal

    pid, master = pty.fork()
    if pid == 0:
        os.execlp("tksbrokerapi", "tksbrokerapi", "shell", "--demo")

    def ReadFrame(*expected: bytes) -> None:
        """Bound each prompt and never include the captured transcript in diagnostics."""

        frame = bytearray()
        while not frame.endswith(b"demo> "):
            part = os.read(master, 4096)
            if not part or len(frame) + len(part) > 32768:
                raise RuntimeError("Missing or oversized prompt")
            frame.extend(part)

        if _PRIVATE.encode() in frame or not all(item in frame for item in (b"DEMO", b"READ ONLY", *expected)):
            raise RuntimeError("Unexpected demo frame")

    signal.alarm(35)
    try:
        ReadFrame()
        os.write(master, b"help\n")
        ReadFrame(b"Commands", b"overview")
        os.write(master, b"overview\n")
        ReadFrame(b"Portfolio", b"AAA", b"200 RUB")
        os.write(master, b"\x03" if interrupt else b"exit\n")
        try:
            while part := os.read(master, 4096):
                if _PRIVATE.encode() in part:
                    raise RuntimeError("Unexpected output on exit")
        except OSError as error:
            if error.errno != errno.EIO:
                raise
    finally:
        os.close(master)
        _, status = os.waitpid(pid, 0)
        signal.alarm(0)

    if os.waitstatus_to_exitcode(status) != (130 if interrupt else 0):
        raise RuntimeError("Unexpected shell exit status")


def CheckImage(image: str, folder: Path) -> None:
    """Check a pinned, non-root image using only disposable configuration and output."""

    if not re.fullmatch("sha256:[0-9a-f]{64}", image):
        raise ValueError("Supply the full local image ID")

    metadata, = json.loads(subprocess.check_output(["docker", "image", "inspect", image], timeout=15))
    if (metadata["Id"] != image or metadata["Config"]["Entrypoint"] != ["tksbrokerapi"]
            or metadata["Config"]["User"] != "appuser"):
        raise ValueError("Unexpected image identity, entry point or user")

    source = folder / "snapshot.json"
    source.write_text(json.dumps(_SNAPSHOT), encoding="utf-8")
    source.chmod(0o644)
    output = folder / "output"
    output.mkdir()
    output.chmod(0o777)  # Only this disposable directory is writable by the image user.
    command = [
        "docker", "run", "--rm", "--pull=never", "--network=none", "--read-only", "-i",
        "--tmpfs", "/tmp:rw,nosuid,nodev,size=16m",
        "--mount", f"type=bind,src={source},dst=/config/snapshot.json,readonly",
        "--mount", f"type=bind,src={output},dst=/out",
    ]

    def Run(*args: str, code: int = 0, worker: bool = False) -> bytes:
        """Enforce exit codes without printing diagnostics or forwarding host credentials."""

        options = ["--entrypoint", "python", "-e", "COLUMNS=80", "-e", "LINES=24", "-e", f"TKS_API_TOKEN={_PRIVATE}"]
        invocation = [*command, *(options if worker else []), image, *args]
        result = subprocess.run(
            invocation, input=Path(__file__).read_bytes() if worker else b"",
            capture_output=True, timeout=90, check=False,
        )
        if (result.returncode != code or _PRIVATE.encode() in result.stdout + result.stderr
                or (code == 0 and result.stderr) or (code != 0 and not result.stderr)):
            raise RuntimeError(f"Unexpected result for {args[0]} (status {result.returncode})")
        return result.stdout

    if b"shell --demo" not in Run("shell", "--help"):
        raise RuntimeError("Missing offline discovery")
    Run("shell", "--demo", code=2)  # Redirected input never starts a session.
    Run("shell", "--demo", "--account", "stale", code=2)
    Run("-IB", "-", "--pty", worker=True)
    if any(output.iterdir()):
        raise RuntimeError("The demo wrote persistent files")

    batch = ("overview", "/config/snapshot.json", "--format", "json")
    result = json.loads(Run(*batch))
    if result["name"] != "overview" or result["data"]["totals"]["nav"] != {"$decimal": "0"}:
        raise RuntimeError("Batch account total changed")
    Run(*batch, "--output", "/config/blocked.json", code=2)
    Run(*batch, "--output", "/out/report.json")
    if json.loads((output / "report.json").read_bytes()) != result or json.loads(source.read_bytes()) != _SNAPSHOT:
        raise RuntimeError("Mounted report or fixture changed")


def Main() -> None:
    """Run the manual host check, or the Linux PTY worker fed through container stdin."""

    if sys.argv == ["-", "--pty"]:
        _CheckSession(False)
        _CheckSession(True)
        return

    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("image", help="Full sha256 image ID from docker build --iidfile")
    image = parser.parse_args().image
    with TemporaryDirectory() as work:
        CheckImage(image, Path(work).resolve())
    print(f"{image} passed offline shell, interrupt and batch checks.")


if __name__ == "__main__":
    Main()
