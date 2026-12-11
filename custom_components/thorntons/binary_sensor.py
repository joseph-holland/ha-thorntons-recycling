"""Binary sensors: collection today/tomorrow, low balance, connectivity."""

from __future__ import annotations

from datetime import timedelta
from typing import Any

from homeassistant.components.binary_sensor import BinarySensorDeviceClass, BinarySensorEntity
from homeassistant.const import EntityCategory
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback
from homeassistant.util import dt as dt_util

from .analytics import types_on
from .const import CONF_LOW_BALANCE, DEFAULT_LOW_BALANCE
from .coordinator import ThorntonsConfigEntry, ThorntonsCoordinator
from .entity import ThorntonsEntity
from .models import WASTE_TYPE_LABELS, WasteType


class CollectionOnDaySensor(ThorntonsEntity, BinarySensorEntity):
    """On when a collection (optionally of one type) is due today or tomorrow."""

    def __init__(self, coordinator: ThorntonsCoordinator, offset: int, waste_type: WasteType | None) -> None:
        when = "today" if offset == 0 else "tomorrow"
        suffix = waste_type.value if waste_type else "any"
        super().__init__(coordinator, f"{suffix}_collection_{when}")
        self.offset = offset
        self.waste_type = waste_type
        if waste_type is None:
            self._attr_translation_key = f"collection_{when}"
        else:
            self._attr_translation_key = f"bin_collection_{when}"
            self._attr_translation_placeholders = {"bin": WASTE_TYPE_LABELS[waste_type]}

    def _types(self) -> list[WasteType]:
        day = dt_util.now().date() + timedelta(days=self.offset)
        return types_on(self.coordinator.data.schedule, day)

    @property
    def is_on(self) -> bool:
        types = self._types()
        return bool(types) if self.waste_type is None else self.waste_type in types

    @property
    def extra_state_attributes(self) -> dict[str, Any] | None:
        if self.waste_type is not None:
            return None
        return {"waste_types": [t.value for t in self._types()]}


class LowBalanceSensor(ThorntonsEntity, BinarySensorEntity):
    """On when the balance is below the configured threshold."""

    _attr_translation_key = "low_balance"
    _attr_device_class = BinarySensorDeviceClass.PROBLEM
    _live = True

    def __init__(self, coordinator: ThorntonsCoordinator) -> None:
        super().__init__(coordinator, "low_balance")

    @property
    def _threshold(self) -> float:
        return float(self.coordinator.config_entry.options.get(CONF_LOW_BALANCE, DEFAULT_LOW_BALANCE))

    @property
    def is_on(self) -> bool | None:
        balance = self.coordinator.data.account.balance
        return None if balance is None else balance < self._threshold

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        return {"threshold": self._threshold}


class ConnectivitySensor(ThorntonsEntity, BinarySensorEntity):
    """On when the last refresh from Thorntons succeeded."""

    _attr_translation_key = "api_connected"
    _attr_device_class = BinarySensorDeviceClass.CONNECTIVITY
    _attr_entity_category = EntityCategory.DIAGNOSTIC

    def __init__(self, coordinator: ThorntonsCoordinator) -> None:
        super().__init__(coordinator, "api_connected")

    @property
    def available(self) -> bool:
        return True

    @property
    def is_on(self) -> bool:
        return self.coordinator.last_update_success


async def async_setup_entry(
    hass: HomeAssistant,
    entry: ThorntonsConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    coordinator = entry.runtime_data
    types = sorted(coordinator.data.waste_types, key=list(WasteType).index)
    entities: list[BinarySensorEntity] = [LowBalanceSensor(coordinator), ConnectivitySensor(coordinator)]
    for offset in (0, 1):
        entities.append(CollectionOnDaySensor(coordinator, offset, None))
        entities.extend(CollectionOnDaySensor(coordinator, offset, t) for t in types)
    async_add_entities(entities)
