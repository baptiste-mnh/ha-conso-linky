"""Sensors, device and repair issue, after a real install against the fake API."""

import pytest
from homeassistant.helpers import device_registry as dr
from homeassistant.helpers import entity_registry as er
from homeassistant.helpers import issue_registry as ir

from custom_components.conso_linky.const import DOMAIN

from .conftest import DAY, NOW, PRM, TODAY, advance, get_entry, install, kwh, paris_at

pytestmark = pytest.mark.usefixtures(
    "recorder_mock", "enable_custom_integrations", "no_pause", "sync_at_8", "clock"
)

KEYS = ("last_day", "last_7_days", "month", "previous_month", "data_delay", "last_sync")


def total(first, last):
    return sum(kwh(first + n * DAY) for n in range((last - first).days + 1))


def sensor(hass, key):
    entity_id = er.async_get(hass).async_get_entity_id("sensor", DOMAIN, f"{PRM}_{key}")
    assert entity_id, key
    return hass.states.get(entity_id)


async def test_states_and_attributes(hass, api):
    await install(hass)
    yesterday = TODAY - DAY

    last_day = sensor(hass, "last_day")
    assert float(last_day.state) == pytest.approx(kwh(yesterday))
    assert last_day.attributes["date"] == "2026-05-19"
    history = last_day.attributes["historique"]
    assert len(history) == 31
    assert history[0] == {"date": "2026-04-19", "kwh": kwh(TODAY - 31 * DAY)}
    assert history[-1] == {"date": "2026-05-19", "kwh": kwh(yesterday)}

    week = sensor(hass, "last_7_days")
    assert float(week.state) == pytest.approx(total(yesterday - 6 * DAY, yesterday))
    assert week.attributes["jusqu_au"] == "2026-05-19"

    month = sensor(hass, "month")
    assert float(month.state) == pytest.approx(total(TODAY.replace(day=1), yesterday))
    assert month.attributes["jusqu_au"] == "2026-05-19"

    previous = sensor(hass, "previous_month")
    assert float(previous.state) == pytest.approx(
        total(TODAY.replace(month=4, day=1), TODAY.replace(month=4, day=30))
    )
    assert previous.attributes["jusqu_au"] == "2026-04-30"
    assert previous.attributes["complet"] is True

    delay = sensor(hass, "data_delay")
    assert delay.state == "1"
    assert delay.attributes["dernier_jour"] == "2026-05-19"

    assert sensor(hass, "last_sync").state == NOW.isoformat()


async def test_units_device_classes_and_no_state_class(hass, api):
    await install(hass)
    expected = {
        "last_day": ("kWh", "energy"),
        "last_7_days": ("kWh", "energy"),
        "month": ("kWh", "energy"),
        "previous_month": ("kWh", "energy"),
        "data_delay": ("d", "duration"),
        "last_sync": (None, "timestamp"),
    }
    for key, (unit, device_class) in expected.items():
        attributes = sensor(hass, key).attributes
        assert attributes.get("unit_of_measurement") == unit, key
        assert attributes.get("device_class") == device_class, key
        assert "state_class" not in attributes, key


async def test_all_sensors_belong_to_one_linky_device(hass, api):
    await install(hass)
    registry = er.async_get(hass)
    device = dr.async_get(hass).async_get_device_by_identifier(
        (DOMAIN, PRM), get_entry(hass).entry_id
    )
    assert device.name == f"Linky {PRM}"
    assert device.manufacturer == "Enedis"
    assert device.model == "Linky"
    entities = er.async_entries_for_device(registry, device.id)
    assert sorted(e.unique_id for e in entities) == sorted(f"{PRM}_{key}" for key in KEYS)


async def test_delay_issue_exists_above_five_days_and_goes_when_data_is_back(hass, api, clock):
    await install(hass)
    issues = ir.async_get(hass)
    issue_id = f"data_delay_{PRM}"
    api.latest = TODAY - DAY  # the meter stops sending

    for n in range(1, 5):  # delay 5 at most
        await advance(hass, clock, paris_at(TODAY + n * DAY, 12))
    assert sensor(hass, "data_delay").state == "5"
    assert issues.async_get_issue(DOMAIN, issue_id) is None

    await advance(hass, clock, paris_at(TODAY + 5 * DAY, 12))
    assert sensor(hass, "data_delay").state == "6"
    issue = issues.async_get_issue(DOMAIN, issue_id)
    assert issue.translation_key == "data_delay"
    assert issue.translation_placeholders == {"prm": PRM, "days": "6"}

    api.latest = None
    await advance(hass, clock, paris_at(TODAY + 6 * DAY, 12))
    assert sensor(hass, "data_delay").state == "1"
    assert issues.async_get_issue(DOMAIN, issue_id) is None


async def test_delay_issue_goes_with_the_entry(hass, api, clock):
    await install(hass)
    api.latest = TODAY - DAY
    await advance(hass, clock, paris_at(TODAY + 6 * DAY, 12))
    issue_id = f"data_delay_{PRM}"
    assert ir.async_get(hass).async_get_issue(DOMAIN, issue_id)

    # Past the days read from the recorder, the delay is unknown but the alert stays.
    await advance(hass, clock, paris_at(TODAY + 90 * DAY, 12))
    assert sensor(hass, "data_delay").state == "unknown"
    assert ir.async_get(hass).async_get_issue(DOMAIN, issue_id)

    await hass.config_entries.async_remove(get_entry(hass).entry_id)
    assert ir.async_get(hass).async_get_issue(DOMAIN, issue_id) is None
