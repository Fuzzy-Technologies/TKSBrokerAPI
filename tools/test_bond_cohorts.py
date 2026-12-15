"""Protect source-only bond research against hindsight, issuer and label leakage."""

import csv
import hashlib
import io
import json
from dataclasses import replace
from datetime import timedelta
from pathlib import Path

import pytest

from research.bond_risk.cohorts import (
    FIXTURES,
    HORIZON,
    REPORTING_LAG,
    AsOf,
    CountOutcomes,
    Instant,
    LoadInputs,
    Main,
    ReadFrozen,
    Snapshots,
    ValidateSplits,
)


def test_ReplayEarlierSnapshot() -> None:
    """A later rating, final payment revision or current broker lookup cannot change history."""

    samples, readings = LoadInputs()
    snapshot, gaps = AsOf(samples[0], readings)
    early = [row for row in readings if row.retrieved_at <= samples[0].as_of]

    assert (snapshot, gaps) == AsOf(samples[0], early), "Subsequent records leaked into the first valuation"
    assert (snapshot, gaps) == AsOf(samples[0], readings[::-1]), "Selection depends on file order"
    assert {name: row.value for name, row in snapshot.items()} == {
        "clean_price_pct": "96.32", "agency_rating": "A", "payment_status": "pending",
    }, "The first snapshot used information unavailable at its cutoff"
    assert gaps == {"broker_risk": "unobserved"}, "Backfilled risk must be indistinguishable from absent risk"

    later, _ = AsOf(samples[2], readings)
    assert later == AsOf(samples[2], readings[::-1])[0], "An older correction overwrote the latest revision"
    assert later["payment_status"].value == "paid", "Published corrections must apply prospectively"
    assert later["agency_rating"].value == "BBB", "Later valuations should reflect available downgrades"
    assert later["clean_price_pct"].effective_at == Instant("2022-06-01T11:30Z"), "Moscow offset was lost"


def test_UnknownPublicationAndStaleness() -> None:
    """Exclude unverifiable and stale inputs while retaining the dated universe."""

    samples, readings = LoadInputs()
    current, gaps = AsOf(samples[1], readings)
    no_market, stale = AsOf(samples[-1], readings)

    assert "agency_rating" not in current and gaps["agency_rating"] == "unknown_publication_or_availability"
    assert current["broker_risk"].value == "Low", "Contemporaneous broker observations should survive"
    assert not no_market and stale["clean_price_pct"] == "stale_price", "A stopped market cannot be forward-filled"


@pytest.mark.parametrize("clock", ["effective_at", "published_at", "available_at", "retrieved_at"])
def test_FutureInformation(clock: str) -> None:
    """Move each knowledge boundary independently of the valuation clock."""

    samples, readings = LoadInputs()
    sample = samples[0]
    future = sample.as_of + timedelta(seconds=1)
    row = replace(readings[0], field="broker_risk", source="broker", value="Low")
    delayed = {
        "effective_at": replace(row, effective_at=future),
        "published_at": replace(row, published_at=future, available_at=future, retrieved_at=future),
        "available_at": replace(row, available_at=future, retrieved_at=future),
        "retrieved_at": replace(row, retrieved_at=future),
    }[clock]

    assert AsOf(sample, [delayed]) == AsOf(sample, []), f"Future {clock} changed the observation or gap"
    assert AsOf(replace(sample, as_of=row.retrieved_at), [row])[0]["broker_risk"] == row


def test_ArchiveAndUnknownVintage() -> None:
    """A later download requires evidence of the original publication and feed arrival."""

    samples, readings = LoadInputs()
    sample = samples[0]
    archive = replace(readings[0], retrieved_at=sample.as_of + timedelta(days=30))
    uncertain = replace(archive, published_at=None, available_at=None)

    assert AsOf(sample, [archive])[0]["clean_price_pct"] == archive, "A proven tape vintage stays reproducible"
    assert AsOf(sample, [uncertain]) == AsOf(sample, []), "Unknown later revisions leaked through missingness"


@pytest.mark.parametrize("stamp", [
    "2022-01-03T12:00:00.000000001Z",
    "2022-01-03T15:00:00,000000001+03:00",
    "2022-01-03T07:00:00.1234567-05:00",
    "2022-01-03T12:00:00-00:00:00.000000001",
    "2022-01-03T15:00:00+030000.000000001",
])
def test_RejectTruncatedClocks(stamp: str) -> None:
    """Never move a later disclosure onto the valuation boundary by dropping fractional digits."""

    with pytest.raises(ValueError, match="microsecond"):
        Instant(stamp)


def test_ExactFractionalClocks() -> None:
    """Keep exact timestamps from feeds that pad microseconds to nanoseconds."""

    cutoff = Instant("2022-01-03T12:00Z")
    assert Instant("2022-01-03T12:00:00.000000000+00:00") == cutoff, "exact UTC cutoff changed"
    assert Instant("2022-01-03T15:00:00.123456000+03:00") == cutoff + timedelta(microseconds=123456)
    assert Instant("2022-01-03T12:00:00-00:00:00.000001000") == cutoff + timedelta(microseconds=1)
    assert Instant("2022-01-03T12:00:00+00:00:00.000001000") == cutoff - timedelta(microseconds=1)


@pytest.mark.parametrize(("stamp", "adjustment"), [
    ("2022-01-03T15:00:00+03", timedelta()),
    ("2022-01-03 15:00:00+0300", timedelta()),
    ("2022-01-03T15:00:00+030000.000001000", -timedelta(microseconds=1)),
    ("2022-01-03T07:00:00-05", timedelta()),
    ("2022-01-03 07:00:00-0500", timedelta()),
    ("2022-01-03T07:00:00-050000.000001000", timedelta(microseconds=1)),
])
def test_ReducedAndBasicOffsets(stamp: str, adjustment: timedelta) -> None:
    """Keep every previously supported ISO offset spelling runtime-independent."""

    assert Instant(stamp) == Instant("2022-01-03T12:00Z") + adjustment


@pytest.mark.parametrize("stamp", ["2022-01-03Z", "2022-01-03+03:00"])
def test_DateOnlyCannotInventMidnight(stamp: str) -> None:
    """Require a local clock before applying a separately parsed UTC offset."""

    with pytest.raises(ValueError, match="time component"):
        Instant(stamp)


@pytest.mark.parametrize("stamp", [
    "2022-01-03T12:00:00+24:00",
    "2022-01-03T12:00:00+00:60",
    "2022-01-03T12:00:00-00:00:60",
    "2022-01-03T12:00:00+24",
    "2022-01-03T12:00:00+0060",
    "2022-01-03T12:00:00-000060",
])
def test_InvalidOffsets(stamp: str) -> None:
    """Reject clocks outside the ISO offset range on every supported runtime."""

    with pytest.raises(ValueError, match="Invalid UTC offset"):
        Instant(stamp)


@pytest.mark.parametrize(("clock", "value"), [
    ("occurred_at", "2022-04-03T15:00:00.000000001+03:00"),
    ("known_at", "2022-04-10T12:00:00.000000001+00:00"),
])
def test_OutcomeJustBeyondWindow(clock: str, value: str) -> None:
    """Check the inclusive horizon and disclosure deadline before accepting follow-up."""

    samples, _ = LoadInputs()
    complete = {
        "security_id": samples[0].security_id, "as_of": samples[0].as_of.isoformat(), "event": "complete",
        "occurred_at": "2022-04-03T15:00:00.000000000+03:00", "known_at": "2022-04-10T12:00:00.000000000Z",
    }
    counts = CountOutcomes(samples[:1], [complete])
    assert next(iter(counts.values()))["complete"] == 1, "exact deadlines must remain inclusive"

    with pytest.raises(ValueError, match="microsecond"):
        CountOutcomes(samples[:1], [dict(complete, **{clock: value})])


def test_AmbiguousReadings() -> None:
    """Forbid naive clocks, conflicting versions, inverted provenance and outcome columns."""

    samples, rows = LoadInputs()
    row = rows[0]

    with pytest.raises(ValueError, match="UTC offset"):
        Instant("2022-01-03T11:00")

    with pytest.raises(ValueError, match="Conflicting"):
        AsOf(samples[0], [row, replace(row, value="50.0")])

    with pytest.raises(ValueError, match="one source"):
        AsOf(samples[0], [row, replace(row, source="another-feed", revision=2)])

    with pytest.raises(ValueError, match="order"):
        AsOf(samples[0], [replace(row, available_at=row.effective_at)])

    with pytest.raises(ValueError, match="input field"):
        AsOf(samples[0], [replace(row, field="default")])


def test_IssuerAndTimePurge() -> None:
    """Keep repeated issuers in one fold and embargo the full reporting interval."""

    samples, _ = LoadInputs()

    with pytest.raises(ValueError, match="duplicate sample"):
        ValidateSplits([*samples, samples[0]])

    with pytest.raises(ValueError, match="changed issuer"):
        ValidateSplits([*samples[:-1], replace(samples[-1], security_id=samples[0].security_id)])

    with pytest.raises(ValueError, match="Missing evaluation split"):
        ValidateSplits(samples[:-2])

    with pytest.raises(ValueError, match="issuer crosses"):
        ValidateSplits([*samples[:-1], replace(samples[-1], issuer_id=samples[0].issuer_id)])

    with pytest.raises(ValueError, match="pair"):
        ValidateSplits(samples[:-1])

    boundary = samples[4].as_of + HORIZON + REPORTING_LAG

    with pytest.raises(ValueError, match="overlaps"):
        ValidateSplits([*samples[:-2], *(replace(row, as_of=boundary) for row in samples[-2:])])


def test_SeparateVintages(tmp_path: Path) -> None:
    """Read inputs without evaluation labels and fail on edited data, regardless of checkout EOL."""

    (tmp_path / "manifest.json").write_bytes((FIXTURES / "manifest.json").read_bytes())

    for name in ("splits.csv", "observations.csv"):
        text = ReadFrozen(FIXTURES / name)
        (tmp_path / name).write_bytes(text.replace("\n", "\r\n").encode())

    snapshots = Snapshots(*LoadInputs(tmp_path))
    assert snapshots == json.loads(ReadFrozen(FIXTURES / "snapshots.json")), "An input join cannot depend on outcomes"
    assert all(set(row) == {"as_of", "security_id", "issuer_id", "values", "gaps"} for row in snapshots), (
        "Split, matching and adjudication metadata cannot appear in the predictor view"
    )

    manifest = json.loads((tmp_path / "manifest.json").read_text())
    manifest["sha256"]["snapshots.json"] = hashlib.sha256(b"[]").hexdigest()
    (tmp_path / "manifest.json").write_text(json.dumps(manifest), encoding="utf-8")
    (tmp_path / "snapshots.json").write_bytes(b"[]")

    with pytest.raises(ValueError, match="diverged"):
        Main(tmp_path)

    (tmp_path / "observations.csv").write_bytes(b"edited")

    with pytest.raises(ValueError, match="Changed vintage"):
        LoadInputs(tmp_path)


def test_OutcomeWindowAndCensoring() -> None:
    """Reject future adjudications, double counting and incorrectly labelled censored records."""

    samples, _ = LoadInputs()
    sample = samples[0]
    outcomes = list(csv.DictReader(io.StringIO(ReadFrozen(FIXTURES / "outcomes.csv"))))[:4]
    late, cured, receipt, complete = outcomes

    with pytest.raises(ValueError, match="Unregistered"):
        CountOutcomes([sample], [dict(late, security_id="unknown")])

    with pytest.raises(ValueError, match="incomplete follow-up"):
        CountOutcomes([sample], [dict(late, event="complete")])

    with pytest.raises(ValueError, match="Missing follow-up"):
        CountOutcomes([sample], [receipt])

    with pytest.raises(ValueError, match="preceding"):
        CountOutcomes([sample], [cured, complete])

    with pytest.raises(ValueError, match="first occurrence"):
        CountOutcomes([sample], [late, late, complete])

    with pytest.raises(ValueError, match="after end"):
        CountOutcomes([sample], [late, receipt, dict(cured, event="censored")])

    with pytest.raises(ValueError, match="reliable trading"):
        CountOutcomes([sample], [dict(late, event="no_market"), dict(cured, event="drawdown"), complete])

    for change in ({"occurred_at": late["as_of"]}, {"occurred_at": "2022-04-04T12:00Z"},
                   {"known_at": "2022-04-10T12:00:01Z"}):
        with pytest.raises(ValueError, match="window"):
            CountOutcomes([sample], [dict(late, **change), complete])

    counts = CountOutcomes([sample], [receipt, complete])
    assert dict(next(iter(counts.values()))) == {"samples": 1, "account_receipt": 1, "complete": 1}, (
        "An account entry alone cannot establish issuer performance"
    )


def test_ObservationAndSettlement() -> None:
    """Keep the supplied OFZ broker observations distinct from assumed settlement amounts."""

    controls = json.loads(ReadFrozen(FIXTURES / "ofz.json"))
    assert Instant(controls["observed_at"]) == Instant("2026-12-14T21:45Z")
    assert controls["assumed_settlement"] == "2026-12-15"
    assert {b["security_id"]: (b["observed_aci"], b["scenario"]["entry_aci"]) for b in controls["bonds"]} == {
        "RU000A0JS3W6": ("29.70", "29.48"), "RU000A1014N4": ("11.51", "11.34"),
    }, "Observation and scenario accruals must not be interchanged"

    for bond in controls["bonds"]:
        assert bond["broker_risk"] == "Low" and bond["ratings"] == [], "Broker risk cannot fill missing ratings"
        assert set(bond) == {"security_id", "broker_risk", "ratings", "observed_aci", "scenario"}


def test_RedistributableFixtureBoundary() -> None:
    """Keep third-party evidence and real labels outside the redistributable fixture."""

    manifest = json.loads((FIXTURES / "manifest.json").read_text(encoding="utf-8"))
    samples, _ = LoadInputs()
    synthetic_ids = {sample.security_id for sample in samples}
    outcomes = list(csv.DictReader(io.StringIO(ReadFrozen(FIXTURES / "outcomes.csv"))))
    controls = json.loads(ReadFrozen(FIXTURES / "ofz.json"))

    assert manifest["vintage"].startswith("synthetic-")
    assert manifest["rights"] == (
        "Original synthetic fixture. OFZ controls reproduce public issue examples. No third-party data feeds."
    )
    assert synthetic_ids and all(identifier.startswith("S") for identifier in synthetic_ids)
    assert {row["security_id"] for row in outcomes} <= synthetic_ids
    assert not synthetic_ids & {bond["security_id"] for bond in controls["bonds"]}
    assert all("target" not in bond and "outcome" not in bond for bond in controls["bonds"])


def test_OfflineCounts(capsys: pytest.CaptureFixture[str]) -> None:
    """Check all four strata, including exits and the incomplete follow-up."""

    Main()
    report = json.loads(capsys.readouterr().out)
    counts = report["synthetic"]
    assert report["unlabelled_controls"] == 2, "OFZ inputs cannot join the evaluation set"
    assert sum(group["samples"] for group in counts.values()) == 8, "An exited security disappeared"
    assert counts["train 2022-01-03 RUB-corporate-1to3y"]["cured"] == 1
    assert counts["train 2022-06-01 RUB-corporate-1to3y"]["default"] == 1
    assert counts["validation 2023-01-03 RUB-corporate-1to3y"]["drawdown"] == 1
    assert counts["test 2024-01-03 RUB-corporate-0to1y"] == {
        "samples": 2, "paid": 1, "matured": 1, "no_market": 1, "censored": 1,
    }, "Incomplete follow-up is distinct from a reliable observation of no event"
