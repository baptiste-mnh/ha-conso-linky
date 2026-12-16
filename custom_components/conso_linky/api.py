"""Client for the Conso API."""

import base64
import json
import math
from datetime import date
from typing import Any, NamedTuple

import aiohttp

API_URL = "https://conso.boris.sh/api"
REQUEST_TIMEOUT = 30
MAX_MESSAGE = 200

# Found in the body of an error, they mean that there is no data for the period.
NO_DATA_MARKERS = (
    "adam-err0123",  # before the activation of the meter
    "adam-err0125",  # before the history limit
    "adam-dc-0016",  # same
    "no_data_found",
    "pas de mesure trouv",
)
# Conso API relays the Enedis errors with this message.
ENEDIS_ERROR = "the enedis api returned an error"


class ConsoError(Exception):
    """Base class of the Conso API errors."""


class ConsoAuthError(ConsoError):
    """The token is invalid or expired (401)."""


class ConsoBlockedError(ConsoError):
    """The IP address is blocked by Conso API (403)."""


class ConsoNoDataError(ConsoError):
    """The requested period is outside the available history."""


class ConsoApiError(ConsoError):
    """Any other failure: HTTP status, timeout, network, invalid JSON."""


class Point(NamedTuple):
    """One measure: `d` is the date, `v` the value, `p` the ISO duration if any."""

    d: str
    v: float
    p: str | None


def prms_from_token(token: str) -> list[str]:
    """Return the PRMs of a Conso API token, or [] when it cannot be read."""
    try:
        payload = token.split(".")[1]
        payload += "=" * (-len(payload) % 4)
        sub = json.loads(base64.urlsafe_b64decode(payload))["sub"]
    except IndexError, KeyError, TypeError, ValueError:
        return []
    if isinstance(sub, str):
        sub = [sub]
    if not isinstance(sub, list):
        return []
    return [prm for prm in sub if isinstance(prm, str) and prm]


def parse_points(payload: Any) -> list[Point]:
    """Read `grandeur[0].points[]`, skipping the points without a numeric value."""
    try:
        raw_points = payload["grandeur"][0]["points"]
    except IndexError, KeyError, TypeError:
        return []
    if not isinstance(raw_points, list):
        return []
    points = []
    for raw in raw_points:
        if not isinstance(raw, dict) or not isinstance(raw.get("d"), str):
            continue
        try:
            value = float(raw["v"])
        except KeyError, TypeError, ValueError:
            continue
        if not math.isfinite(value):
            continue
        period = raw.get("p")
        points.append(Point(raw["d"], value, period if isinstance(period, str) else None))
    return points


class ConsoClient:
    """Fetch the measures of one PRM."""

    def __init__(
        self, session: aiohttp.ClientSession, token: str, prm: str, user_agent: str
    ) -> None:
        self._session = session
        self._token = token
        self._prm = prm
        self._headers = {
            "Authorization": f"Bearer {token}",
            "Accept": "application/json",
            "User-Agent": user_agent,
        }

    def _clean(self, text: str) -> str:
        return text.replace(self._token, "***")[:MAX_MESSAGE]

    async def fetch(self, kind: str, start: date, end: date) -> list[Point]:
        """Fetch [start, end) of one measure type."""
        params = {
            "pointId": self._prm,
            "dateDebut": start.isoformat(),
            "dateFin": end.isoformat(),
        }
        try:
            async with self._session.get(
                f"{API_URL}/{kind}",
                params=params,
                headers=self._headers,
                timeout=aiohttp.ClientTimeout(total=REQUEST_TIMEOUT),
            ) as response:
                status = response.status
                if status == 200:
                    payload = await response.json(content_type=None)
                else:
                    body = await response.text()
        except (TimeoutError, aiohttp.ClientError) as err:
            raise ConsoApiError(self._clean(str(err) or type(err).__name__)) from err
        except ValueError as err:
            raise ConsoApiError("Invalid JSON in the response") from err

        if status == 200:
            return parse_points(payload)
        if status == 401:
            raise ConsoAuthError("The token is invalid or expired")
        lowered = body.lower()
        if status == 403:
            if ENEDIS_ERROR in lowered:
                raise ConsoAuthError("Enedis refuses the access, the consent may have expired")
            raise ConsoBlockedError("The IP address is blocked by Conso API")
        if any(marker in lowered for marker in NO_DATA_MARKERS):
            raise ConsoNoDataError(self._clean(body))
        raise ConsoApiError(self._clean(f"HTTP {status}: {body}"))
