"""One optional, read-only order book operation for a scoped connector session."""

from dataclasses import dataclass
from typing import Final

from tksbrokerapi.connectors.contract import Capability, ConnectorSession, Operation
from tksbrokerapi.depth import BookTerms, OrderBook


@dataclass(frozen=True, slots=True)
class BookRequest:
    """Select one listing and a positive maximum number of levels per side."""

    terms: BookTerms
    depth: int

    def __post_init__(self) -> None:
        """Validate the request before any connector call."""

        if not isinstance(self.terms, BookTerms) or type(self.depth) is not int or self.depth <= 0:
            raise ValueError("expected normalized book terms and a positive depth")


READ_ORDER_BOOK: Final[Operation[BookRequest, OrderBook]] = Operation("read_order_book", Capability.MARKET_DATA)


def ReadOrderBook(
    session: ConnectorSession, request: BookRequest, *, snapshot: OrderBook | None = None,
) -> OrderBook:
    """Read exactly once or check supplied evidence without a refresh or fallback."""

    if not isinstance(request, BookRequest):
        raise TypeError("expected an order book request")

    account = session.Config.account

    if account.provider != request.terms.listing.instrument.provider:
        raise ValueError("order book request belongs to a different provider")

    if snapshot is None:
        snapshot = session.Invoke(READ_ORDER_BOOK, request)

    if not isinstance(snapshot, OrderBook) or snapshot.depth != request.depth:
        raise ValueError("expected an order book at the requested depth")

    snapshot.CheckScope(account, request.terms)

    return snapshot
