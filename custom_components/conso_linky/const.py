"""Constants for the Conso Linky integration."""

from datetime import date

from homeassistant.util.hass_dict import HassKey

from .api import Point

DOMAIN = "conso_linky"

CONF_PRM = "prm"

# Keep in sync with manifest.json.
VERSION = "0.1.0"
USER_AGENT = f"ha-conso-linky/{VERSION} (+https://github.com/baptiste-mnh/ha-conso-linky)"

CURVE = "courbe_de_charge_consommation"
DAILY = "consommation_quotidienne"

CONSO_URL = "https://conso.boris.sh"
IP_BLOCK_URL = "https://conso.boris.sh/blocage-ip"

DELAY_ISSUE_ID = "data_delay_{}"

STORE_VERSION = 1
STORE_KEY = "conso_linky.{}"

# The config flow leaves its validation response here, keyed by PRM, so the
# first sync does not call the API again.
PENDING_KEY: HassKey[dict[str, tuple[date, date, list[Point]]]] = HassKey(DOMAIN)
