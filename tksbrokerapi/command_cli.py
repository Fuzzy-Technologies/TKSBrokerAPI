"""Present one shared query command through the classic process boundary."""

import sys
from collections.abc import Callable, Iterable, Sequence
from typing import TextIO

from tksbrokerapi.command_registry import CommandRegistry, OutcomeStatus
from tksbrokerapi.connectors.contract import Capability
from tksbrokerapi.projections import Projection


def RunCommandCLI(
    registry: CommandRegistry,
    tokens: Sequence[str],
    capabilities: Iterable[Capability],
    render: Callable[[Projection], str],
    *,
    stdout: TextIO | None = None,
    stderr: TextIO | None = None,
) -> int:
    """Render one shared query command with classic CLI status semantics.

    The registry owns parsing, validation and capability admission. This
    adapter owns only process-stream output, presentation and the status that
    a caller may pass to ``SystemExit``. Interruptions propagate unchanged;
    no connector, account, prompt or signal handler is constructed here.
    """

    if type(registry) is not CommandRegistry or not callable(render):
        raise TypeError("the CLI requires a command registry and renderer")

    output = sys.stdout if stdout is None else stdout
    errors = sys.stderr if stderr is None else stderr
    outcome = registry.Dispatch(tokens, capabilities)

    if outcome.status is OutcomeStatus.OK:
        assert outcome.result is not None

        try:
            text = render(outcome.result)

        except Exception as error:  # noqa: BLE001 - Presentation errors can contain private fields.
            errors.write(f"command output failed: {type(error).__name__}\n")

            return 255

        if type(text) is not str:
            errors.write("command output failed: TypeError\n")

            return 255

        output.write(text if text.endswith("\n") else text + "\n")

        return 0

    assert outcome.error is not None
    errors.write(outcome.error + "\n")

    return 2 if outcome.status is OutcomeStatus.INVALID else 255
