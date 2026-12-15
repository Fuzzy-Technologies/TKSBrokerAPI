"""Discover and read option metadata separately from execution capabilities."""

from typing import Final

from tksbrokerapi.connectors.contract import (
    Capability,
    ConnectorSession,
    InstrumentRef,
    Operation,
)
from tksbrokerapi.domain.market import Observation
from tksbrokerapi.domain.options import OptionTerms

READ_OPTION: Final[Operation[InstrumentRef, Observation[OptionTerms]]] = Operation(
    "read_option", Capability.INSTRUMENTS,
)


def ReadOption(session: ConnectorSession, instrument: InstrumentRef) -> Observation[OptionTerms]:
    """Request one listing and verify every supplied identifier and the originating account."""

    account = session.Config.account

    if not isinstance(instrument, InstrumentRef) or instrument.provider != account.provider:
        raise ValueError("option reference must belong to the session provider")

    result = session.Invoke(READ_OPTION, instrument)

    if not isinstance(result, Observation) or result.account != account or len(result.rows) != 1:
        raise ValueError("expected one option in the session scope")

    terms = result.rows[0]

    if not isinstance(terms, OptionTerms) or not isinstance(terms.instrument, InstrumentRef) or not isinstance(
        terms.underlying, InstrumentRef
    ):
        raise TypeError("expected option terms with native references")

    reported = {terms.instrument.primary, *terms.instrument.aliases}

    if terms.instrument.provider != account.provider or not {instrument.primary, *instrument.aliases} <= reported:
        raise ValueError("option identity does not match the request")

    if reported.intersection((terms.underlying.primary, *terms.underlying.aliases)):
        raise ValueError("option and underlying share an identifier")

    return result
