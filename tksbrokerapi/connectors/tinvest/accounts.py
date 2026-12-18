"""Decode the token-visible T-Invest account directory before session binding.

UsersService/GetAccounts has a single accounts array and no pagination fields.
The selected origin determines the environment. The response carries no scope.
https://developer.tbank.ru/invest/services/accounts/users
https://developer.tbank.ru/invest/intro/developer/sandbox/url_difference
"""

import re
from collections.abc import Mapping
from datetime import UTC, datetime
from typing import Final

from tksbrokerapi.account_discovery import (
    AccountAccess,
    AccountDirectory,
    DirectoryEntry,
)
from tksbrokerapi.connectors.contract import AccountRef, Environment

ACCOUNTS_ROUTE: Final = "UsersService/GetAccounts"

_PROVIDER = "t-invest"
_FIELDS = {"id", "status", "accessLevel", "name", "type", "openedDate", "closedDate"}
_STATUS = {"ACCOUNT_STATUS_OPEN", "ACCOUNT_STATUS_NEW", "ACCOUNT_STATUS_CLOSED"}
_ACCESS = {
    "ACCOUNT_ACCESS_LEVEL_FULL_ACCESS": AccountAccess.FULL,
    "ACCOUNT_ACCESS_LEVEL_READ_ONLY": AccountAccess.READ_ONLY,
    "ACCOUNT_ACCESS_LEVEL_NO_ACCESS": AccountAccess.NONE,
}
_UTC_STAMP = re.compile(
    r"[0-9]{4}-[0-9]{2}-[0-9]{2}T(?:[01][0-9]|2[0-3]):[0-9]{2}:[0-9]{2}(?:\.([0-9]{1,9}))?(?:Z|\+00:00)"
)
_UNSET_CLOSE = (datetime(1970, 1, 1, tzinfo=UTC), 0)


class _FutureAccountOpening(ValueError):
    """Keep privately validated account data when only its opening is ahead of observation."""

    def __init__(self, entry: DirectoryEntry, opened: tuple[datetime, int]) -> None:
        """Retain the opening instant at full wire precision for sandbox confirmation."""

        super().__init__("future T-Invest account opening")
        self.entry = entry
        self.opened = opened


def _Instant(stamp: str | None) -> tuple[datetime, int] | None:
    """Keep the sub-microsecond remainder when comparing protobuf timestamps."""

    if stamp is None:
        return None

    match = _UTC_STAMP.fullmatch(stamp)

    if match is None:
        raise ValueError("invalid UTC account timestamp")

    fraction = (match.group(1) or "").ljust(9, "0")

    return datetime.fromisoformat(stamp), int(fraction[6:])


def _Entry(row: object, environment: Environment, observed_at: datetime) -> DirectoryEntry:
    """Keep inactive and inaccessible accounts, rejecting ambiguous observations."""

    if not isinstance(row, Mapping) or not _FIELDS.issuperset(row):
        raise ValueError("unexpected T-Invest account fields")

    if any(value is not None and (type(value) is not str or not value.isprintable()) for value in row.values()):
        raise ValueError("invalid T-Invest account field")

    account_id = row.get("id")
    status = row.get("status")
    access = _ACCESS.get(row.get("accessLevel", ""))

    if not account_id or account_id != account_id.strip() or status not in _STATUS or access is None:
        raise ValueError("unknown T-Invest account identity, status or access")

    opened = _Instant(row.get("openedDate"))
    closed = _Instant(row.get("closedDate"))
    observed = (observed_at, 0)

    if closed is not None and closed != _UNSET_CLOSE and (
        status != "ACCOUNT_STATUS_CLOSED" or closed > observed or (opened is not None and closed < opened)
    ):
        raise ValueError("conflicting T-Invest account closure")

    account = AccountRef(_PROVIDER, environment, account_id)
    entry = DirectoryEntry(account, status == "ACCOUNT_STATUS_OPEN", access, row.get("name"))

    if opened is not None and opened > observed and status != "ACCOUNT_STATUS_NEW":
        raise _FutureAccountOpening(entry, opened)

    return entry


def DecodeAccounts(payload: object, *, environment: Environment, observed_at: datetime) -> AccountDirectory:
    """Decode an unfiltered GetAccounts response without selecting or deduplicating rows.

    The caller requests ACCOUNT_STATUS_ALL on the selected origin. Treat any
    error, continuation or unexpected envelope as unverified, even beside a
    plausible accounts array. An explicit empty array is valid evidence.
    """

    if type(environment) is not Environment or type(observed_at) is not datetime or observed_at.tzinfo is not UTC:
        raise ValueError("expected a T-Invest environment and UTC observation time")

    if not isinstance(payload, Mapping) or set(payload) != {"accounts"} or not isinstance(payload["accounts"], list):
        raise ValueError("unverified T-Invest account directory")

    try:
        entries = tuple(_Entry(row, environment, observed_at) for row in payload["accounts"])

    except ValueError:
        # A timestamp parser can include the provider's raw field in its exception.
        pass

    else:
        return AccountDirectory(_PROVIDER, environment, entries, observed_at, True, ACCOUNTS_ROUTE)

    raise ValueError("unverified T-Invest account entry")
