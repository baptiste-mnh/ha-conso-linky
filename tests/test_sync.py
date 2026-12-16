"""Install, import, daily sync, failures and restarts, against the fake Conso API."""

import logging

import pytest
from homeassistant.config_entries import SOURCE_REAUTH
from homeassistant.const import CONF_TOKEN, STATE_UNAVAILABLE
from homeassistant.helpers import entity_registry as er

from custom_components.conso_linky.const import CURVE, DAILY, DOMAIN

from .conftest import (
    DAY,
    PRM,
    TODAY,
    TOKEN,
    Call,
    advance,
    assert_consistent,
    build_jwt,
    daily_totals,
    expected_totals,
    get_entry,
    install,
    kwh,
    paris_at,
    read_rows,
    settle,
)

pytestmark = pytest.mark.usefixtures(
    "recorder_mock", "enable_custom_integrations", "no_pause", "sync_at_8", "clock"
)

HISTORY_START = TODAY - 365 * DAY


def calls_of(api, kind):
    return [call for call in api.calls if call.kind == kind]


async def test_install_day_costs_three_calls_then_none_until_the_next_day(hass, api, clock):
    await install(hass)
    assert [call.kind for call in api.calls] == [CURVE, DAILY, DAILY]

    # The drawn time (08:00) passes: the import already counts as today's sync.
    await advance(hass, clock, paris_at(TODAY, 12))
    await advance(hass, clock, paris_at(TODAY, 23, 30))
    assert api.count() == 3

    await advance(hass, clock, paris_at(TODAY + DAY, 9))
    assert api.calls[3:] == [Call(CURVE, TODAY + DAY - 7 * DAY, TODAY + DAY)]


@pytest.mark.parametrize(
    ("curve_from", "first"),
    [(TODAY - 7 * DAY, TODAY - 7 * DAY), (TODAY - 3 * DAY, TODAY - 3 * DAY), ("none", TODAY)],
    ids=["full-curve", "curve-starting-late", "empty-curve"],
)
async def test_import_junction_has_no_daily_point_on_the_first_curve_day(
    hass, api, curve_from, first
):
    api.curve_from = TODAY + 10 * DAY if curve_from == "none" else curve_from
    await install(hass)

    # the daily tranches stop (dateFin excluded) at the first day the curve covers
    daily = calls_of(api, DAILY)
    assert [(c.start, c.end) for c in daily] == [
        (first - 182 * DAY, first),
        (HISTORY_START, first - 182 * DAY),
    ]
    rows = await read_rows(hass)
    assert_consistent(rows)
    # each day counted once, so every total is the day's consumption and the sum their total
    assert daily_totals(rows) == pytest.approx(expected_totals(HISTORY_START, TODAY - DAY))
    assert rows[-1]["sum"] == pytest.approx(sum(kwh(d) for d in daily_totals(rows)))


async def test_empty_curve_at_import_then_full_curve_the_next_day(hass, api, clock):
    api.curve_from = TODAY + 10 * DAY
    await install(hass)
    assert daily_totals(await read_rows(hass)) == pytest.approx(
        expected_totals(HISTORY_START, TODAY - DAY)
    )

    api.curve_from = TODAY - 30 * DAY
    await advance(hass, clock, paris_at(TODAY + DAY, 9))
    rows = await read_rows(hass)
    assert_consistent(rows)
    assert daily_totals(rows) == pytest.approx(expected_totals(HISTORY_START, TODAY))
    assert rows[-1]["sum"] == pytest.approx(sum(kwh(d) for d in daily_totals(rows)))


async def test_daily_row_replaced_by_a_curve_without_its_first_hour(hass, api, clock):
    api.curve_from = TODAY + 10 * DAY
    await install(hass)

    api.curve_from = TODAY - 30 * DAY
    api.curve_skip = {TODAY - 2 * DAY}
    for n in (1, 2, 3):
        await advance(hass, clock, paris_at(TODAY + n * DAY, 9))
        rows = await read_rows(hass)
        assert_consistent(rows)
        assert all(row["state"] >= 0 for row in rows)
        day = TODAY - 2 * DAY
        assert daily_totals(rows)[day] == pytest.approx(kwh(day) * 23 / 24)


async def test_end_of_history_on_the_second_tranche_writes_what_was_fetched(hass, api):
    api.daily_from = TODAY - 200 * DAY
    await install(hass)
    assert api.count() == 3
    rows = await read_rows(hass)
    first = TODAY - 7 * DAY
    assert daily_totals(rows) == pytest.approx(expected_totals(first - 182 * DAY, TODAY - DAY))
    assert rows[-1]["sum"] == pytest.approx(sum(kwh(d) for d in daily_totals(rows)))


async def test_failed_import_writes_nothing_and_waits_for_the_next_day(hass, api, clock):
    api.queue(DAILY, None, (500, "boom"))
    await install(hass)
    assert api.count() == 3
    assert await read_rows(hass) == []

    await hass.config_entries.async_reload(get_entry(hass).entry_id)
    await settle(hass)
    await advance(hass, clock, paris_at(TODAY, 12))
    assert api.count() == 3
    assert await read_rows(hass) == []

    await advance(hass, clock, paris_at(TODAY + DAY, 9))
    assert api.count() == 6
    assert daily_totals(await read_rows(hass)) == pytest.approx(
        expected_totals(HISTORY_START + DAY, TODAY)
    )


async def test_reload_after_a_sync_makes_no_call(hass, api):
    await install(hass)
    calls = api.count()
    assert await hass.config_entries.async_reload(get_entry(hass).entry_id)
    await settle(hass)
    assert api.count() == calls


async def test_data_coming_back_after_a_delay_fills_the_gap_without_a_jump(hass, api, clock):
    await install(hass)
    api.latest = TODAY - DAY  # the meter stops sending
    for n in (1, 2, 3):
        await advance(hass, clock, paris_at(TODAY + n * DAY, 9))
    assert max(daily_totals(await read_rows(hass))) == TODAY - DAY

    api.latest = None
    await advance(hass, clock, paris_at(TODAY + 4 * DAY, 9))
    rows = await read_rows(hass)
    assert_consistent(rows)
    assert daily_totals(rows) == pytest.approx(expected_totals(HISTORY_START, TODAY + 3 * DAY))
    assert rows[-1]["sum"] == pytest.approx(sum(kwh(d) for d in daily_totals(rows)))


async def test_catch_up_after_a_long_stop_is_capped_at_three_calls(hass, api, clock):
    await install(hass)
    before = api.count()
    later = TODAY + 40 * DAY
    await advance(hass, clock, paris_at(later, 9))
    new = api.calls[before:]
    assert [call.kind for call in new] == [CURVE] * 3
    assert min(call.start for call in new) == later - 21 * DAY
    assert max(call.end for call in new) == later


async def test_401_starts_a_reauth_flow_and_keeps_one_call_a_day(hass, api, clock):
    await install(hass)
    entry = get_entry(hass)
    api.always(CURVE, 401)
    await advance(hass, clock, paris_at(TODAY + DAY, 9))
    flows = hass.config_entries.flow.async_progress_by_handler(
        DOMAIN, match_context={"source": SOURCE_REAUTH}
    )
    assert [flow["context"]["entry_id"] for flow in flows] == [entry.entry_id]

    calls = api.count()
    for _ in range(3):
        await hass.config_entries.async_reload(entry.entry_id)
        await settle(hass)
    assert api.count() == calls
    await advance(hass, clock, paris_at(TODAY + 2 * DAY, 9))
    assert api.count() == calls + 1


async def test_500_during_a_sync_keeps_the_sensors_available(hass, api, clock):
    await install(hass)
    registry = er.async_get(hass)
    entity_ids = [e.entity_id for e in registry.entities.values() if e.platform == DOMAIN]
    last_sync_id = registry.async_get_entity_id("sensor", DOMAIN, f"{PRM}_last_sync")
    last_sync = hass.states.get(last_sync_id).state
    calls = api.count()

    api.always(CURVE, 500, "oops")
    await advance(hass, clock, paris_at(TODAY + DAY, 9))
    assert api.count() == calls + 1
    assert len(entity_ids) == 6
    assert all(hass.states.get(e).state != STATE_UNAVAILABLE for e in entity_ids)
    assert hass.states.get(last_sync_id).state == last_sync
    assert not hass.config_entries.flow.async_progress_by_handler(DOMAIN)


async def test_reauth_success_reloads_and_reuses_the_validation_response(hass, api, clock):
    new_token = build_jwt([PRM], iat=2)
    await install(hass)
    entry = get_entry(hass)
    api.always(CURVE, 401)
    await advance(hass, clock, paris_at(TODAY + DAY, 9))
    flow = hass.config_entries.flow.async_progress_by_handler(
        DOMAIN, match_context={"source": SOURCE_REAUTH}
    )[0]
    api.restore(CURVE)
    calls = api.count()

    result = await hass.config_entries.flow.async_configure(
        flow["flow_id"], {CONF_TOKEN: new_token}
    )
    await settle(hass)
    assert result["reason"] == "reauth_successful"
    assert entry.data[CONF_TOKEN] == new_token
    # The validation call is the only one: the sync of the reload reused its response.
    assert api.calls[calls:] == [Call(CURVE, TODAY - 6 * DAY, TODAY + DAY)]
    assert max(daily_totals(await read_rows(hass))) == TODAY


async def test_removing_then_adding_the_entry_keeps_statistics_and_skips_the_import(hass, api):
    await install(hass)
    before = await read_rows(hass)
    await hass.config_entries.async_remove(get_entry(hass).entry_id)
    await settle(hass)
    assert await read_rows(hass) == before

    calls = api.count()
    await install(hass)
    assert api.calls[calls:] == [Call(CURVE, TODAY - 7 * DAY, TODAY)]
    after = await read_rows(hass)
    assert after == before


async def test_token_never_appears_in_the_debug_logs(hass, api, clock, caplog):
    caplog.set_level(logging.DEBUG)
    api.queue(DAILY, None, (500, f"echo of {TOKEN}"))
    await install(hass)
    api.always(CURVE, 500, f"echo of {TOKEN}")
    await advance(hass, clock, paris_at(TODAY + DAY, 9))
    assert caplog.text.count("Sync of") == 2
    payload = TOKEN.split(".")[1]
    assert TOKEN not in caplog.text
    assert payload not in caplog.text
