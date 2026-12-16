"""Pure functions: Conso points to hourly statistics, and sensor values."""

import re
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass
from datetime import UTC, date, datetime, time, timedelta
from typing import Any
from zoneinfo import ZoneInfo

from .api import Point

PARIS = ZoneInfo("Europe/Paris")

DEFAULT_INTERVAL = timedelta(minutes=30)
FULL_DAY_HOURS = 23
HISTORY_DAYS = 31

_DURATION = re.compile(r"PT(?:(\d+)H)?(?:(\d+)M)?$")


def day_start(day: date) -> datetime:
    """Midnight of a Paris day, in UTC."""
    return datetime.combine(day, time(), PARIS).astimezone(UTC)


def paris_day(moment: datetime) -> date:
    return moment.astimezone(PARIS).date()


def _interval(period: str | None) -> timedelta:
    match = _DURATION.match(period or "")
    if match and (match[1] or match[2]):
        return timedelta(hours=int(match[1] or 0), minutes=int(match[2] or 0))
    return DEFAULT_INTERVAL


def curve_to_hours(points: Iterable[Point], start: date, end: date) -> dict[datetime, float]:
    """Convert load curve points (W) to kWh per UTC hour, for [start, end) in Paris time.

    `d` is the END of an interval in naive Paris time. In October the local hour
    02:00-03:00 comes twice: the points are in order, so a time that does not
    move forward in UTC is the second occurrence.
    """
    lower, upper = day_start(start), day_start(end)
    hours: dict[datetime, float] = {}
    previous: datetime | None = None
    for point in points:
        try:
            local = datetime.fromisoformat(point.d)
        except ValueError:
            continue
        interval_end = local.replace(tzinfo=PARIS).astimezone(UTC)
        if previous is not None and interval_end <= previous:
            interval_end = local.replace(tzinfo=PARIS, fold=1).astimezone(UTC)
        previous = interval_end
        interval = _interval(point.p)
        interval_start = interval_end - interval
        # An interval is kept by its start: the one ending at 00:00 is the previous day's.
        if not lower <= interval_start < upper:
            continue
        hour = interval_start.replace(minute=0, second=0, microsecond=0)
        hours[hour] = hours.get(hour, 0.0) + point.v * interval.total_seconds() / 3600 / 1000
    return dict(sorted(hours.items()))


def daily_to_hours(points: Iterable[Point]) -> dict[datetime, float]:
    """Convert daily points (Wh) to one kWh value at 00:00 Paris of each day."""
    hours: dict[datetime, float] = {}
    for point in points:
        try:
            day = date.fromisoformat(point.d[:10])
        except ValueError:
            continue
        hours[day_start(day)] = point.v / 1000
    return dict(sorted(hours.items()))


def _by_day(hours: Iterable[datetime]) -> dict[date, list[datetime]]:
    days: dict[date, list[datetime]] = {}
    for hour in hours:
        days.setdefault(paris_day(hour), []).append(hour)
    return days


def merge(
    existing: Sequence[Mapping[str, Any]],
    new: Mapping[datetime, float],
    last_sum: float,
) -> list[dict[str, Any]]:
    """Merge new hourly kWh into the existing rows and rebuild the running sum.

    `existing` are the rows (start, change, sum) of the window, `last_sum` is the
    sum of the last row before it, used when the window is empty. Returns every
    row of the window and the new ones, or [] when there is nothing to write.
    """
    rows = sorted(existing, key=lambda row: row["start"])
    base = rows[0]["sum"] - rows[0]["change"] if rows else last_sum
    changes: dict[datetime, float] = {row["start"]: row["change"] for row in rows}
    accepted = dict(new)

    # A day that only has its 00:00 row comes from the daily import. Partial
    # hours would be added on top of it, so only a full day replaces it.
    existing_days = _by_day(changes)
    for day, hours in _by_day(accepted).items():
        old = existing_days.get(day, [])
        if len(old) == 1 and old[0] == day_start(day):
            if len(hours) >= FULL_DAY_HOURS:
                # Writing never deletes a row: without its first hour in the curve,
                # the daily value would stay in the recorder.
                accepted.setdefault(old[0], 0.0)
            else:
                for hour in hours:
                    del accepted[hour]
    if not accepted:
        return []

    changes.update(accepted)
    result = []
    total = base
    for start in sorted(changes):
        total += changes[start]
        result.append({"start": start, "state": changes[start], "sum": total})
    return result


@dataclass(frozen=True)
class Stats:
    """Sensor values, in kWh rounded to 3 decimals. Everything is None with no data."""

    last_day: date | None
    last_day_kwh: float | None
    history: tuple[dict[str, str | float], ...] | None
    last_7_days_kwh: float | None
    last_7_days_until: date | None
    month_kwh: float | None
    month_until: date | None
    previous_month_kwh: float | None
    previous_month_until: date | None
    previous_month_complete: bool | None
    delay_days: int | None


def compute(today: date, daily: Mapping[date, float]) -> Stats:
    """Compute the sensor values from the kWh of each Paris day. Never extrapolates."""
    if not daily:
        return Stats(None, None, None, None, None, None, None, None, None, None, None)

    last = max(daily)
    history = tuple(
        {"date": day.isoformat(), "kwh": round(daily[day], 3)}
        for day in sorted(daily)[-HISTORY_DAYS:]
    )

    week = [last - timedelta(days=n) for n in range(7)]
    complete_week = all(day in daily for day in week)

    first_of_month = today.replace(day=1)
    month_days = [day for day in daily if day >= first_of_month]
    previous_last = first_of_month - timedelta(days=1)
    previous_days = [day for day in daily if previous_last.replace(day=1) <= day <= previous_last]

    return Stats(
        last_day=last,
        last_day_kwh=round(daily[last], 3),
        history=history,
        last_7_days_kwh=round(sum(daily[day] for day in week), 3) if complete_week else None,
        last_7_days_until=last if complete_week else None,
        month_kwh=round(sum(daily[day] for day in month_days), 3),
        month_until=max(month_days, default=None),
        previous_month_kwh=(
            round(sum(daily[day] for day in previous_days), 3) if previous_days else None
        ),
        previous_month_until=max(previous_days, default=None),
        previous_month_complete=previous_last in daily if previous_days else None,
        delay_days=(today - last).days,
    )


def _slot(day: date, sync_time: time) -> datetime:
    return datetime.combine(day, sync_time, PARIS)


def is_due(now: datetime, last_attempt: datetime | None, sync_time: time) -> bool:
    """True when today's sync has not been tried and its time has passed."""
    if last_attempt is None:
        return True
    now = now.astimezone(PARIS)
    return paris_day(last_attempt) < now.date() and now >= _slot(now.date(), sync_time)


def next_sync(now: datetime, last_attempt: datetime | None, sync_time: time) -> datetime:
    """Today's slot if it is ahead and not tried yet, otherwise tomorrow's."""
    now = now.astimezone(PARIS)
    today_slot = _slot(now.date(), sync_time)
    tried_today = last_attempt is not None and paris_day(last_attempt) == now.date()
    if today_slot > now and not tried_today:
        return today_slot
    return _slot(now.date() + timedelta(days=1), sync_time)
