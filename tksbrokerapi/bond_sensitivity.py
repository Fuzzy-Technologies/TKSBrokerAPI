"""Gross bond duration and convexity for a supplied, frozen path of dated payments.

No network, payment forecasts, yield solving or exercise decisions. A rate
shock changes discounting only. See docs/bond-sensitivity.md for the units.
"""

from dataclasses import dataclass, replace
from datetime import date
from decimal import Context, Decimal, DecimalException, Subnormal, localcontext
from typing import Literal, Protocol

from tksbrokerapi.domain.money import Money

type RateVariable = Literal["annual_effective", "nominal"]
type PaymentCoverage = Literal["scheduled", "assumed", "incomplete", "matured"]


def _Money(value: object) -> Money:
    """Revalidate and detach one exact canonical money value."""

    if (
        type(value) is not Money
        or type(value.amount) is not Decimal
        or not value.amount.is_finite()
        or type(value.currency) is not str
    ):
        raise ValueError("expected exact finite money")

    copied = Money(value.amount, value.currency)

    if copied.currency != value.currency:
        raise ValueError("money currency must already be canonical")

    return copied


class DatedPayment(Protocol):
    """Read the common fields of an entitled coupon or principal payment."""

    @property
    def payment_date(self) -> date:
        """Return the calendar day on which cash is due."""

        ...

    @property
    def kind(self) -> Literal["coupon", "principal"]:
        """Distinguish two payments due on the same day."""

        ...

    @property
    def amount(self) -> Money:
        """Return the gross cash amount per security."""

        ...


@dataclass(frozen=True, slots=True, kw_only=True)
class BondSensitivity:
    """One named scenario. The two price derivatives use an annual decimal rate.

    The dirty present value includes every entitled leg once, without any fee,
    tax or separate accrual adjustment. A missing result always has a reason.
    """

    scenario: str
    source: str
    coverage: PaymentCoverage
    settlement: date
    horizon: date | None
    day_basis: int
    yield_pct: Decimal | None
    rate_variable: RateVariable
    frequency: int
    dirty_present_value: Money | None = None
    macaulay_duration_years: Decimal | None = None
    modified_duration_years: Decimal | None = None
    convexity_years_squared: Decimal | None = None
    reason: str | None = "missing_cash_flows"

    @property
    def status(self) -> Literal["available", "unavailable"]:
        """Distinguish a missing sensitivity from a measured zero."""

        return "available" if self.reason is None else "unavailable"


def CalculateBondSensitivity(
    *, settlement: date, horizon: date | None, cash_flows: tuple[DatedPayment, ...] | None,
    yield_pct: Decimal | None, rate_variable: RateVariable, frequency: int,
    scenario: str, source: str, coverage: PaymentCoverage, day_basis: int = 365,
) -> BondSensitivity:
    """Measure a parallel yield shock over one complete future redemption path.

    Use percentage points (5 means 5 percent). Annual effective rates require
    frequency 1. Nominal rates compound frequency times per year. Times are
    actual days divided by day_basis. Supply a resolved final redemption date
    and entitled payments after settlement. Keep coverage from the original
    projection even if only its positive payments are passed.

    Invalid conventions or contradictory evidence raise. Incomplete evidence,
    a matured path or a missing yield suppress all metrics with a reason.
    """

    if type(settlement) is not date or (horizon is not None and type(horizon) is not date):
        raise TypeError("settlement and redemption require calendar dates")

    if type(day_basis) is not int or day_basis <= 0 or type(frequency) is not int or frequency <= 0:
        raise ValueError("day basis and compounding frequency must be positive integers")

    if (
        type(rate_variable) is not str
        or rate_variable not in ("annual_effective", "nominal")
        or (rate_variable == "annual_effective" and frequency != 1)
    ):
        raise ValueError("choose annual_effective with frequency 1 or a nominal annual rate")

    if yield_pct is not None and (
        type(yield_pct) is not Decimal or not yield_pct.is_finite() or yield_pct <= -100 * frequency
    ):
        raise ValueError("yield must be a finite decimal percent with a positive discount base")

    if type(coverage) is not str or coverage not in ("scheduled", "assumed", "incomplete", "matured"):
        raise ValueError("unknown payment coverage")

    if any(type(label) is not str or not label or label.strip() != label for label in (scenario, source)):
        raise ValueError("scenario and source must identify the frozen payment path")

    result = BondSensitivity(
        scenario=scenario, source=source, coverage=coverage, settlement=settlement, horizon=horizon,
        day_basis=day_basis, yield_pct=yield_pct, rate_variable=rate_variable, frequency=frequency,
    )

    if coverage in ("incomplete", "matured"):
        return replace(result, reason=coverage)

    if horizon is None:
        return replace(result, reason="missing_horizon")

    if horizon <= settlement:
        return replace(result, reason="matured")

    if cash_flows is not None and type(cash_flows) is not tuple:
        raise TypeError("expected a tuple of dated payments")

    if not cash_flows:
        return result

    payments: dict[tuple[date, str], Decimal] = {}
    currency = None

    for flow in cash_flows:
        try:
            day, kind, cash = flow.payment_date, flow.kind, flow.amount

        except AttributeError as error:
            raise TypeError("payment needs a date, kind and money") from error

        if type(day) is not date or not settlement < day <= horizon:
            raise ValueError("payment outside the settlement and redemption window")

        if type(kind) is not str or kind not in ("coupon", "principal") or (day, kind) in payments:
            raise ValueError("expected one coupon or principal per date and kind")

        cash = _Money(cash)

        if cash.amount < 0 or (kind == "principal" and not cash.amount):
            raise ValueError("expected nonnegative coupons and positive redemption money")

        if currency is not None and cash.currency != currency:
            raise ValueError("payments must have a single currency")

        currency = cash.currency
        payments[day, kind] = cash.amount

    if (horizon, "principal") not in payments or currency is None:
        return replace(result, reason="missing_redemption")

    if yield_pct is None:
        return replace(result, reason="missing_yield")

    try:
        with localcontext(Context(prec=60)) as context:
            context.traps[Subnormal] = True
            # Add before dividing to preserve the distance from the negative
            # rate boundary. A fine grid magnifies each period's rounding.
            scale = Decimal(100 * frequency)

            with localcontext() as compounding:
                compounding.prec += Decimal(frequency).adjusted()
                base = (scale + yield_pct) / scale

            if base <= 0 or (yield_pct and base == 1):
                return replace(result, reason="numeric_range")

            price = first = second = Decimal(0)
            period = Decimal(1) / frequency

            for (day, _), amount in sorted(payments.items()):
                years = Decimal((day - settlement).days) / day_basis
                present = amount / base ** (frequency * years)
                price += present
                first += years * present
                second += years * (years + period) * present

            duration = first / price

            return replace(
                result, reason=None, dirty_present_value=Money(price, currency), macaulay_duration_years=duration,
                modified_duration_years=duration / base, convexity_years_squared=second / price / base**2,
            )

    except DecimalException:
        return replace(result, reason="numeric_range")
