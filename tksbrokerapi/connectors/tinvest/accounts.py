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
_UNSET_CLOSE = re.compile(r"1970-01-01T00:00:00(?:\.0{1,9})?(?:Z|\+00:00)")


def _Entry(row: object, environment: Environment) -> DirectoryEntry:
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

    # Check the literal epoch sentinel before timestamp parsing can truncate nanoseconds.
    closed = row.get("closedDate")

    if status != "ACCOUNT_STATUS_CLOSED" and closed is not None and not _UNSET_CLOSE.fullmatch(closed):
        raise ValueError("conflicting T-Invest account closure")

    for stamp in (row.get("openedDate"), closed):
        if stamp is not None and datetime.fromisoformat(stamp).tzinfo is not UTC:
            raise ValueError("expected UTC account metadata")

    account = AccountRef(_PROVIDER, environment, account_id)

    return DirectoryEntry(account, status == "ACCOUNT_STATUS_OPEN", access, row.get("name"))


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
        entries = tuple(_Entry(row, environment) for row in payload["accounts"])

    except ValueError:
        # A timestamp parser can include the provider's raw field in its exception.
        pass

    else:
        return AccountDirectory(_PROVIDER, environment, entries, observed_at, True, ACCOUNTS_ROUTE)

    raise ValueError("unverified T-Invest account entry")
