"""Record and verify the checked distributions and Docker archive without registry access."""

import argparse
import hashlib
import json
import os
import re
from pathlib import Path


def FileDigest(path: Path) -> str:
    """Hash the complete archive and reject missing, empty or redirected inputs."""

    if path.is_symlink() or not path.is_file() or path.stat().st_size == 0:
        raise ValueError(f"Expected a nonempty regular file for {path.name}")

    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def Receipt(dist: Path, image: Path, version: str, commit: str, run_id: str, *, development: bool = False) -> str:
    """Bind the contents of the three release files to one build of the approved revision."""

    if development:
        if not re.fullmatch(r"2\.0\.dev[1-9][0-9]*", version):
            raise ValueError("Expected a 2.0 development version")

    elif not re.fullmatch(r"[0-9]+\.[0-9]+\.[0-9]+", version):
        raise ValueError("Expected a stable, numeric release version")

    if not re.fullmatch(r"[0-9a-f]{40}", commit) or not re.fullmatch(r"[1-9][0-9]*", run_id):
        raise ValueError("Expected a full source SHA and positive workflow run ID")

    wheel = dist / f"tksbrokerapi-{version}-py3-none-any.whl"
    source = dist / f"tksbrokerapi-{version}.tar.gz"

    if dist.is_symlink() or set(dist.iterdir()) != {wheel, source}:
        raise ValueError("The release directory must contain exactly the expected wheel and sdist")

    if image.name != "release-image.tar":
        raise ValueError("Expected the saved candidate release-image.tar")

    return json.dumps({
        "schema": 1,
        "commit": commit,
        "run_id": run_id,
        "version": version,
        "sha256": {file.name: FileDigest(file) for file in (wheel, source, image)},
    }, sort_keys=True, separators=(",", ":"))


def Main() -> None:
    """Write build evidence before any upload, or match it before any publication."""

    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=("record", "verify"))
    parser.add_argument("image", type=Path)
    parser.add_argument("--development", action="store_true")
    args = parser.parse_args()

    if args.development and os.environ.get("GITHUB_REF") != "refs/heads/develop":
        raise ValueError("Development artifacts must come from develop")

    receipt = Receipt(
        Path("dist"), args.image, os.environ["RELEASE_VERSION"], os.environ["GITHUB_SHA"], os.environ["GITHUB_RUN_ID"],
        development=args.development,
    )

    if args.action == "record":
        with Path(os.environ["GITHUB_OUTPUT"]).open("a", encoding="utf-8") as output:
            output.write(f"receipt={receipt}\n")

    elif receipt != os.environ.get("EXPECTED_RECEIPT"):
        raise ValueError("Release inputs differ from the checked build or its receipt is missing")

    heading = "Checked release inputs" if args.action == "record" else "Verified release inputs"

    with Path(os.environ["GITHUB_STEP_SUMMARY"]).open("a", encoding="utf-8") as summary:
        summary.write(f"### {heading}\n\n```json\n{receipt}\n```\n\n")


if __name__ == "__main__":
    Main()
