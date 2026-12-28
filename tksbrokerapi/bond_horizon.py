"""Reconcile one allocated bond position at a caller-selected sale or redemption.

All dates belong to the supplied settlement calendar. Resolve the trade date,
settlement lag and holidays before calling. The caller binds the schedule to
the selected instrument and supplies reconciled receipts through valuation.
No schedule event, passage of time or issuer report establishes posted cash.
"""

from dataclasses import dataclass, replace
from datetime import UTC, date, datetime
from decimal import Context, Decimal, Inexact, InvalidOperation, Overflow, localcontext

from tksbrokerapi.bond_cashflows import (
    BondPayment,
    BondProjection,
    BondSchedule,
    CouponEstimate,
    ProjectBondCashFlows,
)
from tksbrokerapi.connectors.contract import InstrumentKind
from tksbrokerapi.domain.money import FxRate, Money, OrderCharges
from tksbrokerapi.exit_profit import (
    EstimateExitProfit,
    ExitBasis,
    ExitOrigin,
    ExitReceipt,
    ExitResult,
    ExitSale,
)
from tksbrokerapi.ledger import LEDGER_PRECISION, MeasurePerformance, Performance


@dataclass(frozen=True, slots=True, kw_only=True)
class BondHorizon:
    """Pre-tax cash at one settlement for the selected units in their native currency.

    The projection and detached rights are per security. Projected totals sum
    only known legs through settlement, even for an incomplete calendar. Check
    projection.gaps before treating these subtotals as complete. Posted cash
    is independent. The nested exit values only the sale and prior receipts.
    The holding result also includes projected legs. It remains unavailable
    for incomplete economics. A redemption has no sale or post-maturity accrual.
    """

    basis: ExitBasis
    exit_date: date
    settlement_date: date
    projection: BondProjection
    exit: ExitResult | None
    acquisition_outlay: Money | None
    posted_income: Money | None
    posted_principal: Money | None
    projected_income: Money
    projected_principal: Money
    pending_entitlements: tuple[BondPayment, ...]
    holding: Performance | None


def _CheckHistory(basis: ExitBasis, valuation: date, entry_settlement: date, currency: str) -> None:
    """Require a single allocation and forbid forecasting a receipt as historical cash."""

    if (
        not isinstance(basis, ExitBasis) or basis.kind is not InstrumentKind.BOND
        or not isinstance(basis.charges, OrderCharges) or not isinstance(basis.clean_cost, Money)
        or type(basis.units) is not int or basis.units <= 0
    ):
        raise TypeError("expected an allocated bond basis with positive whole units")

    if (
        not isinstance(basis.at, datetime) or basis.at.utcoffset() is None
        or basis.at.date() > min(valuation, entry_settlement)
        or any(not isinstance(value, str) or not value.strip() for value in (basis.source, basis.instrument_id))
    ):
        raise ValueError("the bond acquisition must be identified and known by valuation and settlement")

    if basis.fx is not None and (not isinstance(basis.fx, FxRate) or basis.fx.base_currency != currency):
        raise ValueError("the acquisition exchange rate must convert the principal currency")

    charges = basis.charges

    for cash in (basis.clean_cost, charges.posted_fee, charges.estimated_fee, charges.accrued_interest):
        if cash is not None and (not isinstance(cash, Money) or cash.currency != currency or cash.amount < 0):
            raise ValueError("entry costs require nonnegative cash in the principal currency")

    if basis.receipts is None:
        return

    if type(basis.receipts) is not tuple:
        raise TypeError("posted receipts must be an immutable tuple")

    seen = set()

    for item in basis.receipts:
        if (
            not isinstance(item, ExitReceipt) or not isinstance(item.at, datetime)
            or item.at.utcoffset() is None or not isinstance(item.source, str) or not item.source.strip()
            or item.at.astimezone(UTC) < basis.at.astimezone(UTC)
            or not entry_settlement <= item.at.date() <= valuation
        ):
            raise ValueError("posted receipts must belong to the settled holding through valuation")

        if item.fx is not None and (not isinstance(item.fx, FxRate) or item.fx.base_currency != currency):
            raise ValueError("each receipt exchange rate must convert the principal currency")

        key = item.at.astimezone(UTC), item.source

        if key in seen:
            raise ValueError("duplicate bond receipt")

        seen.add(key)

        for amount in (item.income, item.principal):
            if not isinstance(amount, Money) or amount.currency != currency or amount.amount < 0:
                raise ValueError("posted receipts require nonnegative cash in the principal currency")


def _CheckCapital(basis: ExitBasis, projection: BondProjection) -> None:
    """Bound each posting by eligible reductions through its date, including delayed partial receipts."""

    schedule = projection.schedule
    entry = projection.settlement

    if not basis.receipts or entry < schedule.opening_date:
        return

    reductions = sorted((
        leg for leg in schedule.payments if leg.kind == "principal" and leg.payment_date > entry
        and (leg.record_date is None or entry <= leg.record_date)
    ), key=lambda leg: leg.payment_date)
    available = Decimal(0)
    index = 0

    for item in sorted(basis.receipts, key=lambda receipt: receipt.at.date()):
        day = item.at.date()

        if day > schedule.covered_through and (
            schedule.maturity is None or schedule.maturity > schedule.covered_through
        ):
            return

        while index < len(reductions) and reductions[index].payment_date <= day:
            amount = reductions[index].amount

            if amount is None:
                # The projection already blocks total P&L across this gap.
                return

            available += amount.amount * basis.units
            index += 1

        available -= item.principal.amount

        if available < 0:
            raise ValueError("posted principal exceeds eligible reductions through the receipt date")


def _Sale(
    basis: ExitBasis, projection: BondProjection, exit_date: date, sale: ExitSale | None,
) -> ExitResult | None:
    """Bind the percent quote to the balance at settlement, never to an earlier mark."""

    redemption = next((
        item.day for item in projection.marks if item.outstanding is not None and not item.outstanding.amount
    ), projection.schedule.maturity)
    mark = projection.marks[-1] if projection.marks else None
    balance = mark.outstanding if mark is not None else None
    nominal = balance if mark is not None and mark.day == projection.horizon else None

    if redemption is not None and projection.horizon >= redemption:
        if exit_date < redemption:
            raise ValueError("settlement lag cannot backdate redemption to an earlier exit")

        if sale is not None:
            raise ValueError("a redemption horizon cannot include a sale")

        return None

    if (
        not isinstance(sale, ExitSale) or sale.origin is not ExitOrigin.SCENARIO
        or not isinstance(sale.at, datetime) or sale.at.date() != exit_date
    ):
        raise ValueError("a live bond needs a scenario quote for the requested exit date")

    if sale.nominal is not None and sale.nominal != nominal:
        raise ValueError("supplied sale nominal disagrees with the settled principal")

    return EstimateExitProfit(basis, replace(sale, nominal=nominal))


def _TerminalCash(basis: ExitBasis) -> tuple[Money | None, Money | None, Money | None]:
    """Recover acquisition outlay and posted history without manufacturing an exit trade."""

    currency = basis.clean_cost.currency
    charges = basis.charges
    fee = charges.posted_fee if charges.posted_fee is not None else charges.estimated_fee
    outlay = None

    if fee is not None and charges.accrued_interest is not None:
        outlay = Money(basis.clean_cost.amount + charges.accrued_interest.amount + fee.amount, currency)

    if basis.receipts is None:
        return outlay, None, None

    income = sum((item.income.amount for item in basis.receipts), Decimal(0))
    principal = sum((item.principal.amount for item in basis.receipts), Decimal(0))

    return outlay, Money(income, currency), Money(principal, currency)


def EstimateBondHorizon(
    schedule: BondSchedule, basis: ExitBasis, *, valuation: date, entry_settlement: date,
    exit_date: date, settlement_date: date, sale: ExitSale | None = None,
    estimates: tuple[CouponEstimate, ...] = (),
) -> BondHorizon:
    """Evaluate one sale or terminal cash result without a broker, clock or calendar lookup.

    Supply a percent scenario for a live bond. The projected residual principal
    at settlement determines clean proceeds. Supply no sale at or after final
    redemption. Neither exit nor settlement can backdate terminal cash.
    Charges and receipts already cover all selected units. Accrual
    and fees require explicit zero when free. Only scheduled legs strictly after
    both valuation and entry settlement are added to posted history.

    Payment dates through exit settlement are inclusive. For later payments,
    entry settlement by the record date and sale settlement strictly afterwards
    leave the seller a detached right. These known rights are listed separately,
    without discounting or contributing to current cash or holding P&L.

    Use timestamps expressed in the settlement calendar's local time. Conflicts
    in dates, units or evidence raise. Missing inputs or calendar gaps withhold
    the dependent holding result. Decimal arithmetic rejects precision loss.
    """

    if any(type(day) is not date for day in (valuation, entry_settlement, exit_date, settlement_date)):
        raise TypeError("expected resolved bond calendar dates")

    if not max(valuation, entry_settlement) <= exit_date <= settlement_date:
        raise ValueError("the exit must follow the entry and valuation, and cannot follow its settlement")

    projection = ProjectBondCashFlows(
        schedule, valuation=valuation, settlement=entry_settlement, horizon=settlement_date, estimates=estimates,
    )
    currency = schedule.nominal.currency
    _CheckHistory(basis, valuation, entry_settlement, currency)

    if (schedule.maturity is not None and entry_settlement >= schedule.maturity) or any(
        mark.day <= entry_settlement and mark.outstanding is not None and not mark.outstanding.amount
        for mark in projection.marks
    ):
        raise ValueError("a new position cannot settle at or after redemption")

    pending = tuple(sorted(
        (leg for leg in schedule.payments if leg.payment_date > settlement_date
         and leg.record_date is not None and entry_settlement <= leg.record_date < settlement_date),
        key=lambda leg: (leg.payment_date, leg.kind),
    ))
    result = _Sale(basis, projection, exit_date, sale)
    proceeds: Money | None

    with localcontext(Context(prec=LEDGER_PRECISION, traps=[Inexact, InvalidOperation, Overflow])):
        _CheckCapital(basis, projection)

        if result is None:
            outlay, income, principal = _TerminalCash(basis)
            proceeds = Money(0, currency)

        else:
            outlay, income, principal = result.acquisition_outlay, result.income, result.returned_principal
            proceeds = result.net_proceeds

        coupons = capital = Decimal(0)

        for flow in projection.cash_flows:
            if flow.kind == "coupon":
                coupons += flow.amount.amount * basis.units

            else:
                capital += flow.amount.amount * basis.units

        holding = None

        if (
            not projection.gaps and proceeds is not None and outlay is not None
            and income is not None and principal is not None
        ):
            value = proceeds.amount + income.amount + principal.amount + coupons + capital
            holding = MeasurePerformance(currency, outlay.amount, value)

        return BondHorizon(
            basis=basis, exit_date=exit_date, settlement_date=settlement_date, projection=projection,
            exit=result, acquisition_outlay=outlay, posted_income=income, posted_principal=principal,
            projected_income=Money(coupons, currency), projected_principal=Money(capital, currency),
            pending_entitlements=pending, holding=holding,
        )
