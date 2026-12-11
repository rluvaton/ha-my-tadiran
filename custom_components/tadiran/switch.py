"""Tadiran AC auxiliary feature switches."""
from __future__ import annotations

from typing import Any

from homeassistant.components.switch import SwitchEntity
from homeassistant.config_entries import ConfigEntry
from homeassistant.const import EntityCategory
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers.device_registry import DeviceInfo
from homeassistant.helpers.entity_platform import AddEntitiesCallback
from homeassistant.helpers.update_coordinator import CoordinatorEntity

from .coordinator import TadiranCoordinator
from .const import DOMAIN

_FEATURES = (
    ("mute", "Quiet mode", "mdi:volume-off"),
    ("turbo", "Turbo mode", "mdi:weather-windy"),
    ("light", "Display light", "mdi:led-on"),
)

_PENDING_MAX_DISAGREEMENTS = 3


async def async_setup_entry(
    hass: HomeAssistant,
    entry: ConfigEntry,
    async_add_entities: AddEntitiesCallback,
) -> None:
    """Set up auxiliary switches for each Tadiran AC."""
    coordinator: TadiranCoordinator = hass.data[DOMAIN][entry.entry_id]
    entities: list[TadiranFeatureSwitch] = []
    for device_id, device in coordinator.data.items():
        configurations = device.get("configurations", {}) or {}
        for key, name, icon in _FEATURES:
            if key in configurations:
                entities.append(
                    TadiranFeatureSwitch(coordinator, device_id, key, name, icon)
                )
    async_add_entities(entities)


def _coerce_bool(value: Any) -> bool:
    if isinstance(value, bool):
        return value
    if isinstance(value, str):
        return value.strip().lower() in {"true", "1", "yes"}
    return bool(value)


class TadiranFeatureSwitch(CoordinatorEntity[TadiranCoordinator], SwitchEntity):
    """A switch for one Tadiran auxiliary feature."""

    _attr_has_entity_name = True
    # Keep these device-configuration controls attached to the AC rather than
    # adding them as standalone tiles to Home Assistant's automatic dashboard.
    _attr_entity_category = EntityCategory.CONFIG

    def __init__(
        self,
        coordinator: TadiranCoordinator,
        device_id: str,
        feature_key: str,
        name: str,
        icon: str,
    ) -> None:
        super().__init__(coordinator)
        self._device_id = device_id
        self._feature_key = feature_key
        self._pending: bool | None = None
        self._pending_disagreements = 0
        self._attr_unique_id = f"{device_id}_{feature_key}"
        self._attr_translation_key = feature_key
        self._attr_icon = icon

        dev = self._device
        self._attr_device_info = DeviceInfo(
            identifiers={(DOMAIN, device_id)},
            name=dev.get("name") or "Tadiran AC",
            manufacturer="Tadiran",
            model=dev.get("description") or dev.get("model_id"),
        )

    @property
    def _device(self) -> dict[str, Any]:
        return self.coordinator.data.get(self._device_id, {})

    @property
    def _config(self) -> dict[str, Any]:
        return self._device.get("configurations", {}) or {}

    @property
    def available(self) -> bool:
        if not super().available or not self._device:
            return False
        return bool(self._config.get("online", True))

    @property
    def is_on(self) -> bool:
        if self._pending is not None:
            return self._pending
        return _coerce_bool(self._config.get(self._feature_key, False))

    async def _set_state(self, value: bool) -> None:
        self._pending = value
        self._pending_disagreements = 0
        self.async_write_ha_state()
        try:
            await self.coordinator.api.update_device_shadow(
                self._device_id, {self._feature_key: value}
            )
        except Exception:
            self._pending = None
            self.async_write_ha_state()
            raise

    async def async_turn_on(self, **kwargs: Any) -> None:
        await self._set_state(True)

    async def async_turn_off(self, **kwargs: Any) -> None:
        await self._set_state(False)

    @callback
    def _handle_coordinator_update(self) -> None:
        if self._pending is not None:
            reported = _coerce_bool(self._config.get(self._feature_key, False))
            if reported == self._pending:
                self._pending = None
                self._pending_disagreements = 0
            elif self._pending_disagreements >= _PENDING_MAX_DISAGREEMENTS:
                self._pending = None
                self._pending_disagreements = 0
            else:
                self._pending_disagreements += 1
        self.async_write_ha_state()
