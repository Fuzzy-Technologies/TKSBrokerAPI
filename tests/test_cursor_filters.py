"""Cross-check cursor filters and fractional history boundaries against synthetic pages."""

from collections.abc import Mapping
from datetime import UTC, datetime, timedelta
from itertools import combinations, product
from random import Random

import pytest

from tksbrokerapi.connectors.contract import AccountRef, Environment, SessionConfig
from tksbrokerapi.connectors.tinvest.reads import (
    CursorRequest,
    OperationsRequest,
    ReadOperationsByCursor,
)

_CONFIG = SessionConfig(AccountRef("tinvest", Environment.SANDBOX, "account"), "https://example.invalid")
_UID = "aaaaaaaa-2222-4333-8444-555555555555"
_FIGI = "BBG000000001"
_TICKER = "ABC_DEF_TQBR"

# State, instrument, page under test, local UTC offset in hours, contradictory field.
_FILTERS = (
    ("UNSPECIFIED", None, 1, -4, ""),
    ("UNSPECIFIED", _UID, 2, 3, ""),
    ("UNSPECIFIED", _FIGI, 2, 3, "instrument"),
    ("UNSPECIFIED", _TICKER, 2, 0, "instrument"),
    ("EXECUTED", None, 2, 0, "state"),
    ("EXECUTED", _UID, 1, 3, "instrument"),
    ("EXECUTED", _FIGI, 1, 0, ""),
    ("EXECUTED", _TICKER, 1, -4, "instrument"),
    ("CANCELED", None, 1, 3, "state"),
    ("CANCELED", _UID, 2, 0, "instrument"),
    ("CANCELED", _FIGI, 1, -4, "state"),
    ("CANCELED", _TICKER, 1, -4, ""),
    ("PROGRESS", None, 1, 0, ""),
    ("PROGRESS", _UID, 2, -4, "state"),
    ("PROGRESS", _FIGI, 1, 3, "instrument"),
    ("PROGRESS", _TICKER, 1, 3, "state"),
)


def test_CursorFilterPairs() -> None:
    """A missing selector cannot conflict with a row, nor can a wildcard state."""

    legal = {
        row for row in product(
            ("UNSPECIFIED", "EXECUTED", "CANCELED", "PROGRESS"), (None, _UID, _FIGI, _TICKER),
            (1, 2), (-4, 0, 3), ("", "instrument", "state"),
        )
        if not (row[0] == "UNSPECIFIED" and row[4] == "state" or row[1] is None and row[4] == "instrument")
    }
    assert set(_FILTERS) <= legal, "An impossible conflict entered the cursor cases"

    for left, right in combinations(range(5), 2):
        expected = {(row[left], row[right]) for row in legal}
        observed = {(row[left], row[right]) for row in _FILTERS}
        assert observed == expected, f"Missing cursor pairs at {left}, {right}: {expected - observed}"


@pytest.mark.parametrize(("seed", "state", "instrument", "page", "offset", "conflict"), [
    pytest.param(seed, *row, id=f"seed-{seed}") for seed, row in enumerate(_FILTERS)
])
def test_CursorFilterWindow(
    seed: int, state: str, instrument: str | None, page: int, offset: int, conflict: str,
) -> None:
    """Keep the original filter on every page and stop at the first contradictory row."""

    start, end = sorted(Random(seed).sample(range(1, 1_000_000), 2))
    base = datetime(2026, 12, 1, tzinfo=UTC)
    requested = f"OPERATION_STATE_{state}"
    interval = OperationsRequest(
        base.replace(microsecond=start), base.replace(microsecond=end), requested, instrument,
    )
    query = CursorRequest(interval, limit=1, max_pages=3)
    expected: dict[str, object] = {
        "accountId": "account", "limit": 1, "state": requested,
        "from": f"2026-12-01T00:00:00.{start:06d}Z", "to": f"2026-12-01T00:00:00.{end:06d}Z",
    }

    if instrument is not None:
        expected["instrumentId"] = instrument

    local = base + timedelta(hours=offset)
    zone = f"{offset:+03d}:00" if offset else "Z"
    actual = "OPERATION_STATE_CANCELED" if state == "UNSPECIFIED" else requested
    row = {
        "id": "op", "brokerAccountId": "account", "state": actual,
        "instrumentUid": _UID, "figi": _FIGI, "ticker": "ABC_DEF", "classCode": "TQBR",
    }

    if conflict == "state":
        row["state"] = "OPERATION_STATE_CANCELED" if state == "EXECUTED" else "OPERATION_STATE_EXECUTED"

    elif conflict == "instrument":
        assert instrument is not None, "A foreign instrument requires a selector"
        field, value = {
            _UID: ("instrumentUid", "bbbbbbbb-2222-4333-8444-555555555555"),
            _FIGI: ("figi", "BBG000000002"),
            _TICKER: ("classCode", "TQTF"),
        }[instrument]
        row[field] = value

    def Post(url: str, body: Mapping[str, object]) -> Mapping[str, object]:
        """Offer a continuation after bad data so a delayed rejection is observable."""

        calls.append(body)
        assert len(calls) <= page, "Reader continued after contradictory evidence"
        assert body.get("state") == requested, "Cursor changed the requested state"
        assert body == {**expected, "cursor": "" if len(calls) == 1 else "next"}, "Cursor changed the requested scope"

        if len(calls) < page:
            return {"items": [], "hasNext": True, "nextCursor": "next"}

        return {"items": [row.copy()], "hasNext": bool(error), "nextCursor": "forbidden" if error else ""}

    # Isolate each filter conflict inside the interval. Probe time bounds on otherwise valid rows.
    samples = [((start + end) * 500, conflict)]

    if not conflict:
        samples = [(start * 1000, ""), (end * 1000, ""), (start * 1000 - 1, "outside"), (end * 1000 + 1, "outside")]

    for nanos, error in samples:
        calls: list[Mapping[str, object]] = []
        row["date"] = f"{local:%Y-%m-%dT%H:%M:%S}.{nanos:09d}{zone}"

        if error:
            with pytest.raises(ValueError, match=error):
                ReadOperationsByCursor(_CONFIG, query, Post)

        else:
            history = ReadOperationsByCursor(_CONFIG, query, Post)
            assert history.items == (row,), f"Lost a valid boundary operation at {row['date']}"

        assert len(calls) == page, "Reader stopped before observing the selected page"
