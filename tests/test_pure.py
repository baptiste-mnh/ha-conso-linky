"""Pure functions: token and payload parsing, stats conversions, sensor values, sync dates."""

import base64
import dataclasses
from datetime import UTC, date, datetime, time, timedelta

import pytest

from custom_components.conso_linky.api import Point, parse_points, prms_from_token
from custom_components.conso_linky.stats import (
    PARIS,
    compute,
    curve_to_hours,
    day_start,
    is_due,
    merge,
    next_sync,
)

from .conftest import DAY, OTHER_PRM, PRM, build_jwt, curve_points

# --- api.prms_from_token ---------------------------------------------------------------


@pytest.mark.parametrize(
    ("sub", "expected"),
    [
        (PRM, [PRM]),
        ([PRM], [PRM]),
        ([PRM, OTHER_PRM], [PRM, OTHER_PRM]),
        ("", []),
        ([], []),
        (None, []),
    ],
    ids=["string", "list-of-one", "several", "empty-string", "empty-list", "null"],
)
def test_prms_come_from_sub_as_string_or_list(sub, expected):
    assert prms_from_token(build_jwt(sub)) == expected


def _raw_token(payload: bytes) -> str:
    return "h." + base64.urlsafe_b64encode(payload).decode() + ".s"


@pytest.mark.parametrize(
    "token",
    ["", "garbage", "a.b.c", _raw_token(b"not json"), _raw_token(b"[1]"), _raw_token(b"{}")],
    ids=["empty", "no-dots", "not-base64-json", "not-json", "not-an-object", "no-sub"],
)
def test_unreadable_token_has_no_prm(token):
    assert prms_from_token(token) == []


# --- api.parse_points ------------------------------------------------------------------


def _payload(*points):
    return {"grandeur": [{"points": list(points)}]}


def test_parse_points_reads_value_date_and_period():
    payload = _payload({"d": "2026-05-20 00:30:00", "v": "1200", "p": "PT30M"}, {"d": "x", "v": 5})
    assert parse_points(payload) == [
        Point("2026-05-20 00:30:00", 1200.0, "PT30M"),
        Point("x", 5.0, None),
    ]


@pytest.mark.parametrize("value", [None, "abc", "", "nan", [1]], ids=str)
def test_points_without_a_numeric_value_are_skipped(value):
    payload = _payload(
        {"d": "2026-05-20 00:30:00", "v": value}, {"d": "2026-05-20 01:00:00", "v": "7"}
    )
    assert parse_points(payload) == [Point("2026-05-20 01:00:00", 7.0, None)]


@pytest.mark.parametrize(
    "payload",
    [{}, {"grandeur": []}, {"grandeur": [{}]}, {"grandeur": [{"points": []}]}, None, []],
    ids=["absent", "empty", "no-points", "empty-points", "null", "list"],
)
def test_missing_or_empty_grandeur_gives_no_points(payload):
    assert parse_points(payload) == []


# --- stats.curve_to_hours --------------------------------------------------------------

D = date(2026, 5, 20)


def test_curve_watts_become_kwh_of_the_hour():
    points = [Point("2026-05-20 00:30:00", 1000, None), Point("2026-05-20 01:00:00", 3000, None)]
    assert curve_to_hours(points, D, D + DAY) == {day_start(D): pytest.approx(2.0)}


def test_interval_ending_at_midnight_belongs_to_the_previous_day():
    points = [Point("2026-05-21 00:00:00", 2000, None)]
    last_hour = day_start(D) + timedelta(hours=23)
    assert curve_to_hours(points, D, D + DAY) == {last_hour: pytest.approx(1.0)}
    assert curve_to_hours(points, D + DAY, D + 2 * DAY) == {}


def test_point_ending_at_the_window_start_is_excluded():
    points = [Point("2026-05-21 00:00:00", 3000, None), Point("2026-05-21 00:30:00", 1000, None)]
    assert curve_to_hours(points, D + DAY, D + 2 * DAY) == {day_start(D + DAY): pytest.approx(0.5)}


@pytest.mark.parametrize(
    "points",
    [
        [Point("2026-05-20 03:00:00", 1000, "PT1H")],
        [Point("2026-05-20 03:00:00", 1000, "PT60M")],
        [Point(f"2026-05-20 02:{m:02d}:00", 1000, "PT10M") for m in (10, 20, 30, 40, 50)]
        + [Point("2026-05-20 03:00:00", 1000, "PT10M")],
    ],
    ids=["PT1H", "PT60M", "PT10M"],
)
def test_interval_length_comes_from_the_p_field(points):
    hour = day_start(D) + timedelta(hours=2)
    assert curve_to_hours(points, D, D + DAY) == {hour: pytest.approx(1.0)}


@pytest.mark.parametrize(
    ("day", "hours"), [(date(2026, 3, 29), 23), (date(2026, 10, 25), 25)], ids=["spring", "autumn"]
)
def test_time_change_days_have_23_or_25_hours(day, hours):
    result = curve_to_hours(curve_points(day, 1000), day, day + DAY)
    assert len(result) == hours
    assert list(result) == [day_start(day) + timedelta(hours=n) for n in range(hours)]
    assert all(value == pytest.approx(1.0) for value in result.values())


# --- stats.merge -----------------------------------------------------------------------

H0 = day_start(D)


def hour(n, day=D):
    return day_start(day) + timedelta(hours=n)


def row(start, change, total):
    return {"start": start, "change": change, "sum": total}


def test_merge_state_is_the_hour_kwh_and_sum_the_running_total():
    assert merge([], {hour(0): 1.0, hour(1): 2.0}, 10.0) == [
        {"start": hour(0), "state": 1.0, "sum": 11.0},
        {"start": hour(1), "state": 2.0, "sum": 13.0},
    ]


def test_merge_replaces_existing_hours():
    existing = [row(hour(0), 1.0, 11.0), row(hour(1), 2.0, 13.0)]
    result = merge(existing, {hour(1): 5.0}, 0.0)
    assert [(r["start"], r["state"], r["sum"]) for r in result] == [
        (hour(0), 1.0, 11.0),
        (hour(1), 5.0, 16.0),
    ]


def test_merge_corrected_value_shifts_the_later_sums():
    existing = [row(hour(n), 1.0, 11.0 + n) for n in range(4)]
    result = merge(existing, {hour(1): 4.0}, 0.0)
    assert [r["sum"] for r in result] == [11.0, 15.0, 16.0, 17.0]


def test_merge_sum_continues_the_row_before_the_window():
    # The row before the window ended at 100: its sum is first.sum - first.change.
    existing = [row(hour(0), 1.0, 101.0), row(hour(1), 2.0, 103.0)]
    result = merge(existing, {hour(2): 3.0}, 999.0)
    assert [r["sum"] for r in result] == [101.0, 103.0, 106.0]


def test_merge_keeps_a_daily_only_day_against_partial_hours():
    existing = [row(hour(0), 30.0, 30.0)]
    assert merge(existing, {hour(n): 1.0 for n in range(5, 10)}, 0.0) == []
    other = {hour(n, D + DAY): 1.0 for n in range(2)} | {hour(5): 1.0}
    result = merge(existing, other, 0.0)
    assert [(r["start"], r["state"]) for r in result] == [
        (hour(0), 30.0),
        (hour(0, D + DAY), 1.0),
        (hour(1, D + DAY), 1.0),
    ]
    assert [r["sum"] for r in result] == [30.0, 31.0, 32.0]


@pytest.mark.parametrize(
    ("day", "first_hour", "end_hour"),
    [(D, 0, 24), (D, 1, 24), (date(2026, 3, 29), 0, 23)],
    ids=["24h", "23h-without-midnight-hour", "spring-23h"],
)
def test_merge_full_day_replaces_the_daily_value(day, first_hour, end_hour):
    existing = [row(hour(0, day), 30.0, 30.0)]
    full = {hour(n, day): 1.0 for n in range(first_hour, end_hour)}
    result = merge(existing, full, 0.0)
    # The stored midnight row is overwritten, with 0 when the curve lacks that hour.
    assert [r["state"] for r in result] == [0.0] * first_hour + [1.0] * len(full)
    assert result[-1]["sum"] == pytest.approx(len(full))


# --- stats.compute ---------------------------------------------------------------------

T = date(2026, 5, 20)


def days(first, last):
    return {first + n * DAY: float((first + n * DAY).day) for n in range((last - first).days + 1)}


def test_compute_nominal_values_and_attributes():
    stats = compute(T, days(date(2026, 3, 1), date(2026, 5, 19)))
    assert stats.last_day == date(2026, 5, 19)
    assert stats.last_day_kwh == 19.0
    assert stats.last_7_days_kwh == sum(range(13, 20))
    assert stats.last_7_days_until == date(2026, 5, 19)
    assert stats.month_kwh == sum(range(1, 20))
    assert stats.month_until == date(2026, 5, 19)
    assert stats.previous_month_kwh == sum(range(1, 31))
    assert stats.previous_month_until == date(2026, 4, 30)
    assert stats.previous_month_complete is True
    assert stats.delay_days == 1
    assert len(stats.history) == 31
    assert stats.history[-1] == {"date": "2026-05-19", "kwh": 19.0}


@pytest.mark.parametrize("delay", [2, 3])
def test_compute_delay_moves_everything_to_the_last_known_day(delay):
    last = T - delay * DAY
    stats = compute(T, days(date(2026, 3, 1), last))
    assert stats.delay_days == delay
    assert stats.last_day == last
    assert stats.last_7_days_kwh == sum(range(last.day - 6, last.day + 1))
    assert stats.last_7_days_until == last
    assert stats.month_until == last


def test_compute_missing_day_in_the_week_gives_no_week_total():
    daily = days(date(2026, 3, 1), date(2026, 5, 19))
    del daily[date(2026, 5, 15)]
    stats = compute(T, daily)
    assert stats.last_7_days_kwh is None
    assert stats.last_7_days_until is None
    assert stats.last_day_kwh == 19.0


def test_compute_previous_month_is_incomplete_then_complete():
    today = date(2026, 6, 2)
    daily = days(date(2026, 4, 1), date(2026, 5, 30))
    late = compute(today, daily)
    assert late.previous_month_kwh == sum(range(1, 31))
    assert late.previous_month_until == date(2026, 5, 30)
    assert late.previous_month_complete is False
    daily[date(2026, 5, 31)] = 31.0
    done = compute(today, daily)
    assert done.previous_month_kwh == sum(range(1, 32))
    assert done.previous_month_until == date(2026, 5, 31)
    assert done.previous_month_complete is True


def test_compute_first_of_the_month_has_zero_for_the_month():
    stats = compute(date(2026, 6, 1), days(date(2026, 4, 1), date(2026, 5, 31)))
    assert stats.month_kwh == 0
    assert stats.month_until is None
    assert stats.previous_month_complete is True


def test_compute_without_data_is_all_none():
    assert set(dataclasses.astuple(compute(T, {}))) == {None}


# --- stats.is_due / next_sync ----------------------------------------------------------

SLOT = time(8)


def paris(day, hour_, minute=0):
    return datetime(2026, 5, day, hour_, minute, tzinfo=PARIS)


@pytest.mark.parametrize(
    ("now", "last_attempt", "due"),
    [
        (paris(20, 5), None, True),
        (paris(20, 12), paris(20, 6), False),
        (paris(20, 7), paris(19, 8), False),
        (paris(20, 9), paris(19, 8), True),
        (paris(20, 8), paris(19, 8), True),
        (paris(20, 12), datetime(2026, 5, 19, 22, 30, tzinfo=UTC), False),  # 00:30 on the 20th
        (paris(20, 12), paris(19, 23, 50), True),
    ],
    ids=[
        "first-launch",
        "tried-today",
        "before-the-slot",
        "after-the-slot",
        "at-the-slot",
        "tried-after-midnight-paris",
        "tried-before-midnight-paris",
    ],
)
def test_is_due(now, last_attempt, due):
    assert is_due(now, last_attempt, SLOT) is due


@pytest.mark.parametrize(
    ("now", "last_attempt", "expected"),
    [
        (paris(20, 5), None, paris(20, 8)),
        (paris(20, 5), paris(19, 9), paris(20, 8)),
        (paris(20, 5), paris(20, 4), paris(21, 8)),
        (paris(20, 9), paris(20, 8), paris(21, 8)),
        (paris(20, 9), None, paris(21, 8)),
    ],
    ids=["first", "yesterday-tried", "today-tried", "after-the-slot", "missed-slot"],
)
def test_next_sync_is_one_a_day_in_paris_time(now, last_attempt, expected):
    assert next_sync(now, last_attempt, SLOT) == expected
