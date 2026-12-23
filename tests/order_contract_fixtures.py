"""Load synthetic, provider-schema-checked order examples."""

import json
from pathlib import Path
from typing import Any


def OrderExample(name: str) -> dict[str, dict[str, Any]]:
    """Read an isolated request and response pair by its fixture name."""

    path = Path(__file__).with_name("fixtures") / f"orders_{name}.json"

    return json.loads(path.read_text(encoding="utf-8"))
