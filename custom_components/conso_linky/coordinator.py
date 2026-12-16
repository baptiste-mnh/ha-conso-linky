"""Coordinator: local statistics for the sensors, one Conso API sync a day."""

import asyncio
import logging
import random
from datetime import date, datetime, time, timedelta
from typing import Any

from homeassistant.components.recorder import get_instance
from homeassistant.components.recorder.models import (
    StatisticData,
    StatisticMeanType,
    StatisticMetaData,
)
from homeassistant.components.recorder.statistics import (
    async_add_external_statistics,
    get_last_statistics,
    statistics_during_period,
)
from homeassistant.components.recorder.tasks import SynchronizeTask
from homeassistant.config_entries import ConfigEntry
from homeassistant.const import CONF_TOKEN
from homeassistant.core import CALLBACK_TYPE, HomeAssistant, callback
from homeassistant.helpers import issue_registry as ir
from homeassistant.helpers.aiohttp_client import async_get_clientsession
from homeassistant.helpers.event import async_track_point_in_time
from homeassistant.helpers.storage import Store
from homeassistant.helpers.update_coordinator import DataUpdateCoordinator
from homeassistant.util import dt as dt_util
from homeassistant.util.unit_conversion import EnergyConverter

from .api import (
    ConsoAuthError,
    ConsoBlockedError,
    ConsoClient,
    ConsoError,
    ConsoNoDataError,
    Point,
)
from .const import (
    CONF_PRM,
    CURVE,
    DAILY,
    DELAY_ISSUE_ID,
    DOMAIN,
    IP_BLOCK_URL,
    PENDING_KEY,
    STORE_KEY,
    STORE_VERSION,
    USER_AGENT,
)
from .stats import (
    PARIS,
    Stats,
    compute,
    curve_to_hours,
    daily_to_hours,
    day_start,
    is_due,
    merge,
    next_sync,
    paris_day,
)

_LOGGER = logging.getLogger(__name__)

type ConsoLinkyConfigEntry = ConfigEntry[ConsoLinkyCoordinator]

REFRESH_INTERVAL = timedelta(hours=1)
READ_DAYS = 70
CALL_PAUSE = 2  # seconds between two calls to Conso API
SLICE_DAYS = 7
MAX_CATCH_UP_DAYS = 21
HISTORY_DAYS = 365
DAILY_TRANCHE_DAYS = 182
DELAY_ISSUE_DAYS = 5
SYNC_WINDOW = (time(6), time(9, 59, 59))


class ConsoLinkyCoordinator(DataUpdateCoordinator[Stats]):
    """Read the sensor values from the recorder, sync the recorder from Conso API."""

    config_entry: ConsoLinkyConfigEntry

    def __init__(self, hass: HomeAssistant, entry: ConsoLinkyConfigEntry) -> None:
        super().__init__(
            hass,
            _LOGGER,
            config_entry=entry,
            name=DOMAIN,
            update_interval=REFRESH_INTERVAL,
        )
        self.prm: str = entry.data[CONF_PRM]
        self.statistic_id = f"{DOMAIN}:consumption_{self.prm}"
        self.sync_time = SYNC_WINDOW[0]
        self.last_attempt: datetime | None = None
        self.last_sync: datetime | None = None
        self._client = ConsoClient(
            async_get_clientsession(hass), entry.data[CONF_TOKEN], self.prm, USER_AGENT
        )
        self._store: Store[dict[str, str]] = Store(
            hass, STORE_VERSION, STORE_KEY.format(entry.entry_id)
        )
        self._metadata = StatisticMetaData(
            mean_type=StatisticMeanType.NONE,
            has_sum=True,
            name=f"Linky {self.prm} consommation",
            source=DOMAIN,
            statistic_id=self.statistic_id,
            unit_class=EnergyConverter.UNIT_CLASS,
            unit_of_measurement="kWh",
        )
        self._unsub_timer: CALLBACK_TYPE | None = None
        self._called_api = False

    async def async_load(self) -> None:
        """Load the sync state, drawing the daily sync time the first time."""
        data = await self._store.async_load() or {}
        sync_time = time.fromisoformat(data["sync_time"]) if "sync_time" in data else None
        if sync_time is None:
            low, high = (t.hour * 3600 + t.minute * 60 + t.second for t in SYNC_WINDOW)
            seconds = random.randint(low, high)
            sync_time = time(seconds // 3600, seconds % 3600 // 60, seconds % 60)
        self.sync_time = sync_time
        self.last_attempt = dt_util.parse_datetime(data.get("last_attempt", ""))
        self.last_sync = dt_util.parse_datetime(data.get("last_sync", ""))
        if "sync_time" not in data:
            await self._async_save()

    async def _async_save(self) -> None:
        data = {"sync_time": self.sync_time.isoformat()}
        if self.last_attempt:
            data["last_attempt"] = self.last_attempt.isoformat()
        if self.last_sync:
            data["last_sync"] = self.last_sync.isoformat()
        await self._store.async_save(data)

    async def _async_read(self, func: Any, *args: Any) -> Any:
        return await get_instance(self.hass).async_add_executor_job(func, *args)

    async def _async_update_data(self) -> Stats:
        """Compute the sensor values from the recorder. No network."""
        today = dt_util.now(PARIS).date()
        result = await self._async_read(
            statistics_during_period,
            self.hass,
            day_start(today - timedelta(days=READ_DAYS)),
            None,
            {self.statistic_id},
            "hour",
            None,
            {"change"},
        )
        daily: dict[date, float] = {}
        for row in result.get(self.statistic_id, []):
            day = paris_day(dt_util.utc_from_timestamp(row["start"]))
            daily[day] = daily.get(day, 0.0) + (row["change"] or 0.0)
        stats = compute(today, daily)
        self._update_issue(stats)
        return stats

    def _update_issue(self, stats: Stats) -> None:
        if stats.delay_days is None:
            return
        issue_id = DELAY_ISSUE_ID.format(self.prm)
        if stats.delay_days > DELAY_ISSUE_DAYS:
            ir.async_create_issue(
                self.hass,
                DOMAIN,
                issue_id,
                is_fixable=False,
                severity=ir.IssueSeverity.WARNING,
                translation_key="data_delay",
                translation_placeholders={"prm": self.prm, "days": str(stats.delay_days)},
            )
        else:
            ir.async_delete_issue(self.hass, DOMAIN, issue_id)

    @callback
    def async_start(self) -> None:
        """Sync now if it is due or just validated by the config flow, otherwise wait."""
        self.config_entry.async_on_unload(self._cancel_timer)
        validated = self.prm in self.hass.data.get(PENDING_KEY, {})
        if validated or is_due(dt_util.now(PARIS), self.last_attempt, self.sync_time):
            self._launch()
        else:
            self._schedule()

    @callback
    def _cancel_timer(self) -> None:
        if self._unsub_timer:
            self._unsub_timer()
            self._unsub_timer = None

    @callback
    def _launch(self, _now: datetime | None = None) -> None:
        self._unsub_timer = None
        self.config_entry.async_create_background_task(
            self.hass, self._async_sync_and_schedule(), f"{DOMAIN} sync {self.prm}"
        )

    @callback
    def _schedule(self) -> None:
        self._cancel_timer()
        when = next_sync(dt_util.now(PARIS), self.last_attempt, self.sync_time)
        _LOGGER.debug("Next sync of %s at %s", self.prm, when)
        self._unsub_timer = async_track_point_in_time(self.hass, self._launch, when)

    async def _async_sync_and_schedule(self) -> None:
        try:
            await self.async_sync()
        except Exception:
            _LOGGER.exception("Unexpected error while syncing %s", self.prm)
        self._schedule()

    async def async_sync(self) -> None:
        """Fetch the new measures into the recorder."""
        now = dt_util.now(PARIS)
        today = now.date()
        cached = self.hass.data.get(PENDING_KEY, {}).pop(self.prm, None)
        # Saved before the first call: a failure waits for tomorrow, even after a restart.
        self.last_attempt = now
        await self._async_save()
        self._called_api = False
        try:
            await self._async_sync(today, cached)
        except ConsoAuthError:
            _LOGGER.warning("Conso API rejected the token of %s, reauthentication needed", self.prm)
            self.config_entry.async_start_reauth(self.hass)
        except ConsoBlockedError:
            _LOGGER.error(
                "Conso API blocked the IP address of this Home Assistant. Do not retry: "
                "contacting the Conso API author is useless, no unblock is done on request. "
                "See %s",
                IP_BLOCK_URL,
            )
        except ConsoError as err:
            _LOGGER.warning("Sync of %s failed, next try tomorrow: %s", self.prm, err)
        else:
            self.last_sync = now
            await self._async_save()
            await self.async_refresh()

    async def _async_sync(self, today: date, cached: tuple[date, date, list[Point]] | None) -> None:
        last = await self._async_read(
            get_last_statistics, self.hass, 1, self.statistic_id, False, {"sum"}
        )
        rows = last.get(self.statistic_id)
        if rows:
            new_rows = await self._async_recent(today, cached, rows[0])
        else:
            new_rows = await self._async_initial(today, cached)
        if not new_rows:
            _LOGGER.debug("Nothing new for %s", self.prm)
            return
        async_add_external_statistics(
            self.hass,
            self._metadata,
            [StatisticData(start=r["start"], state=r["state"], sum=r["sum"]) for r in new_rows],
        )
        # async_block_till_done returns at once while the import is being written.
        # A task queued behind it only completes when the rows can be read.
        written = self.hass.loop.create_future()
        get_instance(self.hass).queue_task(SynchronizeTask(written))
        await written

    async def _async_fetch(self, kind: str, start: date, end: date) -> list[Point]:
        if self._called_api:
            await asyncio.sleep(CALL_PAUSE)
        self._called_api = True
        return await self._client.fetch(kind, start, end)

    async def _async_curve(
        self, start: date, end: date, cached: tuple[date, date, list[Point]] | None
    ) -> dict[datetime, float]:
        if cached and cached[:2] == (start, end):
            points = cached[2]
        else:
            try:
                points = await self._async_fetch(CURVE, start, end)
            except ConsoNoDataError:
                points = []
        return curve_to_hours(points, start, end)

    async def _async_recent(
        self, today: date, cached: tuple[date, date, list[Point]] | None, last_row: dict
    ) -> list[dict[str, Any]]:
        last_day = paris_day(dt_util.utc_from_timestamp(last_row["start"]))
        window_start = max(
            min(today - timedelta(days=SLICE_DAYS), last_day + timedelta(days=1)),
            today - timedelta(days=MAX_CATCH_UP_DAYS),
        )
        existing = await self._async_read(
            statistics_during_period,
            self.hass,
            day_start(window_start),
            None,
            {self.statistic_id},
            "hour",
            None,
            {"change", "sum"},
        )
        existing_rows = [
            {
                "start": dt_util.utc_from_timestamp(row["start"]),
                "change": row["change"],
                "sum": row["sum"],
            }
            for row in existing.get(self.statistic_id, [])
            if row["change"] is not None and row["sum"] is not None
        ]
        hours: dict[datetime, float] = {}
        # Slices are aligned on today, so the last one is the config flow's.
        end = today
        while end > window_start:
            start = max(end - timedelta(days=SLICE_DAYS), window_start)
            hours |= await self._async_curve(start, end, cached)
            end = start
        return merge(existing_rows, hours, last_row["sum"])

    async def _async_initial(
        self, today: date, cached: tuple[date, date, list[Point]] | None
    ) -> list[dict[str, Any]]:
        hours = await self._async_curve(today - timedelta(days=SLICE_DAYS), today, cached)
        first = min((paris_day(hour) for hour in hours), default=today)
        middle = first - timedelta(days=DAILY_TRANCHE_DAYS)
        for start, end in (
            (middle, first),
            (today - timedelta(days=HISTORY_DAYS), middle),
        ):
            try:
                points = await self._async_fetch(DAILY, start, end)
            except ConsoNoDataError:
                _LOGGER.info("End of the history of %s reached before %s", self.prm, end)
                break
            hours = daily_to_hours(points) | hours
        return merge([], hours, 0.0)
