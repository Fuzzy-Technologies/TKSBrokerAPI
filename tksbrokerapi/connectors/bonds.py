"""Read-only bond operations for a connector session or a supplied snapshot."""

from dataclasses import dataclass, field
from datetime import datetime, timedelta
from typing import Final

from tksbrokerapi.connectors.contract import AccountRef, Capability, ConnectorSession, InstrumentRef, Operation
from tksbrokerapi.domain.bonds import BondAsset, BondTerms
from tksbrokerapi.domain.market import Observation


@dataclass(frozen=True, slots=True)
class BondCatalogue:
    """Select the default catalogue or all instruments and an optional exchange."""

    include_all: bool = False
    exchange: str | None = None

    def __post_init__(self) -> None:
        """Require an explicit switch and a valid exchange selector when present."""

        if type(self.include_all) is not bool:
            raise TypeError("include_all must be a boolean")

        if self.exchange is not None and (not isinstance(self.exchange, str) or not self.exchange.strip()):
            raise ValueError("expected an exchange name")


@dataclass(frozen=True, slots=True, kw_only=True)
class BondSnapshot[Row](Observation[Row]):
    """One read. A dated observation needs an independently supported effective time.

    Provider extensions can contain client-specific evidence. Keep them within
    the selected account even when the instrument reference is public.
    """

    account: AccountRef = field(kw_only=False, repr=False)
    selection: BondCatalogue | InstrumentRef | str
    effective_at: datetime | None = None
    extensions: tuple[tuple[str, str], ...] = field(default=(), repr=False)

    def __post_init__(self) -> None:
        """Require consistent scope and identity for all rows, including replay."""

        if not isinstance(self.account, AccountRef):
            raise TypeError("expected an immutable account reference")

        Observation.__post_init__(self)

        if self.effective_at is not None and self.effective_at.utcoffset() != timedelta(0):
            raise ValueError("effective time must be in UTC")

        if isinstance(self.selection, str):
            if not self.selection.strip() or len(self.rows) > 1 or any(
                not isinstance(row, BondAsset) or row.asset_id != self.selection for row in self.rows
            ):
                raise ValueError("bond asset does not match the requested ID")

            return

        if not isinstance(self.selection, BondCatalogue) and (
            not isinstance(self.selection, InstrumentRef) or len(self.rows) != 1
        ):
            raise ValueError("a bond lookup requires exactly one matching listing")

        for row in self.rows:
            if (
                not isinstance(row, BondTerms)
                or not isinstance(row.instrument, InstrumentRef)
                or row.instrument.provider != self.account.provider
            ):
                raise ValueError("bond listing does not match the provider")

            if isinstance(self.selection, InstrumentRef):
                requested = (self.selection.primary, *self.selection.aliases)
                reported = (row.instrument.primary, *row.instrument.aliases)

                if self.selection.provider != self.account.provider or not set(requested).issubset(reported):
                    raise ValueError("bond listing does not match the requested identity")


LIST_BONDS: Final[Operation[BondCatalogue, BondSnapshot[BondTerms]]] = Operation("list_bonds", Capability.INSTRUMENTS)
READ_BOND: Final[Operation[InstrumentRef, BondSnapshot[BondTerms]]] = Operation("read_bond", Capability.INSTRUMENTS)
READ_BOND_ASSET: Final[Operation[str, BondSnapshot[BondAsset]]] = Operation("read_bond_asset", Capability.INSTRUMENTS)


def _CheckSnapshot[Row](
    session: ConnectorSession, selection: BondCatalogue | InstrumentRef | str, snapshot: BondSnapshot[Row],
) -> BondSnapshot[Row]:
    """Apply the same checks to preloaded observations and freshly dispatched reads."""

    if (
        not isinstance(snapshot, BondSnapshot)
        or snapshot.account != session.Config.account
        or snapshot.selection != selection
    ):
        raise ValueError("bond evidence does not match the session and selection")

    return snapshot


def ReadBonds(
    session: ConnectorSession,
    selection: BondCatalogue | InstrumentRef = BondCatalogue(),
    *,
    snapshot: BondSnapshot[BondTerms] | None = None,
) -> BondSnapshot[BondTerms]:
    """Read one catalogue or a selected issue. Supplied evidence never triggers a refresh."""

    if isinstance(selection, InstrumentRef):
        if selection.provider != session.Config.account.provider:
            raise ValueError("foreign bond provider")

        if snapshot is None:
            snapshot = session.Invoke(READ_BOND, selection)

    elif isinstance(selection, BondCatalogue):
        if snapshot is None:
            snapshot = session.Invoke(LIST_BONDS, selection)

    else:
        raise TypeError("expected a catalogue selection or instrument reference")

    return _CheckSnapshot(session, selection, snapshot)


def ReadBondAsset(
    session: ConnectorSession, asset_id: str, *, snapshot: BondSnapshot[BondAsset] | None = None,
) -> BondSnapshot[BondAsset]:
    """Read optional asset terms explicitly. An unsupported operation never falls back."""

    if not isinstance(asset_id, str) or not asset_id.strip():
        raise ValueError("expected an asset ID")

    if snapshot is None:
        snapshot = session.Invoke(READ_BOND_ASSET, asset_id)

    return _CheckSnapshot(session, asset_id, snapshot)
