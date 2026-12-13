# -*- coding: utf-8 -*-
# Author: Timur Gilmullin

"""Build the legacy Python API reference with `python tools/PDocBuilder.py`."""

import logging
import sys
from contextlib import chdir
from pathlib import Path
from tempfile import TemporaryDirectory

import pdoc


ROOT = Path(__file__).resolve().parents[1]
PACKAGE = ROOT / "tksbrokerapi"
DOCS = ROOT / "docs"
MEDIA = "https://raw.githubusercontent.com/Fuzzy-Technologies/TKSBrokerAPI/master/docs/media"


def Main() -> None:
    """Render the checked-out package with the repository's pdoc templates."""

    sys.path[:0] = [str(ROOT), str(PACKAGE)]
    pdoc.render.configure(
        docformat="restructuredtext",
        favicon=f"{MEDIA}/favicon-128x128.png",
        footer_text="⚙ Technologies · Knowledge · Science",
        logo=f"{MEDIA}/TKSBrokerAPI-Logo-text-only.png",
        show_source=False,
        template_directory=DOCS / "templates",
    )

    # The 1.x logger opens a file on import. Keep it outside the source tree.
    with TemporaryDirectory() as work_dir, chdir(work_dir):
        log_dir = Path.cwd()

        try:
            pdoc.pdoc(PACKAGE, r"!tksbrokerapi\._version$", output_directory=DOCS)

        finally:
            # Release the open log file before Windows removes the directory.
            logging.shutdown()

    # pdoc includes host-specific defaults for packageDir and the log handler.
    for path in [DOCS / "search.js", *(DOCS / "tksbrokerapi").glob("*.html")]:
        content = path.read_text(encoding="utf-8")

        for directory in (ROOT, log_dir):
            local_path = str(directory)

            if path.suffix == ".js":
                local_path = local_path.replace("\\", "\\\\")

            content = content.replace(local_path, ".")

        path.write_text(content, encoding="utf-8")


if __name__ == "__main__":
    Main()
