"""The Conso Linky integration."""

from homeassistant.core import HomeAssistant
from homeassistant.helpers import issue_registry as ir
from homeassistant.helpers.storage import Store

from .const import CONF_PRM, DELAY_ISSUE_ID, DOMAIN, STORE_KEY, STORE_VERSION
from .coordinator import ConsoLinkyConfigEntry, ConsoLinkyCoordinator

PLATFORMS = ["sensor"]


async def async_setup_entry(hass: HomeAssistant, entry: ConsoLinkyConfigEntry) -> bool:
    coordinator = ConsoLinkyCoordinator(hass, entry)
    await coordinator.async_load()
    await coordinator.async_config_entry_first_refresh()
    entry.runtime_data = coordinator
    await hass.config_entries.async_forward_entry_setups(entry, PLATFORMS)
    coordinator.async_start()
    return True


async def async_unload_entry(hass: HomeAssistant, entry: ConsoLinkyConfigEntry) -> bool:
    return await hass.config_entries.async_unload_platforms(entry, PLATFORMS)


async def async_remove_entry(hass: HomeAssistant, entry: ConsoLinkyConfigEntry) -> None:
    # The statistics stay in the recorder on purpose.
    await Store(hass, STORE_VERSION, STORE_KEY.format(entry.entry_id)).async_remove()
    ir.async_delete_issue(hass, DOMAIN, DELAY_ISSUE_ID.format(entry.data[CONF_PRM]))
