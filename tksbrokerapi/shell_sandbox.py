"""Confirm one reviewed sandbox operation, then recover exclusively through reads.

A host supplies a session-bound sandbox port and one private, durable SQLite
journal for every restart. The journal stores opaque request and order IDs,
never credentials or confirmation grants. Keep it separate from shell history.
No live adapter or interactive execution mode is registered by this module.
"""

import hashlib
import json
import sqlite3
from collections.abc import Callable
from contextlib import closing
from dataclasses import dataclass
from datetime import datetime, timedelta
from pathlib import Path
from typing import Protocol

from tksbrokerapi.buying_power import RateLimited
from tksbrokerapi.connectors.contract import AccountRef, Environment
from tksbrokerapi.domain.money import Money
from tksbrokerapi.shell_preview import (
    Cancellation,
    OrderPreview,
    PreviewOrder,
    ReviewSnapshot,
)


@dataclass(frozen=True, slots=True, repr=False)
class SandboxEvidence:
    """Cumulative broker evidence. Final means no further fills are possible."""

    account: AccountRef
    instrument_id: str
    order_id: str
    request_id: str | None
    revision: int
    filled: int
    protected: int
    final: bool
    protection_failed: bool
    posted_fee: Money | None = None


@dataclass(frozen=True, slots=True, repr=False)
class FundingEvidence:
    """One reconciled balance covering the latest cumulative lots per order."""

    account: AccountRef
    covered: frozenset[tuple[str, int]]
    available: Money
    blocked: Money
    collateral: Money | None
    reconciled: bool


class SandboxPort(Protocol):
    """Provide one explicit sandbox route with bounded, single-attempt calls."""

    account: AccountRef
    session_id: str
    can_write: bool

    def Current(self) -> ReviewSnapshot:
        """Capture the latest selection, terms and operator input without writing."""
        ...

    def SendSandbox(self, review: ReviewSnapshot) -> SandboxEvidence | None:
        """Send the exact reviewed sandbox action once, without retry or fallback."""
        ...

    def ByRequest(self, account: AccountRef, request_id: str) -> SandboxEvidence | None:
        """Look up a submission using its original request key."""
        ...

    def ByOrder(self, account: AccountRef, order_id: str) -> SandboxEvidence | None:
        """Look up the targeted order after a cancellation attempt."""
        ...

    def Positions(self, account: AccountRef) -> FundingEvidence:
        """Reconcile detailed fills, available funds, reservations and collateral."""
        ...


@dataclass(frozen=True, slots=True)
class SandboxResult:
    """Report confirmed quantities in lots independently of fee availability."""

    filled: int
    protected: int
    unresolved: bool
    protection_failed: bool
    posted_fee: Money | None

    @property
    def Exposed(self) -> int:
        """Return filled lots without confirmed protection."""

        return self.filled - self.protected


class SandboxDesk:
    """Manage a single terminal session. Never replay a claim after interruption."""

    def __init__(
        self, port: SandboxPort, journal: Path, now: Callable[[], datetime], *, collateral_required: bool,
    ) -> None:
        """Open an operator-owned recovery file. Each desk belongs to one UI thread."""

        self._port = port
        self._account = port.account
        self._session = port.session_id
        self._now = now
        self._pending: OrderPreview | None = None
        self._journal = journal
        self._collateral = collateral_required
        self._retry_at: datetime | None = None

        if (
            not self._Scoped() or type(collateral_required) is not bool
            or not isinstance(journal, Path) or journal.name == ":memory:"
        ):
            raise ValueError("explicit sandbox session and durable journal required")

        route = (self._account.provider, self._account.environment.value, self._account.account_id)
        self._scope = hashlib.sha256(json.dumps(route).encode()).hexdigest()

        with closing(self._Open()) as db, db:
            db.execute("""
                CREATE TABLE IF NOT EXISTS actions (
                    scope TEXT, request TEXT, instrument TEXT, target TEXT, lots INTEGER, stop_request TEXT,
                    broker_id TEXT, revision INTEGER DEFAULT -1, filled INTEGER DEFAULT 0, protected INTEGER DEFAULT 0,
                    unresolved INTEGER DEFAULT 1, failed INTEGER DEFAULT 0, dirty INTEGER DEFAULT 0,
                    fee TEXT, currency TEXT, PRIMARY KEY (scope, request)
                )
            """)

    def _Open(self) -> sqlite3.Connection:
        """Use committed transactions to serialize independent controllers."""

        db = sqlite3.connect(self._journal, timeout=1)
        db.row_factory = sqlite3.Row
        return db

    def _Scoped(self) -> bool:
        """Reject a changed route or credential generation, even for the same ID."""

        return (
            type(self._account) is AccountRef and self._account.environment is Environment.SANDBOX
            and self._port.account == self._account and self._port.session_id == self._session
        )

    def _Validate(self, review: OrderPreview) -> None:
        """Recheck the current form, expiry, route and permission together."""

        if not self._Scoped() or self._port.can_write is not True:
            raise PermissionError("sandbox selection changed")

        current = self._port.Current()
        review.RequireCurrent(current, self._now())

        if (
            current.account != self._account or current.session_id != self._session
            or not self._Scoped() or self._port.can_write is not True
        ):
            raise PermissionError("sandbox selection changed")

    def Review(self) -> OrderPreview:
        """Retire the preceding prompt and issue one non-persistent confirmation."""

        self._pending = None

        if not self._Scoped():
            raise PermissionError("sandbox session changed")

        snapshot = self._port.Current()

        if snapshot.account != self._account or snapshot.session_id != self._session or not self._Scoped():
            raise PermissionError("sandbox selection changed")

        self._pending = PreviewOrder(snapshot, self._now())
        return self._pending

    def Confirm(self, review: OrderPreview, *, accepted: bool) -> SandboxResult | None:
        """Consume this exact prompt. A durable claim precedes every possible send."""

        pending, self._pending = self._pending, None

        if accepted is not True or pending is None or review is not pending:
            return None

        self._Validate(review)
        snapshot = review.snapshot
        action = snapshot.action
        stop_key = snapshot.protection.request_id if snapshot.protection is not None else None
        target = None
        revision = -1

        if isinstance(action, Cancellation):
            target, lots, revision = action.order_id, action.remaining_lots, action.order_revision
        else:
            lots = action.lots

        with closing(self._Open()) as db, db:
            db.execute("BEGIN IMMEDIATE")
            blocked = db.execute(
                """SELECT 1 FROM actions WHERE scope=? AND
                   (unresolved OR failed OR dirty OR request IN (?,?) OR stop_request IN (?,?))""",
                (self._scope, action.request_id, stop_key, action.request_id, stop_key),
            ).fetchone()

            if blocked:
                raise RuntimeError("account paused or request already claimed")

            db.execute(
                """INSERT INTO actions(scope, request, instrument, target, lots, stop_request, revision)
                   VALUES(?,?,?,?,?,?,?)""",
                (self._scope, action.request_id, action.instrument_id, target, lots, stop_key, revision),
            )

        # A crash on either side of this boundary leaves a read-only recovery key.
        self._Validate(review)

        try:
            reply = self._port.SendSandbox(snapshot)
        except Exception:  # noqa: BLE001 - A failed response can follow an accepted write.
            reply = None

        return self._Record(action.request_id, reply)

    def _Row(self, db: sqlite3.Connection, request: str) -> sqlite3.Row:
        """Keep request keys bound to their initiating account."""

        row: sqlite3.Row | None = db.execute(
            "SELECT * FROM actions WHERE scope=? AND request=?", (self._scope, request),
        ).fetchone()

        if row is None:
            raise LookupError("unknown sandbox request")

        return row

    def Pending(self) -> tuple[str, ...]:
        """Retrieve unresolved request keys for the recovery controller only."""

        with closing(self._Open()) as db:
            return tuple(row[0] for row in db.execute(
                "SELECT request FROM actions WHERE scope=? AND (unresolved OR failed OR dirty)", (self._scope,),
            ))

    def Reconcile(self, request: str) -> SandboxResult:
        """Recover by submission key or scoped cancellation target. Never send."""

        if not self._Scoped():
            raise PermissionError("sandbox session changed")

        with closing(self._Open()) as db:
            target = self._Row(db, request)["target"]

        try:
            evidence = (
                self._port.ByOrder(self._account, target) if target is not None
                else self._port.ByRequest(self._account, request)
            )
        except Exception:  # noqa: BLE001 - Preserve the claim without exposing adapter diagnostics.
            evidence = None

        return self._Record(request, evidence)

    def _Record(self, request: str, report: SandboxEvidence | None) -> SandboxResult:
        """Ignore foreign or regressive evidence. Never clear a protection failure."""

        if not self._Scoped():
            raise PermissionError("sandbox session changed")

        with closing(self._Open()) as db, db:
            db.execute("BEGIN IMMEDIATE")
            old = self._Row(db, request)
            target = old["target"]

            if (
                type(report) is SandboxEvidence and report.account == self._account
                and report.instrument_id == old["instrument"] and type(report.order_id) is str
                and report.order_id.strip() and old["broker_id"] in (None, report.order_id)
                and (report.request_id == request if target is None else report.order_id == target)
                and type(report.revision) is int and report.revision > old["revision"]
                and type(report.filled) is int and type(report.protected) is int
                and old["filled"] <= report.filled and old["protected"] <= report.protected <= report.filled
                and (target is not None or report.filled <= old["lots"])
                and type(report.final) is bool and type(report.protection_failed) is bool
                and (report.posted_fee is None or (type(report.posted_fee) is Money and report.posted_fee.amount >= 0))
                and (old["unresolved"] or (report.final and report.filled == old["filled"]))
            ):
                fee = report.posted_fee
                unresolved = not report.final or (old["stop_request"] is not None and report.filled > report.protected)
                changed = report.filled > old["filled"] or report.protected > old["protected"]
                db.execute(
                    """UPDATE actions SET broker_id=?, revision=?, filled=?, protected=?, unresolved=?,
                       failed=failed OR ?, dirty=dirty OR ?, fee=COALESCE(?,fee), currency=COALESCE(?,currency)
                       WHERE scope=? AND request=?""",
                    (report.order_id, report.revision, report.filled, report.protected, unresolved,
                     report.protection_failed, changed, str(fee.amount) if fee else None, fee.currency if fee else None,
                     self._scope, request),
                )

            row = self._Row(db, request)
            return SandboxResult(
                row["filled"], row["protected"], bool(row["unresolved"]), bool(row["failed"]),
                Money(row["fee"], row["currency"]) if row["fee"] is not None else None,
            )

    def _Coverage(self, db: sqlite3.Connection) -> tuple[tuple[str, str, int, int], ...]:
        """Track fill and reservation revisions during an in-flight positions read."""

        return tuple((row[0], row[1], row[2], row[3]) for row in db.execute(
            "SELECT request, broker_id, filled, revision FROM actions WHERE scope=? AND filled>0 ORDER BY request",
            (self._scope,),
        ))

    def RefreshFunds(self) -> bool:
        """Perform at most one positions read, respecting a provider retry deadline."""

        if not self._Scoped() or (self._retry_at is not None and self._now() < self._retry_at):
            return False

        with closing(self._Open()) as db:
            before = self._Coverage(db)

        expected: dict[str, int] = {}

        for _, order_id, filled, _ in before:
            expected[order_id] = max(filled, expected.get(order_id, 0))

        try:
            row = self._port.Positions(self._account)
        except RateLimited as error:
            try:
                self._retry_at = self._now() + timedelta(seconds=error.retry_after)
            except (TypeError, OverflowError, ValueError):
                self._retry_at = datetime.max.replace(tzinfo=self._now().tzinfo)
            return False
        except (OSError, RuntimeError, ValueError):
            return False

        if (
            type(row) is not FundingEvidence or row.account != self._account or not self._Scoped()
            or row.reconciled is not True or type(row.covered) is not frozenset
            or row.covered != frozenset(expected.items()) or any(type(size) is not int for _, size in row.covered)
            or (self._collateral and row.collateral is None)
            or any(type(m) is not Money or m.amount < 0 for m in (row.available, row.blocked))
            or row.available.currency != row.blocked.currency
            or (row.collateral is not None and (
                type(row.collateral) is not Money or row.collateral.amount < 0
                or row.collateral.currency != row.available.currency
            ))
        ):
            return False

        with closing(self._Open()) as db, db:
            db.execute("BEGIN IMMEDIATE")

            if self._Coverage(db) != before:
                return False

            db.execute("UPDATE actions SET dirty=0 WHERE scope=?", (self._scope,))
            return True
