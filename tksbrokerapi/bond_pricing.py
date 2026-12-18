"""Price a single deterministic bullet bond using settlement-calendar dates.

All amounts are per security. Inputs and outputs are unrounded. Effective annual
yield discounts entitled cash against the dirty price under ACT/day_basis.
The next-coupon yield uses MOEX formulas (16) and (26), June 2026 edition, without an
annualization factor. Annual coupon cash, if separately supplied, has its own
yield. The contractual coupon rate is never estimated from rounded payments.
"""

from dataclasses import dataclass
from datetime import date
from decimal import Context, Decimal, Inexact, localcontext
from itertools import pairwise
from typing import Literal

from tksbrokerapi.domain.money import CleanBondValue, Money, Quotation


@dataclass(frozen=True, slots=True)
class BondCoupon:
    """One entitled future payment, amount per bond and its full accrual period."""

    payment_date: date
    amount: Money
    period_days: int


@dataclass(frozen=True, slots=True)
class BondCashFlow:
    """One future payment. A coupon and principal may share a date."""

    payment_date: date
    amount: Money
    kind: Literal["coupon", "principal"]


@dataclass(frozen=True, slots=True)
class BondPricing:
    """Gross metrics in percentage points, calendar days and cash per security.

    Repricing error is present value minus dirty cash in the same currency.
    Missing values have a reason. No status implies receipt of a payment.
    """

    settlement: date
    day_basis: int
    clean_price: Money | None
    dirty_price: Money | None
    acquisition_outlay: Money | None
    discount_to_par_pct: Decimal | None
    coupon_rate_pct: Decimal | None
    current_coupon_yield_pct: Decimal | None
    annual_coupon_cash_yield_pct: Decimal | None
    yield_to_maturity_pct: Decimal | None
    repricing_error: Decimal | None
    days_to_maturity: int | None
    days_to_next_coupon: int | None
    next_coupon_date: date | None
    next_coupon_amount: Money | None
    next_coupon_period_days: int | None
    cash_flows: tuple[BondCashFlow, ...] | None
    reasons: tuple[tuple[str, str], ...]

    def Reason(self, field_name: str) -> str | None:
        """Return the unavailable reason for one metric, rejecting unknown names."""

        if field_name == "reasons" or field_name not in self.__dataclass_fields__:
            raise KeyError(field_name)

        return dict(self.reasons).get(field_name)

    def Status(self, field_name: str) -> str:
        """Return a machine-readable status without substituting a zero."""

        return "available" if self.Reason(field_name) is None else "unavailable"


def _Calendar(settlement: date, day_basis: int) -> None:
    """Do not silently truncate intraday time or select an annual basis."""

    if type(settlement) is not date:
        raise TypeError("settlement must be a calendar date")

    if type(day_basis) is not int or day_basis <= 0:
        raise ValueError("the ACT basis must be a positive number of days")


def _Amounts(*amounts: Money | None) -> None:
    """Require one denomination for every supplied cash amount."""

    if any(value is not None and not isinstance(value, Money) for value in amounts):
        raise TypeError("bond cash inputs must be Money values")

    if len({value.currency for value in amounts if value is not None}) > 1:
        raise ValueError("bond cash flows and prices require the same currency")


def _AddCash(price: Money, cost: Money) -> Money:
    """Preserve both decimal scales even when a supplied accrual has many digits."""

    if price.amount.is_zero():
        return cost

    if cost.amount.is_zero():
        return price

    left, right = price.amount, cost.amount
    digits = max(left.adjusted(), right.adjusted()) - min(
        int(left.as_tuple().exponent), int(right.as_tuple().exponent),
    ) + 2

    if digits > len(left.as_tuple().digits) + len(right.as_tuple().digits) + 1000:
        raise ValueError("bond cash scales are too far apart for exact addition")

    with localcontext(Context(prec=digits)) as exact:
        exact.traps[Inexact] = True

        return Money(left + right, price.currency)


def RepriceBond(
    *, settlement: date, cash_flows: tuple[BondCashFlow, ...], yield_pct: Decimal, day_basis: int = 365,
) -> Money:
    """Discount dated payments to a dirty cash price at an annual effective percent.

    Each leg must be identified once. Use a single currency, positive future
    amounts and a yield strictly above -100 percent.
    """

    _Calendar(settlement, day_basis)

    if not isinstance(yield_pct, Decimal) or not yield_pct.is_finite() or yield_pct <= -100:
        raise ValueError("expected finite annual yield above -100 percent")

    if not cash_flows or any(
        not isinstance(flow, BondCashFlow) or not isinstance(flow.amount, Money) for flow in cash_flows
    ):
        raise ValueError("expected future payments")

    _Amounts(*(flow.amount for flow in cash_flows))
    seen = set()

    with localcontext(Context(prec=60)):
        # Preserve the distance to -100% before division rounds the negative yield.
        factor = (100 + yield_pct) / 100 if yield_pct < 0 else 1 + yield_pct / 100
        present = Money(0, cash_flows[0].amount.currency)

        for flow in cash_flows:
            key = flow.payment_date, flow.kind

            if (
                type(flow.payment_date) is not date or flow.payment_date <= settlement
                or flow.kind not in ("coupon", "principal") or flow.amount.amount <= 0 or key in seen
            ):
                raise ValueError("expected unique, positive future coupons or principal payments")

            seen.add(key)
            payment = flow.amount

            if yield_pct:
                years = Decimal((flow.payment_date - settlement).days) / day_basis
                payment = Money(payment.amount / factor ** years, payment.currency)

            # The yield solver is numerical. Its working precision must never truncate the sum.
            present = _AddCash(present, payment)

        return present


def _EffectiveYield(
    settlement: date, flows: tuple[BondCashFlow, ...], dirty: Money, day_basis: int,
) -> tuple[Decimal, Decimal]:
    """Solve for the positive daily discount factor, then reprice using annual yield.

    Positive future cash makes the present value strictly increasing in this
    factor. The terminal principal alone bounds the upper endpoint. Integer
    powers keep the iterations independent of day-count rounding.
    """

    amounts = tuple(((flow.payment_date - settlement).days, flow.amount.amount) for flow in flows)
    days, principal = amounts[-1]
    low = Decimal(0)
    high = max(Decimal(1), (dirty.amount / principal) ** (Decimal(1) / days)).next_plus()
    tolerance = min(Decimal("1e-14"), dirty.amount * Decimal("1e-30"))

    undiscounted = Money(0, dirty.currency)

    for flow in flows:
        undiscounted = _AddCash(undiscounted, flow.amount)

    if undiscounted == dirty:
        rate = Decimal(0)

    else:
        for _ in range(200):
            discount = (low + high) / 2
            value = sum(amount * discount ** term for term, amount in amounts)

            if abs(value - dirty.amount) <= tolerance:
                break

            if value > dirty.amount:
                high = discount

            else:
                low = discount

        else:
            raise ArithmeticError("yield did not converge")

        rate = (discount ** (-day_basis) - 1) * 100

    if rate <= -100 or not rate.is_finite():
        raise ArithmeticError("annual yield outside the representable range")

    price = RepriceBond(settlement=settlement, cash_flows=flows, yield_pct=rate, day_basis=day_basis)
    error = price.amount - dirty.amount

    if abs(error) > min(Decimal("1e-10"), dirty.amount * Decimal("1e-18")):
        raise ArithmeticError("yield failed the dirty price residual check")

    return rate, error


def _Schedule(
    settlement: date, maturity: date | None, coupons: tuple[BondCoupon, ...] | None, zero_coupon: bool,
) -> tuple[tuple[BondCoupon, ...], str | None]:
    """Keep a known next payment even when the tail of a schedule is incomplete."""

    if zero_coupon:
        if coupons:
            raise ValueError("a zero-coupon issue cannot also have scheduled coupons")

        return (), None

    if not coupons:
        return (), "unknown_schedule"

    for coupon in coupons:
        if (
            type(coupon.payment_date) is not date or coupon.payment_date <= settlement
            or type(coupon.period_days) is not int or coupon.period_days <= 0
            or not isinstance(coupon.amount, Money) or coupon.amount.amount <= 0
            or (maturity is not None and coupon.payment_date > maturity)
        ):
            return (), "invalid_coupon"

    ordered = tuple(sorted(coupons, key=lambda flow: flow.payment_date))

    if len({item.payment_date for item in ordered}) != len(ordered):
        return (), "duplicate_coupon"

    if (ordered[0].payment_date - settlement).days > ordered[0].period_days:
        return (), "missing_next_coupon"

    if ordered[-1].payment_date != maturity or any(
        (later.payment_date - earlier.payment_date).days != later.period_days
        for earlier, later in pairwise(ordered)
    ):
        return ordered, "incomplete_schedule"

    return ordered, None


def PriceBond(
    *,
    settlement: date,
    maturity: date | None,
    nominal: Money | None,
    quote: Quotation | None,
    accrued_interest: Money | None,
    coupons: tuple[BondCoupon, ...] | None = None,
    zero_coupon: bool = False,
    coupon_rate_pct: Decimal | None = None,
    annual_coupon_cash: Money | None = None,
    fee: Money | None = None,
    day_basis: int = 365,
    perpetual: bool = False,
    amortizing: bool = False,
    unresolved_option: bool = False,
    uncertain_flows: bool = False,
) -> BondPricing:
    """Value one bond without inferring cash, entitlement, maturity or a zero coupon.

    Pass dates in the settlement calendar and only future entitled coupons.
    A documented zero-coupon issue requires explicit zero coupon accrual for
    valuation. Missing accrual remains unknown. Enter trading costs as a fee.
    Supply a percent-of-face quote and one currency. Fee is an optional,
    nonnegative entry expense, excluded from gross YTM. Incompatible units or
    contradictory input conventions raise. Missing or unsupported observations
    suppress only the metrics which rely on them. Calendar distance is zero on
    the maturity date and unavailable afterward. Annualized yield requires a
    positive horizon.
    """

    _Calendar(settlement, day_basis)

    if maturity is not None and type(maturity) is not date:
        raise TypeError("maturity must be a calendar date")

    if quote is not None and (not isinstance(quote, Quotation) or quote.unit != "percent"):
        raise ValueError("a bond quote must be a percent of outstanding principal")

    if any(type(flag) is not bool for flag in (zero_coupon, perpetual, amortizing, unresolved_option, uncertain_flows)):
        raise TypeError("bond scenario flags must be explicit booleans")

    if coupon_rate_pct is not None and (
        not isinstance(coupon_rate_pct, Decimal) or not coupon_rate_pct.is_finite() or coupon_rate_pct < 0
    ):
        raise ValueError("expected a nonnegative contractual percentage")

    if coupons is not None and (
        not isinstance(coupons, tuple) or not all(isinstance(item, BondCoupon) for item in coupons)
    ):
        raise TypeError("expected a tuple of entitled coupon payments")

    _Amounts(nominal, accrued_interest, annual_coupon_cash, fee, *(item.amount for item in coupons or ()))

    if annual_coupon_cash is not None and annual_coupon_cash.amount < 0:
        raise ValueError("expected nonnegative annual coupon cash")

    if zero_coupon and (
        coupon_rate_pct or (annual_coupon_cash and annual_coupon_cash.amount)
        or (accrued_interest and accrued_interest.amount)
    ):
        raise ValueError("a zero-coupon issue cannot have coupon income or accrued coupon interest")

    reasons: dict[str, str] = {}

    def Missing(reason: str, *names: str) -> None:
        """Attach one cause to each dependent metric."""

        for name in names:
            reasons[name] = reason

    ordered, schedule_error = _Schedule(settlement, maturity, coupons, zero_coupon)
    days = None

    if perpetual:
        Missing("perpetual", "days_to_maturity")

    elif maturity is None:
        Missing("unknown_maturity", "days_to_maturity")

    elif maturity < settlement:
        Missing("matured", "days_to_maturity")

    else:
        days = (maturity - settlement).days

    upcoming = ordered[0] if ordered else None

    if upcoming is None:
        Missing(
            schedule_error or "zero_coupon", "next_coupon_date", "days_to_next_coupon",
            "next_coupon_amount", "next_coupon_period_days",
        )

    if zero_coupon:
        coupon_rate_pct = Decimal(0)

    elif coupon_rate_pct is None:
        Missing("unknown_contractual_rate", "coupon_rate_pct")

    clean = dirty = outlay = None
    discount = current = annual = None
    rate = residual = flows = None

    with localcontext(Context(prec=60)):
        if nominal is None or nominal.amount <= 0:
            Missing("missing_principal" if nominal is None else "invalid_principal", "clean_price")

        elif quote is None or quote.value <= 0:
            Missing("missing_quote" if quote is None else "invalid_quote", "clean_price")

        else:
            clean = CleanBondValue(quote, nominal)
            discount = 100 - quote.value

        if clean is None:
            Missing(
                reasons["clean_price"], "discount_to_par_pct", "dirty_price",
                "current_coupon_yield_pct", "annual_coupon_cash_yield_pct",
            )

        else:
            if zero_coupon:
                current = annual = Decimal(0)

            else:
                if upcoming:
                    current = 100 * upcoming.amount.amount / clean.amount

                else:
                    Missing(reasons["next_coupon_date"], "current_coupon_yield_pct")

                if annual_coupon_cash is None:
                    Missing("unknown_annual_coupon_cash", "annual_coupon_cash_yield_pct")

                else:
                    annual = 100 * annual_coupon_cash.amount / clean.amount

            if accrued_interest is None or accrued_interest.amount < 0:
                Missing("missing_accrual" if accrued_interest is None else "invalid_accrual", "dirty_price")

            else:
                dirty = _AddCash(clean, accrued_interest)

        if dirty is None:
            Missing(reasons["dirty_price"], "acquisition_outlay")

        elif fee is None or fee.amount < 0:
            Missing("missing_fee" if fee is None else "invalid_fee", "acquisition_outlay")

        else:
            outlay = _AddCash(dirty, fee)

        if amortizing:
            Missing("amortizing", "cash_flows")

        elif unresolved_option:
            Missing("unresolved_option", "cash_flows")

        elif uncertain_flows:
            Missing("uncertain_flows", "cash_flows")

        elif maturity is None or not days:
            Missing(reasons.get("days_to_maturity", "matured"), "cash_flows")

        elif schedule_error:
            Missing(schedule_error, "cash_flows")

        elif nominal is None or nominal.amount <= 0:
            Missing(reasons["clean_price"], "cash_flows")

        else:
            flows = tuple(BondCashFlow(item.payment_date, item.amount, "coupon") for item in ordered)
            flows += (BondCashFlow(maturity, nominal, "principal"),)

        if flows is None or dirty is None:
            Missing(reasons.get("cash_flows") or reasons["dirty_price"], "yield_to_maturity_pct", "repricing_error")

        else:
            try:
                rate, residual = _EffectiveYield(settlement, flows, dirty, day_basis)

            except ArithmeticError:
                Missing("invalid_yield_root", "yield_to_maturity_pct", "repricing_error")

    return BondPricing(
        settlement=settlement,
        day_basis=day_basis,
        clean_price=clean,
        dirty_price=dirty,
        acquisition_outlay=outlay,
        discount_to_par_pct=discount,
        coupon_rate_pct=coupon_rate_pct,
        current_coupon_yield_pct=current,
        annual_coupon_cash_yield_pct=annual,
        yield_to_maturity_pct=rate,
        repricing_error=residual,
        days_to_maturity=days,
        days_to_next_coupon=(upcoming.payment_date - settlement).days if upcoming else None,
        next_coupon_date=upcoming.payment_date if upcoming else None,
        next_coupon_amount=upcoming.amount if upcoming else None,
        next_coupon_period_days=upcoming.period_days if upcoming else None,
        cash_flows=flows,
        reasons=tuple(reasons.items()),
    )
