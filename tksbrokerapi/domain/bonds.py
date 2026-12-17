"""Provider-independent bond terms. Each value inherits the scope, source and
capture time of its market observation. None means unavailable. A missing date
never inherits the capture time, and absent amounts and flags have no defaults.
"""

from dataclasses import dataclass, field
from datetime import datetime
from enum import StrEnum

from tksbrokerapi.domain.market import Instrument
from tksbrokerapi.domain.money import Money, Quotation


class BrokerRisk(StrEnum):
    """The broker's assessment, independent of agency opinions and market risk."""

    LOW = "Low"
    MODERATE = "Moderate"
    HIGH = "High"
    UNKNOWN = "Unknown"


class RiskQuality(StrEnum):
    """Distinguish a reported level from each reason for an unknown assessment."""

    REPORTED = "reported"
    MISSING = "missing"
    NULL = "null"
    UNSPECIFIED = "unspecified"
    UNRECOGNIZED = "unrecognized"


@dataclass(frozen=True, slots=True)
class AgencyRating:
    """One agency observation. Keep its original scale, date and outlook."""

    agency_name: str | None
    rating_level: str | None
    rating_date: datetime | None
    forecast: str | None
    is_under_watch: bool | None
    press_release_link: str | None


@dataclass(frozen=True, slots=True)
class Brand:
    """Optional issuer display metadata, with no asset downloads."""

    logo_name: str | None
    logo_base_color: str | None
    text_color: str | None


@dataclass(frozen=True, slots=True)
class MarginTerms:
    """Long and short coefficients and rates. These do not describe issuer quality."""

    long_coefficient: Quotation | None = None
    short_coefficient: Quotation | None = None
    long_rate: Quotation | None = None
    short_rate: Quotation | None = None
    long_min: Quotation | None = None
    short_min: Quotation | None = None
    client_long: Quotation | None = None
    client_short: Quotation | None = None


@dataclass(frozen=True, slots=True, kw_only=True)
class BondTerms:
    """One listing. Money is per security, lot size and issue sizes count securities.

    The current nominal cannot stand in for historical outstanding principal.
    A provider liquidity flag says nothing about executable book depth. Market
    exposure and interest-rate sensitivities need separate dated market inputs.
    """

    instrument: Instrument
    isin: str | None = None
    ticker: str | None = None
    class_code: str | None = None
    name: str | None = None
    position_id: str | None = None
    asset_id: str | None = None
    exchange: str | None = None
    settlement_exchange: str | int | None = None
    brand: Brand | None = None
    bond_type: str | int | None = None
    issue_kind: str | None = None
    registration_date: datetime | None = None
    placement_date: datetime | None = None
    placement_price: Money | None = None
    issue_size: int | None = None
    planned_issue_size: int | None = None
    maturity_date: datetime | None = None
    call_date: datetime | None = None
    settlement_currency: str | None = None
    nominal: Money | None = None
    initial_nominal: Money | None = None
    indexed_nominal: bool | None = None
    amortizing: bool | None = None
    perpetual: bool | None = None
    accrued_interest: Money | None = None
    coupons_per_year: int | None = None
    floating_coupon: bool | None = None
    base_type_name: str | None = None
    rate_spread: Quotation | None = None
    risk_level: BrokerRisk = BrokerRisk.UNKNOWN
    risk_quality: RiskQuality = RiskQuality.MISSING
    ratings: tuple[AgencyRating, ...] | None = None
    liquidity_flag: bool | None = None
    subordinated: bool | None = None
    country_of_risk: str | None = None
    country_of_risk_name: str | None = None
    sector: str | None = None
    required_tests: tuple[str, ...] | None = field(default=None, repr=False)
    individual_savings_account: bool | None = None
    qualified_only: bool | None = None
    blocked_tca: bool | None = None
    weekend: bool | None = None
    otc: bool | None = None
    lot_size: int | None = None
    tick: Quotation | None = None
    trading_status: str | int | None = None
    buy_available: bool | None = None
    sell_available: bool | None = None
    api_trade_available: bool | None = None
    short_enabled: bool | None = None
    first_minute_candle: datetime | None = None
    first_daily_candle: datetime | None = None
    margin: MarginTerms = field(default=MarginTerms(), repr=False)

    def __post_init__(self) -> None:
        """Reject mutable lists and inconsistent quality labels from custom adapters."""

        if self.ratings is not None and (
            not isinstance(self.ratings, tuple) or not all(isinstance(item, AgencyRating) for item in self.ratings)
        ):
            raise TypeError("expected an immutable tuple of agency ratings")

        if self.required_tests is not None and (
            not isinstance(self.required_tests, tuple) or not all(isinstance(item, str) for item in self.required_tests)
        ):
            raise TypeError("expected an immutable tuple of required tests")

        if not isinstance(self.risk_level, BrokerRisk) or not isinstance(self.risk_quality, RiskQuality):
            raise TypeError("broker risk and its quality require normalized values")

        if (self.risk_level is BrokerRisk.UNKNOWN) == (self.risk_quality is RiskQuality.REPORTED):
            raise ValueError("broker risk and evidence quality disagree")


@dataclass(frozen=True, slots=True, kw_only=True)
class BondAsset:
    """Optional issuer-level evidence, independent of the listing and personal taxes.

    The nominal currency applies to face values only. Keep the aggregate issue
    amount and planned count distinct, even if they have the same numeric value.
    """

    asset_id: str
    borrower: str | None = None
    nominal_currency: str | None = None
    current_nominal: Quotation | None = None
    nominal: Quotation | None = None
    issue_amount: Quotation | None = None
    planned_issue_size: Quotation | None = None
    issue_kind: str | None = None
    interest_kind: str | None = None
    coupons_per_year: int | None = None
    indexed_nominal: bool | None = None
    subordinated: bool | None = None
    collateralized: bool | None = None
    tax_free_flag: bool | None = None
    amortizing: bool | None = None
    floating_coupon: bool | None = None
    perpetual: bool | None = None
    maturity_date: datetime | None = None
    return_condition: str | None = None
    registration_date: datetime | None = None
    placement_date: datetime | None = None
    placement_price: Quotation | None = None
