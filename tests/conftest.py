"""Shared helpers: fake JWT, payload builders, a fake Conso API, recorder readers."""

import base64
import json
import re
from collections import namedtuple
from collections.abc import Iterator
from datetime import UTC, date, datetime, time, timedelta
from types import SimpleNamespace
from typing import Any

import pytest
from homeassistant.components.recorder import get_instance
from homeassistant.components.recorder.statistics import statistics_during_period
from homeassistant.const import CONF_TOKEN
from homeassistant.core import HomeAssistant
from homeassistant.util import dt as dt_util
from pytest_homeassistant_custom_component.common import async_fire_time_changed
from pytest_homeassistant_custom_component.components.recorder.common import (
    async_wait_recording_done,
)
from pytest_homeassistant_custom_component.test_util.aiohttp import (
    AiohttpClientMocker,
    AiohttpClientMockResponse,
)

from custom_components.conso_linky import coordinator
from custom_components.conso_linky.api import Point, parse_points
from custom_components.conso_linky.const import CURVE, DAILY, DOMAIN
from custom_components.conso_linky.stats import PARIS, day_start, paris_day

PRM = "12345678901234"
OTHER_PRM = "98765432109876"
STAT_ID = f"{DOMAIN}:consumption_{PRM}"

# 05:00 in Paris, before the drawn sync time (08:00).
NOW = datetime(2026, 5, 20, 3, 0, tzinfo=UTC)
TODAY = date(2026, 5, 20)
DAY = timedelta(days=1)


def enedis_error(code: str, description: str = "") -> dict[str, Any]:
    """An Enedis error, the way Conso API relays it."""
    return {
        "status": 400,
        "message": "The Enedis API returned an error",
        "error": {"error": code, "error_description": description},
    }


# A real response, for a period before the activation of the meter.
NO_DATA = enedis_error(
    "ADAM-ERR0123",
    "La demande ne peut pas aboutir, la période demandée est antérieure à la date de "
    "dernière mise en service du point.",
)

Call = namedtuple("Call", "kind start end")


def build_jwt(sub: Any, **claims: Any) -> str:
    """A JWT-shaped token, signature not checked by the integration."""

    def part(data: dict) -> str:
        return base64.urlsafe_b64encode(json.dumps(data).encode()).decode().rstrip("=")

    return f"{part({'alg': 'HS256', 'typ': 'JWT'})}.{part({'sub': sub, **claims})}.sig"


TOKEN = build_jwt([PRM])


def kwh(day: date) -> float:
    """What the fake meter consumed on a day, whichever endpoint serves it."""
    return 24.0 * (day.day % 5 + 1)


def day_curve(day: date, watts: float, period: str | None = "PT30M") -> list[dict[str, str]]:
    """The 30-min points of a Paris day, `d` being the end of each interval, DST included."""
    start, end = day_start(day), day_start(day + DAY)
    points = []
    moment = start + timedelta(minutes=30)
    while moment <= end:
        point = {"d": moment.astimezone(PARIS).strftime("%Y-%m-%d %H:%M:%S"), "v": str(watts)}
        if period:
            point["p"] = period
        points.append(point)
        moment += timedelta(minutes=30)
    return points


def curve_payload(points: list[dict]) -> dict:
    return {"grandeur": [{"points": points}]}


def daily_payload(wh_by_day: dict[date, float]) -> dict:
    points = [{"d": f"{day} 00:00:00", "v": str(wh)} for day, wh in wh_by_day.items()]
    return {"grandeur": [{"points": points}]}


def curve_points(day: date, watts: float, period: str | None = "PT30M") -> list[Point]:
    return parse_points(curve_payload(day_curve(day, watts, period)))


class FakeApi:
    """Conso API: the same meter served by both endpoints, with scripted failures."""

    def __init__(self, aioclient_mock: AiohttpClientMocker) -> None:
        self.calls: list[Call] = []
        self.delay = 1  # the last day with data is today - delay...
        self.latest: date | None = None  # ...unless pinned here
        self.curve_from = date.min  # first day the curve has
        self.curve_skip: set[date] = set()  # days served without their first hour
        self.daily_from = date.min  # before it, the daily endpoint says "end of history"
        self._queues: dict[str, list] = {}
        self._always: dict[str, tuple[int, str]] = {}
        aioclient_mock.get(re.compile(r"^https://conso\.boris\.sh/api/"), side_effect=self._handle)

    def queue(self, kind: str, *responses: tuple[int, str] | None) -> None:
        """The next calls of a kind answer these, None meaning normally."""
        self._queues[kind] = list(responses)

    def always(self, kind: str, status: int, text: str = "") -> None:
        self._always[kind] = (status, text)

    def restore(self, kind: str) -> None:
        self._always.pop(kind, None)

    def count(self, kind: str | None = None) -> int:
        return sum(1 for call in self.calls if kind in (None, call.kind))

    def _last_day(self) -> date:
        return self.latest or dt_util.now(PARIS).date() - self.delay * DAY

    async def _handle(self, method: str, url: Any, data: Any) -> AiohttpClientMockResponse:
        kind = url.path.rsplit("/", 1)[-1]
        start = date.fromisoformat(url.query["dateDebut"])
        end = date.fromisoformat(url.query["dateFin"])
        self.calls.append(Call(kind, start, end))
        scripted = self._queues.get(kind)
        override = scripted.pop(0) if scripted else self._always.get(kind)
        if override:
            return AiohttpClientMockResponse(method, url, status=override[0], text=override[1])
        last = self._last_day()
        days = [start + n * DAY for n in range((end - start).days)]
        if kind == CURVE:
            points = []
            for day in days:
                if self.curve_from <= day <= last:
                    served = day_curve(day, 1000.0 * (day.day % 5 + 1))
                    points += served[2:] if day in self.curve_skip else served
            payload = curve_payload(points)
        else:
            if kind == DAILY and start < self.daily_from:
                return AiohttpClientMockResponse(method, url, status=400, json=NO_DATA)
            payload = daily_payload({d: kwh(d) * 1000 for d in days if d <= last})
        return AiohttpClientMockResponse(method, url, json=payload)


@pytest.fixture
def api(aioclient_mock: AiohttpClientMocker) -> FakeApi:
    return FakeApi(aioclient_mock)


@pytest.fixture
def no_pause(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(coordinator, "CALL_PAUSE", 0)


@pytest.fixture
def sync_at_8(monkeypatch: pytest.MonkeyPatch) -> None:
    """The drawn daily sync time is always 08:00 Paris."""
    fake_random = SimpleNamespace(randint=lambda low, high: 8 * 3600)
    monkeypatch.setattr(coordinator, "random", fake_random)


@pytest.fixture
def clock(freezer: Any) -> Iterator[Any]:
    freezer.move_to(NOW)
    yield freezer


def paris_at(day: date, hour: int = 0, minute: int = 0) -> datetime:
    return datetime.combine(day, time(hour, minute), PARIS).astimezone(UTC)


async def settle(hass: HomeAssistant) -> None:
    await hass.async_block_till_done(wait_background_tasks=True)
    await async_wait_recording_done(hass)


async def advance(hass: HomeAssistant, clock: Any, when: datetime) -> None:
    """Move the clock, fire the due timers, wait for the sync they start."""
    clock.move_to(when)
    async_fire_time_changed(hass, when)
    await settle(hass)


async def install(hass: HomeAssistant, token: str = TOKEN) -> Any:
    """Run the config flow with a token and wait until the import is done."""
    result = await hass.config_entries.flow.async_init(DOMAIN, context={"source": "user"})
    result = await hass.config_entries.flow.async_configure(result["flow_id"], {CONF_TOKEN: token})
    await settle(hass)
    return result


def get_entry(hass: HomeAssistant) -> Any:
    return hass.config_entries.async_entries(DOMAIN)[0]


async def read_rows(hass: HomeAssistant) -> list[dict[str, Any]]:
    """The hourly statistics as stored: start (UTC), state, sum."""
    result = await get_instance(hass).async_add_executor_job(
        statistics_during_period,
        hass,
        datetime(2000, 1, 1, tzinfo=UTC),
        None,
        {STAT_ID},
        "hour",
        None,
        {"state", "sum"},
    )
    return [
        {
            "start": dt_util.utc_from_timestamp(row["start"]),
            "state": row["state"],
            "sum": row["sum"],
        }
        for row in result.get(STAT_ID, [])
    ]


def daily_totals(rows: list[dict[str, Any]]) -> dict[date, float]:
    totals: dict[date, float] = {}
    for row in rows:
        day = paris_day(row["start"])
        totals[day] = totals.get(day, 0.0) + row["state"]
    return totals


def expected_totals(first: date, last: date) -> dict[date, float]:
    return {first + n * DAY: kwh(first + n * DAY) for n in range((last - first).days + 1)}


def assert_consistent(rows: list[dict[str, Any]]) -> None:
    """Strictly increasing starts, and every sum is the previous one plus the state."""
    previous_sum = 0.0
    previous_start = None
    for row in rows:
        assert previous_start is None or row["start"] > previous_start
        assert row["sum"] == pytest.approx(previous_sum + row["state"])
        previous_sum, previous_start = row["sum"], row["start"]
