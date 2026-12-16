"""Resolve user-defined account aliases locally before opening a connector session.

An alias directory contains private identifiers but no credentials or access
grants. A caller must supply a current, independently verified set of accounts
for every lookup and still enforce the operation's access policy.
"""

import json
from dataclasses import dataclass, field
from typing import Self
from unicodedata import is_normalized

from tksbrokerapi.connectors.contract import AccountRef, Environment


def _CheckText(value: str) -> None:
    """Reject missing, padded or non-printable text without rewriting native IDs."""

    if type(value) is not str or not value.isprintable() or not value or value != value.strip():
        raise ValueError("Expected unpadded printable account identity text")


def _CheckName(name: str) -> None:
    """Require one Unicode representation of each case-sensitive alias."""

    _CheckText(name)

    if not is_normalized("NFC", name):
        raise ValueError("Account aliases must use NFC")


def _CheckAccount(account: AccountRef) -> None:
    """Keep raw account IDs and scoped identifiers distinct at both boundaries."""

    if type(account) is not AccountRef:
        raise TypeError("Expected a scoped AccountRef")

    _CheckText(account.provider)
    _CheckText(account.account_id)


@dataclass(frozen=True, slots=True)
class AccountAlias:
    """One local display name bound to an immutable native account reference."""

    name: str = field(repr=False)
    account: AccountRef = field(repr=False)

    def __post_init__(self) -> None:
        """Validate both sides before the binding can enter a directory."""

        _CheckName(self.name)
        _CheckAccount(self.account)

    def _Key(self) -> tuple[str, Environment, str]:
        """Use the same scoped key for sorting, uniqueness and lookup."""

        return self.account.provider, self.account.environment, self.name


def _UniqueFields(pairs: list[tuple[str, object]]) -> dict[str, object]:
    """Reject repeated JSON fields before an earlier account selection can be lost."""

    fields = dict(pairs)

    if len(fields) != len(pairs):
        raise ValueError("Duplicate field")

    return fields


@dataclass(frozen=True, slots=True)
class AccountAliases:
    """A credential-free directory with one entry per provider, environment and name."""

    bindings: tuple[AccountAlias, ...] = field(repr=False)

    def __post_init__(self) -> None:
        """Reject ambiguous declarations and make input order irrelevant."""

        if type(self.bindings) is not tuple or any(type(row) is not AccountAlias for row in self.bindings):
            raise TypeError("Expected an immutable tuple of account aliases")

        if len({row._Key() for row in self.bindings}) != len(self.bindings):
            raise ValueError("Duplicate alias in the same provider and environment")

        object.__setattr__(self, "bindings", tuple(sorted(self.bindings, key=AccountAlias._Key)))

    def Resolve(
        self,
        name: str,
        *,
        provider: str,
        environment: Environment,
        allowed_accounts: frozenset[AccountRef],
    ) -> AccountRef:
        """Resolve an exact scoped alias without discovery, authentication or dispatch.

        Invalid inputs fail before selection. An unknown alias raises LookupError.
        A stale or unauthorized mapping raises PermissionError even when another
        account is the only one available. No alias or raw ID is used as fallback.
        """

        _CheckName(name)
        _CheckText(provider)

        if not isinstance(environment, Environment):
            raise TypeError("An explicit account environment is required")

        if type(allowed_accounts) is not frozenset:
            raise TypeError("Expected a frozen snapshot of allowed accounts")

        for account in allowed_accounts:
            _CheckAccount(account)

        for row in self.bindings:
            if row._Key() == (provider, environment, name):
                if row.account not in allowed_accounts:
                    raise PermissionError("The mapped account is unavailable in this scope")

                return row.account

        raise LookupError("Unknown account alias in this scope")

    def ToJSON(self) -> str:
        """Return deterministic version 1 JSON for private storage, including native IDs."""

        rows = [
            {
                "name": row.name,
                "provider": row.account.provider,
                "environment": row.account.environment.value,
                "account_id": row.account.account_id,
            }
            for row in self.bindings
        ]

        return json.dumps({"version": 1, "aliases": rows}, sort_keys=True, separators=(",", ":"))

    @classmethod
    def FromJSON(cls, document: str) -> Self:
        """Decode a complete directory or reject it without disclosing the input."""

        if type(document) is not str:
            raise TypeError("Expected account alias JSON text")

        try:
            data = json.loads(document, object_pairs_hook=_UniqueFields)

            if not isinstance(data, dict) or data.keys() != {"version", "aliases"}:
                raise ValueError

            if type(data["version"]) is not int or data["version"] != 1 or not isinstance(data["aliases"], list):
                raise ValueError

            bindings = []

            for row in data["aliases"]:
                if not isinstance(row, dict) or row.keys() != {"name", "provider", "environment", "account_id"}:
                    raise ValueError

                account = AccountRef(row["provider"], Environment(row["environment"]), row["account_id"])
                bindings.append(AccountAlias(row["name"], account))

            return cls(tuple(bindings))

        except (TypeError, ValueError, RecursionError):
            pass

        # Keep the private document and invalid field values out of the exception chain.
        raise ValueError("Invalid account alias document")
