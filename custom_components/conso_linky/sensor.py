"""Sensors computed from the recorder statistics."""

from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime
from typing import Any

from homeassistant.components.sensor import (
    SensorDeviceClass,
    SensorEntity,
    SensorEntityDescription,
)
from homeassistant.const import EntityCategory, UnitOfEnergy, UnitOfTime
from homeassistant.core import HomeAssistant
from homeassistant.helpers.device_registry import DeviceEntryType, DeviceInfo
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback
from homeassistant.helpers.update_coordinator import CoordinatorEntity

from .const import DOMAIN
from .coordinator import ConsoLinkyConfigEntry, ConsoLinkyCoordinator


def _iso(value: Any) -> str | None:
    return value.isoformat() if value else None


@dataclass(frozen=True, kw_only=True)
class ConsoLinkySensorDescription(SensorEntityDescription):
    value_fn: Callable[[ConsoLinkyCoordinator], Any]
    attrs_fn: Callable[[ConsoLinkyCoordinator], dict[str, Any]] | None = None


# No sensor has a state_class: the Energy dashboard would then record long-term
# statistics of its own and duplicate the external statistics this integration writes.
SENSORS = (
    ConsoLinkySensorDescription(
        key="last_day",
        translation_key="last_day",
        device_class=SensorDeviceClass.ENERGY,
        native_unit_of_measurement=UnitOfEnergy.KILO_WATT_HOUR,
        value_fn=lambda c: c.data.last_day_kwh,
        attrs_fn=lambda c: {
            "date": _iso(c.data.last_day),
            "historique": list(c.data.history) if c.data.history else None,
        },
    ),
    ConsoLinkySensorDescription(
        key="last_7_days",
        translation_key="last_7_days",
        device_class=SensorDeviceClass.ENERGY,
        native_unit_of_measurement=UnitOfEnergy.KILO_WATT_HOUR,
        value_fn=lambda c: c.data.last_7_days_kwh,
        attrs_fn=lambda c: {"jusqu_au": _iso(c.data.last_7_days_until)},
    ),
    ConsoLinkySensorDescription(
        key="month",
        translation_key="month",
        device_class=SensorDeviceClass.ENERGY,
        native_unit_of_measurement=UnitOfEnergy.KILO_WATT_HOUR,
        value_fn=lambda c: c.data.month_kwh,
        attrs_fn=lambda c: {"jusqu_au": _iso(c.data.month_until)},
    ),
    ConsoLinkySensorDescription(
        key="previous_month",
        translation_key="previous_month",
        device_class=SensorDeviceClass.ENERGY,
        native_unit_of_measurement=UnitOfEnergy.KILO_WATT_HOUR,
        value_fn=lambda c: c.data.previous_month_kwh,
        attrs_fn=lambda c: {
            "jusqu_au": _iso(c.data.previous_month_until),
            "complet": c.data.previous_month_complete,
        },
    ),
    ConsoLinkySensorDescription(
        key="data_delay",
        translation_key="data_delay",
        device_class=SensorDeviceClass.DURATION,
        native_unit_of_measurement=UnitOfTime.DAYS,
        entity_category=EntityCategory.DIAGNOSTIC,
        value_fn=lambda c: c.data.delay_days,
        attrs_fn=lambda c: {"dernier_jour": _iso(c.data.last_day)},
    ),
    ConsoLinkySensorDescription(
        key="last_sync",
        translation_key="last_sync",
        device_class=SensorDeviceClass.TIMESTAMP,
        entity_category=EntityCategory.DIAGNOSTIC,
        value_fn=lambda c: c.last_sync,
    ),
)


async def async_setup_entry(
    hass: HomeAssistant,
    entry: ConsoLinkyConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    coordinator = entry.runtime_data
    async_add_entities(ConsoLinkySensor(coordinator, description) for description in SENSORS)


class ConsoLinkySensor(CoordinatorEntity[ConsoLinkyCoordinator], SensorEntity):
    entity_description: ConsoLinkySensorDescription
    _attr_has_entity_name = True
    _unrecorded_attributes = frozenset({"historique"})

    def __init__(
        self, coordinator: ConsoLinkyCoordinator, description: ConsoLinkySensorDescription
    ) -> None:
        super().__init__(coordinator)
        self.entity_description = description
        self._attr_unique_id = f"{coordinator.prm}_{description.key}"
        self._attr_device_info = DeviceInfo(
            identifiers={(DOMAIN, coordinator.prm)},
            name=f"Linky {coordinator.prm}",
            manufacturer="Enedis",
            model="Linky",
            entry_type=DeviceEntryType.SERVICE,
        )

    @property
    def native_value(self) -> float | int | datetime | None:
        return self.entity_description.value_fn(self.coordinator)

    @property
    def extra_state_attributes(self) -> dict[str, Any] | None:
        if self.entity_description.attrs_fn is None:
            return None
        return self.entity_description.attrs_fn(self.coordinator)
