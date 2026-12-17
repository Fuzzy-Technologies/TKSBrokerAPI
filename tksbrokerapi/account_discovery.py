"""Select an account from one token's observations before binding a connector session.

The caller supplies the requested provider, environment and optional configured
ID. Discovery adapters keep all observations, including closed accounts and
duplicates. This module performs no I/O and grants no operation permissions.
"""

from dataclasses import dataclass, field
from datetime import UTC, datetime
from enum import StrEnum

from tksbrokerapi.connectors.contract import AccountRef, Environment


class AccountAccess(StrEnum):
    """Effective token access reported for one account."""

    FULL = "full"
    READ_ONLY = "read_only"
    NONE = "none"


@dataclass(frozen=True, slots=True)
class DirectoryEntry:
    """One scoped observation. The optional display name never selects an account."""

    account: AccountRef = field(repr=False)
    is_open: bool
    access: AccountAccess
    name: str | None = field(default=None, repr=False)


@dataclass(frozen=True, slots=True)
class AccountDirectory:
    """Private discovery evidence for one credential scope at a UTC capture time.

    Use a credential-free source label. Set complete only after the last page
    has been verified. Rebuild the directory on any credential or route change.
    """

    provider: str = field(repr=False)
    environment: Environment
    entries: tuple[DirectoryEntry, ...] = field(repr=False)
    observed_at: datetime
    complete: bool
    source: str = field(repr=False)


class SelectionStatus(StrEnum):
    """Outcomes for interactive and non-interactive consumers."""

    SELECTED_EXPLICIT = "selected_explicit"
    SELECTED_AUTOMATIC = "selected_automatic"
    SELECTION_REQUIRED = "selection_required"
    UNAVAILABLE = "unavailable"
    UNVERIFIED = "unverified"


@dataclass(frozen=True, slots=True)
class AccountSelection:
    """Expose a binding only on success and a directory only after verification."""

    status: SelectionStatus
    account: AccountRef | None = field(default=None, repr=False)
    directory: AccountDirectory | None = field(default=None, repr=False)

    @property
    def notice(self) -> str:
        """Give operators a safe diagnostic without displaying names or full identifiers."""

        if self.status is SelectionStatus.SELECTED_AUTOMATIC and self.account is not None:
            identifier = self.account.account_id
            suffix = identifier[-3:] if len(identifier) > 3 and identifier.isascii() and "*" not in identifier else ""

            return f"Auto-selected account ***{suffix}. Only one open account is accessible with this token."

        if self.status is SelectionStatus.SELECTION_REQUIRED:
            return "Multiple accounts are accessible. Run --accounts and specify --account-id or TKS_ACCOUNT_ID."

        if self.status is SelectionStatus.UNAVAILABLE:
            return "No accessible open account matches the request."

        if self.status is SelectionStatus.UNVERIFIED:
            return "Account discovery could not be verified."

        return ""


class AccountSelectionError(RuntimeError):
    """Expose the typed failure to callers while keeping private evidence out of logs."""

    def __init__(self, selection: AccountSelection) -> None:
        """Use only the resolver's diagnostic as exception text."""

        self.selection = selection
        super().__init__(selection.notice)


def _IsKey(value: str) -> bool:
    """Reject malformed opaque identifiers without changing their spelling."""

    return type(value) is str and bool(value) and value.isprintable() and value == value.strip()


def _Verified(directory: AccountDirectory, provider: str, environment: Environment) -> bool:
    """Check all rows before filtering by status, access or a requested ID."""

    if (
        not _IsKey(provider) or type(environment) is not Environment
        or not _IsKey(directory.provider) or directory.provider != provider
        or directory.environment is not environment or directory.complete is not True
        or type(directory.entries) is not tuple or not _IsKey(directory.source)
        or type(directory.observed_at) is not datetime or directory.observed_at.tzinfo is not UTC
    ):
        return False

    seen: set[str] = set()

    for entry in directory.entries:
        if (
            type(entry) is not DirectoryEntry or type(entry.account) is not AccountRef
            or type(entry.is_open) is not bool or type(entry.access) is not AccountAccess
            or (entry.name is not None and (type(entry.name) is not str or not entry.name.isprintable()))
        ):
            return False

        account = entry.account

        if (
            not _IsKey(account.provider) or account.provider != provider or account.environment is not environment
            or not _IsKey(account.account_id) or account.account_id in seen
        ):
            return False

        seen.add(account.account_id)

    return True


def ResolveAccount(
    directory: AccountDirectory | None,
    *,
    provider: str,
    environment: Environment,
    account_id: str | None = None,
) -> AccountSelection:
    """Resolve one immutable reference from a complete, token-visible directory.

    Only a missing ID (None) permits automatic selection. Full and read-only access
    count equally. A configured ID must match exactly, even when only one other
    account is available. The caller retains responsibility for authorization.
    """

    if type(directory) is not AccountDirectory or not _Verified(directory, provider, environment):
        return AccountSelection(SelectionStatus.UNVERIFIED)

    accessible = {
        row.account.account_id: row.account
        for row in directory.entries if row.is_open and row.access in (AccountAccess.READ_ONLY, AccountAccess.FULL)
    }

    if account_id is not None:
        if _IsKey(account_id) and account_id in accessible:
            return AccountSelection(SelectionStatus.SELECTED_EXPLICIT, accessible[account_id], directory)

    elif len(accessible) == 1:
        return AccountSelection(SelectionStatus.SELECTED_AUTOMATIC, next(iter(accessible.values())), directory)

    elif len(accessible) > 1:
        return AccountSelection(SelectionStatus.SELECTION_REQUIRED, directory=directory)

    return AccountSelection(SelectionStatus.UNAVAILABLE, directory=directory)
