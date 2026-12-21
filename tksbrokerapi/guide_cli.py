"""One-shot offline presentation of the installed operation guide."""

import json
from collections.abc import Sequence

from tksbrokerapi._cli_status import CommandParser
from tksbrokerapi.connectors.contract import Environment
from tksbrokerapi.guide import Guide, OperationIndex


def _Text(guide: Guide) -> str:
    """Render one detailed entry or a short directory from the same data as the JSON output."""

    header = (
        f"TKSBrokerAPI {guide['package_version']} · guide v{guide['schema_version']} · "
        f"{guide['provider'] or '?'} / {guide['environment']} · permissions {guide['account_permissions']}"
    )
    lines = [header, f"{guide['status']} {guide['reason']}".strip()]

    for entry in guide["entries"]:
        lines.append(f"{entry['task']} · {entry['operation']} · {entry['scope']} · {entry['effect']}")

        if len(guide["entries"]) == 1:
            for key in ("imports", "signature", "defaults", "cli", "units", "result_type", "result_fields", "errors", "example"):
                value = entry[key]
                text = ", ".join(value) if isinstance(value, list) else str(value)

                if key == "cli" and value is None:
                    text = "No direct command equivalent"

                lines.append(f"{key}  {text}")

    return "\n".join(lines)


def RunGuide(argv: Sequence[str]) -> int:
    """Require explicit profile selection. A valid query can report a negative lookup result."""

    parser = CommandParser(prog="tksbrokerapi guide", allow_abbrev=False, description="Inspect operations offline.")
    parser.add_argument("--provider", action="append", required=True)
    modes = parser.add_mutually_exclusive_group(required=True)
    modes.add_argument("--live", dest="mode", action="append_const", const=Environment.LIVE)
    modes.add_argument("--sandbox", dest="mode", action="append_const", const=Environment.SANDBOX)
    parser.add_argument("--text", action="store_true", help="Show a compact human-readable guide instead of JSON.")
    parser.add_argument("topic", nargs="?", help="Task or operation, e.g. portfolio or read_portfolio.")
    args = parser.parse_args(argv)

    if len(args.provider) != 1 or len(args.mode) != 1:
        parser.Usage("Specify a single provider, environment and optional topic.")

    try:
        guide = OperationIndex(args.provider[0], args.mode[0], args.topic)

    except ValueError:
        parser.Usage("Use a nonempty provider and topic.")

    print(_Text(guide) if args.text else json.dumps(guide, separators=(",", ":")))

    return 0
