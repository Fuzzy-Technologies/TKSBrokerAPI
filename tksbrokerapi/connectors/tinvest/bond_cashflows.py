"""Decode a previously collected GetBondCoupons response without fetching prices or inferring principal."""

import re
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import date, datetime
from itertools import pairwise

from tksbrokerapi.bond_pricing import BondCoupon
from tksbrokerapi.connectors.tinvest.mapping import Row, _Count, _Required, _Timestamp
from tksbrokerapi.connectors.tinvest.quotations import DecodeMoney, _DecodeAmount
from tksbrokerapi.domain.money import Money
from tksbrokerapi.TKSEnums import TKS_COUPON_TYPES, TKS_DATE_TIME_FORMAT

_FIXED_TYPES = ("COUPON_TYPE_CONSTANT", "COUPON_TYPE_FIX")
# Reject 24:00 before fromisoformat can move an observation to the following day.
_STAMP = re.compile(
    r"\d{4}-\d{2}-\d{2}T(?:[01]\d|2[0-3]):[0-5]\d:[0-5]\d(?:\.\d{1,9})?"
    r"(?:Z|[+-](?:[01]\d|2[0-3]):[0-5]\d)", re.ASCII,
)


@dataclass(frozen=True, slots=True)
class CouponSchedule:
    """Entitled future coupons and a detached calendar of all reported obligations, including past dates."""

    coupons: tuple[BondCoupon, ...] | None
    reason: str | None
    calendar: list[dict[str, object]]

    @property
    def complete(self) -> bool:
        """Return whether the entire remaining fixed coupon stream is usable for pricing."""

        return self.coupons is not None


@dataclass(frozen=True, slots=True)
class _Event:
    """One scoped coupon, preserving the difference between payment, record and accrual dates."""

    number: int
    payment: datetime
    start: datetime
    end: datetime
    period: int
    record: datetime | None
    kind: str
    amount: Money | None

    def CalendarRow(self) -> dict[str, object]:
        """Retain the public UTC calendar fields without passing money through binary floats."""

        return {
            "couponDate": self.payment.strftime(TKS_DATE_TIME_FORMAT),
            "couponNumber": self.number,
            "fixDate": self.record.strftime(TKS_DATE_TIME_FORMAT) if self.record else "",
            "payCurrency": self.amount.currency.lower() if self.amount else "",
            "payOneBond": self.amount.amount if self.amount else None,
            "couponType": TKS_COUPON_TYPES.get(self.kind, "Unknown"),
            "couponStartDate": self.start.strftime(TKS_DATE_TIME_FORMAT),
            "couponEndDate": self.end.strftime(TKS_DATE_TIME_FORMAT),
            "couponPeriod": self.period,
        }


def _CompleteMessage(row: Row) -> bool:
    """Reject explicit continuation, partial or inconsistent evidence before valuation."""

    return (
        row.get("hasNext", False) is False and row.get("partial", False) is False
        and row.get("isPartial", False) is False and row.get("isConsistent", True) is True
        and row.get("nextPageToken", "") == "" and row.get("nextCursor", "") == ""
    )


def _Record(value: object, *, envelope: bool = False) -> Row:
    """Do not treat an error envelope as a coupon or amount."""

    if (
        not isinstance(value, Mapping) or "error" in value or "code" in value
        or (not envelope and not _CompleteMessage(value))
    ):
        raise ValueError("invalid coupon evidence")

    return value


def _Instant(row: Row, field: str) -> datetime:
    """Read an explicit REST timestamp in the same UTC calendar as the request."""

    value = _Required(row, field)

    if not _STAMP.fullmatch(value) or (stamp := _Timestamp(value)) is None:
        raise ValueError("invalid coupon date")

    return stamp


def _DecodeCouponAmount(value: object) -> Money | None:
    """Keep an undenominated coupon unavailable after validating its reported numeric fields."""

    if value is None:
        return None

    row = _Record(value)

    if row.get("currency", "") == "":
        # Undeclared future payments can omit the default-valued protobuf fields.
        amount = _DecodeAmount({"units": row.get("units", 0), "nano": row.get("nano", 0)})
        money = None

    else:
        money = DecodeMoney(row)
        amount = money.amount

    if amount < 0:
        raise ValueError("negative coupon amount")

    return money


def _DecodeEvent(value: object, figi: str) -> _Event:
    """Validate identities and fields before using a coupon for either projection."""

    row = _Record(value)
    number = _Count(row, "couponNumber", positive=True)
    period = _Count(row, "couponPeriod", positive=True)

    if _Required(row, "figi") != figi or number is None or period is None or period >= 2**31:
        raise ValueError("invalid coupon identity or period")

    payment = _Instant(row, "couponDate")
    start = _Instant(row, "couponStartDate")
    end = _Instant(row, "couponEndDate")
    record = _Instant(row, "fixDate") if row.get("fixDate") is not None else None
    amount = _DecodeCouponAmount(row.get("payOneBond"))

    if start.date() >= end.date() or (record and record.date() > payment.date()):
        raise ValueError("invalid coupon dates")

    return _Event(number, payment, start, end, period, record, _Required(row, "couponType"), amount)


def DecodeCouponSchedule(
    payload: object, *, figi: str, settlement: date, maturity: date | None, assume_entitled: bool = False,
    instrument_uid: str | None = None,
) -> CouponSchedule:
    """Select fixed coupons after settlement, requiring continuous periods through documented maturity.

    Require the requested FIGI on each coupon. Any UID aliases supplied by
    the listing, response or its events must agree across the entire issue.
    Assume settlement by the record date qualifies for a scheduled payment.
    Only an omitted record date allows an explicit entitlement assumption.
    A known earlier cutoff, shifted payment date or unknown cash flow requires
    separate evidence. A coupon without a currency keeps its dates and has
    no payment amount. A calendar row never confirms a payment or receipt.
    """

    if (
        type(settlement) is not date or (maturity is not None and type(maturity) is not date)
        or type(assume_entitled) is not bool
    ):
        raise TypeError("expected settlement and maturity dates and a boolean entitlement policy")

    if payload is None:
        return CouponSchedule(None, "missing_coupon_schedule", [])

    try:
        page = _Record(payload, envelope=True)
        rows = page.get("events")

        if rows is None:
            rows = []

        if not isinstance(rows, list):
            return CouponSchedule(None, "invalid_coupon_schedule", [])

        if page.get("figi", figi) != figi:
            raise ValueError("coupon response belongs to another listing")

        events = sorted((_DecodeEvent(row, figi) for row in rows), key=lambda event: event.payment)
        uids = {
            _Required(row, key)
            for row in (page, *rows)
            for key in ("uid", "instrumentUid") if key in row
        }

        if instrument_uid is not None:
            uids.add(instrument_uid)

        if len(uids) > 1:
            raise ValueError("conflicting coupon instrument UIDs")

    except (TypeError, ValueError, OverflowError):
        return CouponSchedule(None, "invalid_coupon_schedule", [])

    if (
        len({event.number for event in events}) != len(events)
        or len({event.payment.date() for event in events}) != len(events)
    ):
        return CouponSchedule(None, "duplicate_coupon", [])

    calendar = [event.CalendarRow() for event in events]

    if not _CompleteMessage(page):
        return CouponSchedule(None, "incomplete_coupon_schedule", calendar)

    if not events:
        return CouponSchedule(None, "missing_coupon_schedule", calendar)

    if maturity is None:
        return CouponSchedule(None, "missing_maturity", calendar)

    if maturity <= settlement:
        return CouponSchedule(None, "matured", calendar)

    future = [event for event in events if event.payment.date() > settlement]

    if (
        not future or future[0].start.date() > settlement or future[-1].payment.date() != maturity
        or any(
            current.number != previous.number + 1 or current.start.date() != previous.end.date()
            for previous, current in pairwise(future)
        )
    ):
        return CouponSchedule(None, "incomplete_coupon_schedule", calendar)

    coupons: list[BondCoupon] = []

    for event in future:
        if event.end.date() != event.payment.date() or (event.end.date() - event.start.date()).days != event.period:
            return CouponSchedule(None, "incomplete_coupon_schedule", calendar)

        if event.kind not in _FIXED_TYPES:
            return CouponSchedule(None, "unsupported_coupon_type", calendar)

        if event.amount is None or not event.amount.amount:
            return CouponSchedule(None, "unknown_coupon_amount", calendar)

        if coupons and event.amount.currency != coupons[0].amount.currency:
            return CouponSchedule(None, "mixed_coupon_currencies", calendar)

        if event.record is None and not assume_entitled:
            return CouponSchedule(None, "unconfirmed_entitlement", calendar)

        if event.record and event.record.date() < settlement:
            return CouponSchedule(None, "coupon_record_date_passed", calendar)

        coupons.append(BondCoupon(event.payment.date(), event.amount, event.period))

    return CouponSchedule(tuple(coupons), None, calendar)
