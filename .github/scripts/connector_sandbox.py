"""Exercise one installed connector read against an explicitly scoped sandbox."""

import os
import re
import runpy
import sys
from collections.abc import Callable, Mapping
from importlib.resources import files
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import Protocol, cast

PASS = "PASS_CONNECTOR_SANDBOX"
FAIL = "FAIL_CONNECTOR_SANDBOX"
_PROVIDER = "t-invest"
_ENVIRONMENT = "sandbox"
_PROFILE = "portfolio-v1"
_ACCOUNT_ID = re.compile(r"[A-Za-z0-9][A-Za-z0-9_-]{0,127}")
_ROUTE = "/tinkoff.public.invest.api.contract.v1.SandboxService/GetSandboxPortfolio"


class _Transport(Protocol):
    """Minimum transport surface owned by the connector session."""

    def Post(self, url: str, body: Mapping[str, str]) -> Mapping[str, object]:
        """Return one decoded provider response."""

        ...

    def Close(self) -> None:
        """Release transport resources."""

        ...


class _Config(Protocol):
    """Credential-free endpoint supplied by the connector session."""

    @property
    def endpoint(self) -> str:
        """Return the immutable provider endpoint."""

        ...


class _Snapshot(Protocol):
    """Result boundary needed after the shared contract assertion."""

    @property
    def account(self) -> object:
        """Return the immutable account scope carried by the snapshot."""

        ...


class _ReadExercise(Protocol):
    """Callable shape exported by the shared contract helper."""

    def __call__(
        self,
        session: object,
        *,
        supported: object,
        unsupported: object,
        rejected: type[Exception],
        count_sends: Callable[[], int],
    ) -> _Snapshot:
        """Exercise one supported read after local capability rejection."""

        ...


type TransportFactory = Callable[[_Config, str], _Transport]


class _CheckedTransport:
    """Count sends and reject any route or scope outside the selected sandbox."""

    def __init__(self, transport: _Transport, endpoint: str, account_id: str) -> None:
        """Bind the only permitted request before the credential can be used."""

        self._transport = transport
        self._url = endpoint.rstrip("/") + _ROUTE
        self._account_id = account_id
        self.sends = 0

    def Post(self, url: str, body: Mapping[str, str]) -> Mapping[str, object]:
        """Allow exactly the scoped portfolio body on the official sandbox route."""

        if self.sends or url != self._url or dict(body) != {"accountId": self._account_id}:
            raise RuntimeError("Sandbox connector request escaped its approved read scope")

        self.sends += 1

        return self._transport.Post(url, body)

    def Close(self) -> None:
        """Close the owned transport without retrying or changing environment."""

        self._transport.Close()


class _HTTPPortfolioTransport:
    """Own the installed package transport and its combined broker trust bundle."""

    def __init__(self, config: _Config, token: str) -> None:
        """Configure one authenticated official sandbox session without sending."""

        import certifi
        import requests

        from tksbrokerapi.http_transport import HTTPTransport
        from tksbrokerapi.transport_errors import (
            ParseRateLimitHeaders,
            ParseSuccessPayload,
        )

        endpoint = config.endpoint
        self._roots = TemporaryDirectory(prefix="tks-sandbox-roots-")
        roots = Path(self._roots.name) / "roots.pem"
        broker = files("tksbrokerapi").joinpath("certs", "russian-trusted-root-ca.pem").read_bytes()
        roots.write_bytes(Path(certifi.where()).read_bytes() + b"\n" + broker)

        def Decode(response: requests.Response) -> Mapping[str, object]:
            """Reject non-object, duplicate-field and provider error responses."""

            return cast(
                Mapping[str, object],
                ParseSuccessPayload(
                    response.content,
                    status_code=response.status_code,
                    operation="SandboxService/GetSandboxPortfolio",
                    rate_limit=ParseRateLimitHeaders(response.headers),
                ),
            )

        try:
            self._transport = HTTPTransport(
                endpoint,
                decode=Decode,
                headers={"Authorization": "Bearer " + token},
                ca_bundle=str(roots),
            )

        except Exception:
            self._roots.cleanup()

            raise

    def Post(self, url: str, body: Mapping[str, str]) -> Mapping[str, object]:
        """Delegate the single checked portfolio request."""

        return cast(Mapping[str, object], self._transport.Post(url, body))

    def Close(self) -> None:
        """Close HTTP state before removing the temporary trust bundle."""

        try:
            self._transport.Close()

        finally:
            self._roots.cleanup()


def _Required(environment: Mapping[str, str], name: str) -> str:
    """Read an ASCII, non-blank and control-free value without normalizing ambiguity."""

    value = environment.get(name, "")

    if (
        not value or not value.isascii() or value != value.strip()
        or any(ord(character) < 33 or ord(character) == 127 for character in value)
    ):
        raise ValueError("Missing or ambiguous sandbox configuration")

    return value


def _ExerciseRead() -> _ReadExercise:
    """Load the shared connector assertion without adding tests to package artifacts."""

    helper = Path(__file__).resolve().parents[2] / "tests/contracts/connectors.py"

    return cast(_ReadExercise, runpy.run_path(str(helper))["ExerciseRead"])


def Run(
    environment: Mapping[str, str],
    transport_factory: TransportFactory = _HTTPPortfolioTransport,
) -> None:
    """Verify local discovery, rejection and one scoped portfolio read."""

    provider = _Required(environment, "TKS_CONNECTOR_PROVIDER")
    selected = _Required(environment, "TKS_CONNECTOR_ENVIRONMENT")
    profile = _Required(environment, "TKS_CONNECTOR_PROFILE")
    account_id = _Required(environment, "TKS_SANDBOX_ACCOUNT_ID")

    if (provider, selected, profile) != (_PROVIDER, _ENVIRONMENT, _PROFILE):
        raise ValueError("Unsupported sandbox connector profile")

    if not _ACCOUNT_ID.fullmatch(account_id):
        raise ValueError("Ambiguous sandbox account scope")

    if any(environment.get(name) for name in ("TKS_API_TOKEN", "TKS_ACCOUNT_ID", "TKS_API_URL")):
        raise ValueError("Conflicting ambient broker configuration")

    token = _Required(environment, "TKS_SANDBOX_TOKEN")

    from tksbrokerapi.connectors.contract import (
        LIST_ACCOUNTS,
        READ_PORTFOLIO,
        AccountRef,
        Capability,
        Environment,
        SessionConfig,
        UnsupportedOperation,
    )
    from tksbrokerapi.connectors.tinvest.portfolio import OpenTInvestPortfolio
    from tksbrokerapi.TKSEnums import TKS_SANDBOX_REST_URL

    account = AccountRef(provider, Environment.SANDBOX, account_id)
    config = SessionConfig(account, TKS_SANDBOX_REST_URL)
    checked: _CheckedTransport | None = None

    def Open(selected_config: SessionConfig) -> _CheckedTransport:
        """Resolve credentials only after the immutable sandbox config is valid."""

        nonlocal checked

        if selected_config is not config or checked is not None:
            raise RuntimeError("Connector replaced or reopened the approved sandbox scope")

        checked = _CheckedTransport(transport_factory(selected_config, token), selected_config.endpoint, account_id)

        return checked

    exercise = _ExerciseRead()

    with OpenTInvestPortfolio(config, Open) as session:
        if session.Config is not config or session.Capabilities() != (Capability.PORTFOLIO,):
            raise RuntimeError("Connector capability profile changed")

        snapshot = exercise(
            session,
            supported=READ_PORTFOLIO,
            unsupported=LIST_ACCOUNTS,
            rejected=UnsupportedOperation,
            count_sends=lambda: 0 if checked is None else checked.sends,
        )

        if snapshot.account != account:
            raise RuntimeError("Portfolio response changed account scope")

    if checked is None or checked.sends != 1:
        raise RuntimeError("Sandbox portfolio was not read exactly once")


def Main() -> int:
    """Expose only a fixed release-qualification result, never provider details."""

    environment = dict(os.environ)
    os.environ.pop("TKS_SANDBOX_TOKEN", None)
    os.environ.pop("TKS_SANDBOX_ACCOUNT_ID", None)

    try:
        Run(environment)

    except Exception:  # noqa: BLE001 - every failure must collapse to one public status.
        print(FAIL)

        return 1

    print(PASS)

    return 0


if __name__ == "__main__":
    sys.exit(Main())
