# Gross bond duration and convexity

`CalculateBondSensitivity` discounts one frozen set of entitled payments per bond.
Provide a resolved redemption date, settlement date and dated amounts in one currency.
Aggregate each kind of payment by date. A coupon and principal may share a date.
Exclude all payments on or before settlement. Include principal on the redemption date.
The caller determines entitlement, complete redemption, any exercise and future coupons.

## One-year zero coupon

```pycon
>>> from datetime import date
>>> from decimal import Decimal
>>> from typing import Literal, NamedTuple
>>> from tksbrokerapi.domain.money import Money
>>> from tksbrokerapi.bond_sensitivity import CalculateBondSensitivity
>>> class Payment(NamedTuple):
...     """One entitled payment per bond."""
...     payment_date: date
...     amount: Money
...     kind: Literal["coupon", "principal"]
>>> end = date(2027, 12, 15)
>>> result = CalculateBondSensitivity(
...     settlement=date(2026, 12, 15), horizon=end, day_basis=365,
...     cash_flows=(Payment(end, Money(1000, "RUB"), "principal"),),
...     yield_pct=Decimal(10), rate_variable="nominal", frequency=2,
...     scenario="fixed at par", source="example/v1", coverage="scheduled",
... )
>>> result.status, result.macaulay_duration_years
('available', Decimal('1'))
>>> print(round(result.dirty_present_value.amount, 2), round(result.modified_duration_years, 6),
...       round(result.convexity_years_squared, 6))
907.03 0.952381 1.360544

```

## Rate and units

Let `y = yield_pct / 100` be the decimal annual rate, and `m = frequency` the number
of compounding periods per year. Use `annual_effective` with `m = 1` or `nominal`
with a positive integer `m`. Coupon dates do not determine `m`. A 10% nominal rate
compounded semiannually gives the same price as 10.25% annual effective. Their
rate derivatives differ.

For actual days from settlement divided by `day_basis` (default 365), define
`t_i` in years, `b = 1 + y/m` and `V_i = cash_i * b**(-m*t_i)`.

| Measure | Formula | Units |
| --- | --- | --- |
| Dirty present value | `P = sum(V_i)` | currency per bond |
| Macaulay duration | `D = sum(t_i * V_i) / P` | years |
| Modified duration | `-P'/P = D/b` | years |
| Convexity | `P''/P = sum(t_i * (t_i + 1/m) * V_i) / (P * b**2)` | years² |

For a small change `dy` in the same rate variable, relative price change is approximately
`-modified_duration_years * dy + convexity_years_squared * dy**2 / 2`.
Use `0.0001` for one basis point and `0.01` for one percentage point.
For derivatives per percentage point, divide the first derivative by 100 and
the second by 100². For derivatives per basis point, use divisors 10,000 and
10,000². No separate accrued interest, taxes or fees enter the dirty present value.

## Interpreting results

Preserve the source and coverage of the original path. Use `scheduled` for a known
schedule and `assumed` for an explicit scenario. A partial schedule stays `incomplete`
even if it includes final principal. Incomplete or matured paths, missing inputs
and unsupported numerical ranges give `status == "unavailable"`, a reason and
no metrics. Invalid conventions and contradictory payments raise exceptions.

A shock holds payment amounts and dates fixed. It cannot model a change in exercise
or reset floating coupons. The tests reproduce the
[project control examples](https://github.com/Fuzzy-Technologies/TKSBrokerAPI/issues/370#issuecomment-7715586199)
and check both derivatives by repricing. Exchange methodology parity remains unverified.
