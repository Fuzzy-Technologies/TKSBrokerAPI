"""Run the starter with embedded synthetic fixtures and no external connection."""

import json
import tomllib
from pathlib import Path

from tksbrokerapi.client import BrokerClient
from tksbrokerapi.connectors.contract import (
    READ_PORTFOLIO,
    AccountRef,
    Environment,
    SessionConfig,
)

from .adapter import OpenPortfolio

_FIXTURES = Path(__file__).with_name("fixtures")


def _UniqueFields(pairs: list[tuple[str, object]]) -> dict[str, object]:
    """Reject duplicate fields in every object before a later value can overwrite evidence."""

    values = dict(pairs)

    if len(values) != len(pairs):
        raise ValueError("duplicate ledger field")

    return values


def LoadConfig(path: Path = _FIXTURES / "session.toml") -> SessionConfig:
    """Load the four public connection fields without reading environment variables."""

    try:
        with path.open("rb") as stream:
            data = tomllib.load(stream)

    except ValueError:
        data = {}

    if (
        data.keys() != {"provider", "environment", "account_id", "endpoint"}
        or not all(isinstance(value, str) and value.isprintable() and value == value.strip() for value in data.values())
        or data["environment"] not in Environment
    ):
        raise ValueError("unexpected ledger configuration fields")

    account = AccountRef(data["provider"], Environment(data["environment"]), data["account_id"])

    return SessionConfig(account, data["endpoint"])


class Replay:
    """Record the selected route. Read the local response only on dispatch."""

    def __init__(self, config: SessionConfig) -> None:
        """Capture the session endpoint without creating a network client."""

        self.endpoint = config.endpoint
        self.calls: list[tuple[str, str]] = []
        self.closed = 0

    def Read(self, account_id: str) -> object:
        """Return a fresh local document for the mapping example."""

        self.calls.append((self.endpoint, account_id))

        try:
            text = (_FIXTURES / "portfolio.json").read_text(encoding="utf-8")

            return json.loads(text, object_pairs_hook=_UniqueFields)

        except (ValueError, RecursionError):
            # JSONDecodeError can retain the complete document, even with "raise ... from None".
            pass

        raise ValueError("invalid ledger document")

    def Close(self) -> None:
        """Count cleanups so conformance tests can detect a double release."""

        self.closed += 1


def Main() -> None:
    """Exercise the client lifecycle and print only the synthetic row count."""

    config = LoadConfig()

    with BrokerClient(lambda: OpenPortfolio(config, Replay)) as client:
        snapshot = client.Invoke(READ_PORTFOLIO, None)

    print(f"Read {len(snapshot.positions)} positions")


if __name__ == "__main__":
    Main()
