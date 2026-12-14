"""Read-only T-Invest cash reconciliation for a single BuyingPowerGate.

GetPositions alone cannot identify settled executions. A trusted session must
supply independent settlement IDs and a common observation revision covering
both fills and changes to reservations. Neither is a field inferred from a
matching balance. If either is unavailable, the gate must remain paused.
This module owns no credentials, network transport, retries or order sender.
"""

from collections.abc import Callable, Mapping
from dataclasses import dataclass
from decimal import Decimal

from tksbrokerapi.buying_power import Positions

_SCALE = 1_000_000_000


@dataclass(frozen=True, slots=True)
class CashLedger:
    """Trusted account journal since the initial settled balance, in one currency.

    Each fill event contributes its unique execution ID and signed net change
    in billionths, including posted fees. Unknown amounts must remain absent.
    Start the revision at zero and advance once per fill or accepted stop,
    matching the gate's invalidations. Only a settled journal is admissible.
    """

    account: str
    currency: str
    revision: int
    opening_nanos: int
    movements: tuple[tuple[str, int], ...]
    blocked_nanos: int


@dataclass(frozen=True, slots=True)
class PositionsEvidence:
    """A GetPositions reply and independent settlement evidence for the same read.

    The session supplies the account, revision and execution IDs independently
    of the gate. A futures session additionally needs separate collateral proof.
    A raw broker response without settlement evidence cannot authorize a buy.
    """

    account: str
    revision: int
    settled_ids: tuple[str, ...]
    payload: Mapping[str, object]


def _Currency(value: object) -> str:
    """Normalize explicit three-letter wire currency codes."""

    if not isinstance(value, str) or not (len(value) == 3 and value.isascii() and value.isalpha()):
        raise ValueError("invalid positions currency")

    return value.upper()


def _Balance(rows: object, currency: str, *, reserved: bool) -> int:
    """Sum explicit blocked rows but require an unambiguous cash balance."""

    if not isinstance(rows, list):
        raise ValueError("missing positions amounts")

    total = 0
    found = False

    for row in rows:
        if not isinstance(row, Mapping):
            raise ValueError("invalid money row")

        code = _Currency(row.get("currency"))
        units = row.get("units")
        nano = row.get("nano")

        if isinstance(units, str) and units.isascii():
            digits = units.removeprefix("-")

            if 1 <= len(digits) <= 19 and digits.isdigit():
                units = int(units)

        if type(units) is not int or not -(2**63) <= units < 2**63:
            raise ValueError("invalid money units")

        if type(nano) is not int or abs(nano) >= _SCALE or units * nano < 0:
            raise ValueError("invalid money billionths")

        amount = units * _SCALE + nano

        if reserved and amount < 0:
            raise ValueError("negative reservation")

        if code == currency:
            if found and not reserved:
                raise ValueError("ambiguous cash balance")

            found = True
            total += amount

    if not found and not reserved:
        raise ValueError("missing account currency")

    return total


class TInvestPositionsReader:
    """Reconcile a scoped journal with one observation per gate attempt.

    Bind a separate reader to each account, currency and session. The source
    must honor the remaining time and propagate RateLimited without retrying.
    The journal is an independent, local snapshot. This cash-only reader never
    supplies futures collateral or decides whether a proposed order is affordable.
    """

    def __init__(
        self, account: str, currency: str, journal: Callable[[], CashLedger],
        read: Callable[[str, float], PositionsEvidence],
    ) -> None:
        """Bind the identity and sources without performing I/O."""

        if not isinstance(account, str) or not account or account.strip() != account:
            raise ValueError("explicit account required")

        self._account = account
        self._currency = _Currency(currency)
        self._journal = journal
        self._read = read

    def __call__(self, account: str, generation: int, remaining: float) -> Positions:
        """Expose exact available and blocked amounts only after complete reconciliation."""

        pending = Positions(self._account, generation, None, None)

        if account != self._account or type(generation) is not int or generation < 1:
            return pending

        observed = self._read(account, remaining)
        ledger = self._journal()

        if not isinstance(observed, PositionsEvidence) or not isinstance(ledger, CashLedger):
            return pending

        payload = observed.payload

        if (
            observed.account != account or ledger.account != account or ledger.currency != self._currency
            or type(ledger.revision) is not int or type(observed.revision) is not int
            or observed.revision != ledger.revision
            or observed.revision < generation or type(ledger.opening_nanos) is not int
            or type(ledger.blocked_nanos) is not int or type(ledger.movements) is not tuple
            or len(ledger.movements) != generation or type(observed.settled_ids) is not tuple
            or not isinstance(payload, Mapping) or payload.get("accountId", account) != account
            or payload.get("limitsLoadingInProgress") is not False or "code" in payload or "error" in payload
        ):
            return pending

        expected = ledger.opening_nanos
        identities = set()

        for movement in ledger.movements:
            if type(movement) is not tuple or len(movement) != 2:
                return pending

            identity, change = movement

            if (
                type(identity) is not str or not identity or identity.strip() != identity
                or identity in identities or type(change) is not int
            ):
                return pending

            identities.add(identity)
            expected += change

        if (
            len(observed.settled_ids) != generation
            or any(type(identity) is not str for identity in observed.settled_ids)
            or set(observed.settled_ids) != identities
        ):
            return pending

        try:
            total = _Balance(payload.get("money"), self._currency, reserved=False)
            blocked = _Balance(payload.get("blocked"), self._currency, reserved=True)

        except ValueError:
            return pending

        if total != expected or blocked != ledger.blocked_nanos or total < blocked:
            return pending

        return Positions(
            account, generation, Decimal(f"{total - blocked}e-9"), Decimal(f"{blocked}e-9"),
            reconciled=True, revision=observed.revision,
        )
