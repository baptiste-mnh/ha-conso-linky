"""ConsoClient against a mocked HTTP layer."""

import re
from datetime import date

import aiohttp
import pytest
from homeassistant.helpers.aiohttp_client import async_get_clientsession

from custom_components.conso_linky.api import (
    ConsoApiError,
    ConsoAuthError,
    ConsoBlockedError,
    ConsoClient,
    ConsoNoDataError,
    Point,
)

from .conftest import NO_DATA, PRM, TOKEN, curve_payload, day_curve, enedis_error

KIND = "courbe_de_charge_consommation"
URL = re.compile(rf"^https://conso\.boris\.sh/api/{KIND}")
START, END = date(2026, 5, 13), date(2026, 5, 20)


@pytest.fixture
async def client(hass, aioclient_mock):
    return ConsoClient(async_get_clientsession(hass), TOKEN, PRM, "test-agent/1.0")


async def test_200_returns_the_points(client, aioclient_mock):
    aioclient_mock.get(URL, json=curve_payload(day_curve(START, 1000)[:2]))
    points = await client.fetch(KIND, START, END)
    assert points == [
        Point("2026-05-13 00:30:00", 1000.0, "PT30M"),
        Point("2026-05-13 01:00:00", 1000.0, "PT30M"),
    ]


async def test_request_carries_the_token_user_agent_and_dates(client, aioclient_mock):
    aioclient_mock.get(URL, json=curve_payload([]))
    await client.fetch(KIND, START, END)
    _, url, _, headers = aioclient_mock.mock_calls[0]
    assert headers["Authorization"] == f"Bearer {TOKEN}"
    assert headers["User-Agent"] == "test-agent/1.0"
    assert dict(url.query) == {"pointId": PRM, "dateDebut": "2026-05-13", "dateFin": "2026-05-20"}


@pytest.mark.parametrize(
    ("status", "error"),
    [(401, ConsoAuthError), (403, ConsoBlockedError), (500, ConsoApiError), (400, ConsoApiError)],
)
async def test_http_status_maps_to_its_error(client, aioclient_mock, status, error):
    aioclient_mock.get(URL, status=status, text="boom")
    with pytest.raises(error) as raised:
        await client.fetch(KIND, START, END)
    assert type(raised.value) is error


@pytest.mark.parametrize(
    ("status", "body"),
    [
        (400, NO_DATA),
        (400, enedis_error("ADAM-ERR0125")),
        (400, enedis_error("ADAM-DC-0016")),
        (404, enedis_error("no_data_found")),
        (404, {"error": {"message": "Pas de mesure trouvée pour ce point"}}),
    ],
)
async def test_enedis_errors_without_data_are_no_data(client, aioclient_mock, status, body):
    aioclient_mock.get(URL, status=status, json=body)
    with pytest.raises(ConsoNoDataError):
        await client.fetch(KIND, START, END)


async def test_403_from_enedis_asks_for_a_new_token_not_an_ip_block(client, aioclient_mock):
    aioclient_mock.get(URL, status=403, json=enedis_error("ADAM-DC-0008"))
    with pytest.raises(ConsoAuthError):
        await client.fetch(KIND, START, END)


@pytest.mark.parametrize("exc", [TimeoutError(), aiohttp.ClientConnectionError("down")])
async def test_timeout_and_network_errors_are_api_errors(client, aioclient_mock, exc):
    aioclient_mock.get(URL, exc=exc)
    with pytest.raises(ConsoApiError):
        await client.fetch(KIND, START, END)


async def test_request_has_a_30_second_timeout(client, aioclient_mock):
    aioclient_mock.get(URL, json=curve_payload([]))
    session = client._session
    seen = {}
    original = session._request

    async def spy(*args, **kwargs):
        seen.update(kwargs)
        return await original(*args, **kwargs)

    object.__setattr__(session, "_request", spy)
    await client.fetch(KIND, START, END)
    assert seen["timeout"].total == 30


async def test_error_text_never_holds_the_token_and_stays_short(client, aioclient_mock):
    aioclient_mock.get(URL, status=500, text=f"{TOKEN} " + "x" * 500)
    with pytest.raises(ConsoApiError) as raised:
        await client.fetch(KIND, START, END)
    assert TOKEN not in str(raised.value)
    assert len(str(raised.value)) <= 200


async def test_network_error_text_never_holds_the_token(client, aioclient_mock):
    aioclient_mock.get(URL, exc=aiohttp.ClientError(f"proxy refused {TOKEN}"))
    with pytest.raises(ConsoApiError) as raised:
        await client.fetch(KIND, START, END)
    assert TOKEN not in str(raised.value)
