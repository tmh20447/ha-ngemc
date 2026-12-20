"""Sensors for North Georgia EMC.

The headline data (daily kWh) is delivered to the Energy dashboard through
long-term statistics by the coordinator. These sensors expose the latest
values for cards and automations.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from datetime import date

from homeassistant.components.sensor import (
    SensorDeviceClass,
    SensorEntity,
    SensorEntityDescription,
    SensorStateClass,
)
from homeassistant.config_entries import ConfigEntry
from homeassistant.const import UnitOfEnergy
from homeassistant.core import HomeAssistant
from homeassistant.helpers.device_registry import DeviceEntryType, DeviceInfo
from homeassistant.helpers.entity_platform import AddEntitiesCallback
from homeassistant.helpers.update_coordinator import CoordinatorEntity

from .const import DOMAIN, NAME
from .coordinator import NgemcCoordinator


@dataclass(frozen=True, kw_only=True)
class NgemcSensorDescription(SensorEntityDescription):
    """Describes an NGEMC sensor."""

    value_fn: Callable[[dict], float | date | None]
    # Unit built from HA's configured currency: "" -> "USD", "/kWh" -> "USD/kWh"
    currency_unit: str | None = None


SENSORS: tuple[NgemcSensorDescription, ...] = (
    NgemcSensorDescription(
        key="last_day_kwh",
        translation_key="last_day_kwh",
        native_unit_of_measurement=UnitOfEnergy.KILO_WATT_HOUR,
        device_class=SensorDeviceClass.ENERGY,
        state_class=SensorStateClass.TOTAL,
        value_fn=lambda d: d.get("last_day_kwh"),
    ),
    NgemcSensorDescription(
        key="last_reading",
        translation_key="last_reading",
        native_unit_of_measurement=UnitOfEnergy.KILO_WATT_HOUR,
        device_class=SensorDeviceClass.ENERGY,
        state_class=SensorStateClass.TOTAL_INCREASING,
        value_fn=lambda d: d.get("last_reading"),
    ),
    NgemcSensorDescription(
        key="last_bill_amount",
        translation_key="last_bill_amount",
        device_class=SensorDeviceClass.MONETARY,
        currency_unit="",
        value_fn=lambda d: d.get("last_bill_amount"),
    ),
    NgemcSensorDescription(
        key="last_bill_rate",
        translation_key="last_bill_rate",
        currency_unit="/kWh",
        suggested_display_precision=4,
        value_fn=lambda d: d.get("last_bill_rate"),
    ),
    NgemcSensorDescription(
        key="cycle_kwh",
        translation_key="cycle_kwh",
        native_unit_of_measurement=UnitOfEnergy.KILO_WATT_HOUR,
        device_class=SensorDeviceClass.ENERGY,
        state_class=SensorStateClass.TOTAL,
        value_fn=lambda d: d.get("cycle_kwh"),
    ),
    NgemcSensorDescription(
        key="bill_to_date",
        translation_key="bill_to_date",
        device_class=SensorDeviceClass.MONETARY,
        currency_unit="",
        suggested_display_precision=2,
        value_fn=lambda d: d.get("bill_to_date"),
    ),
    NgemcSensorDescription(
        key="last_usage_day",
        translation_key="last_usage_day",
        device_class=SensorDeviceClass.DATE,
        value_fn=lambda d: d.get("last_day"),
    ),
)


async def async_setup_entry(
    hass: HomeAssistant,
    entry: ConfigEntry,
    async_add_entities: AddEntitiesCallback,
) -> None:
    """Set up NGEMC sensors."""
    coordinator: NgemcCoordinator = entry.runtime_data
    async_add_entities(
        NgemcSensor(coordinator, entry, description) for description in SENSORS
    )


class NgemcSensor(CoordinatorEntity[NgemcCoordinator], SensorEntity):
    """A sensor exposing the latest NGEMC value."""

    entity_description: NgemcSensorDescription
    _attr_has_entity_name = True

    def __init__(
        self,
        coordinator: NgemcCoordinator,
        entry: ConfigEntry,
        description: NgemcSensorDescription,
    ) -> None:
        super().__init__(coordinator)
        self.entity_description = description
        self._attr_unique_id = f"{entry.unique_id}_{description.key}"
        self._attr_device_info = DeviceInfo(
            identifiers={(DOMAIN, entry.unique_id or entry.entry_id)},
            name=NAME
            + (
                f" ({coordinator.account.service_address})"
                if coordinator.account.service_address
                else ""
            ),
            manufacturer="North Georgia EMC",
            entry_type=DeviceEntryType.SERVICE,
        )

    @property
    def native_unit_of_measurement(self) -> str | None:
        if self.entity_description.currency_unit is not None:
            return f"{self.hass.config.currency}{self.entity_description.currency_unit}"
        return self.entity_description.native_unit_of_measurement

    @property
    def extra_state_attributes(self) -> dict | None:
        data = self.coordinator.data or {}
        if self.entity_description.key in ("bill_to_date", "cycle_kwh"):
            return {
                "period_start": data.get("cycle_start"),
                "days": data.get("cycle_days"),
                "energy_rate": data.get("cycle_energy_rate"),
                "monthly_fee": data.get("monthly_fee"),
            }
        if self.entity_description.key != "last_bill_amount":
            return None
        return {
            "billing_date": data.get("last_bill_date"),
            "kwh": data.get("last_bill_kwh"),
            "bills_found": data.get("bills_found"),
        }

    @property
    def native_value(self) -> float | date | None:
        return self.entity_description.value_fn(self.coordinator.data or {})
