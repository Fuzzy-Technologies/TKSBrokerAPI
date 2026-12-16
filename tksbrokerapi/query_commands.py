"""Bind normalized offline query sources to the shared command registry."""

from collections.abc import Callable, Iterable, Mapping

from tksbrokerapi.command_registry import CommandRegistry, QueryCommandRegistry
from tksbrokerapi.overview import QueryOverview
from tksbrokerapi.projections import Deal, Projection, QueryDeals

type OverviewSource = Callable[[], Mapping[str, object]]
type DealsSource = Callable[[int], Iterable[Deal]]


def OfflineQueryCommandRegistry(
    overview: OverviewSource,
    deals: DealsSource,
) -> CommandRegistry:
    """Build real overview/deals handlers over caller-owned normalized sources.

    Construction and capability admission perform no source read. The selected
    handler reads exactly once and delegates calculation to the existing pure
    query service. The caller remains responsible for creating any connector;
    in-memory and saved-data sources require none.
    """

    if not callable(overview) or not callable(deals):
        raise TypeError("offline query sources must be callable")

    def Overview() -> Projection:
        """Project one normalized account snapshot without presentation I/O."""

        return QueryOverview(overview(), Projection)

    def Deals(days: int) -> Projection:
        """Project one normalized lookback supplied by the offline source."""

        return QueryDeals(deals(days))

    return QueryCommandRegistry(Overview, Deals)
