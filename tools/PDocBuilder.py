# -*- coding: utf-8 -*-
# Author: Timur Gilmullin

"""Build the legacy Python API reference with `python tools/PDocBuilder.py`."""

import sys
from pathlib import Path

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
    pdoc.pdoc(PACKAGE, output_directory=DOCS)


if __name__ == "__main__":
    Main()
