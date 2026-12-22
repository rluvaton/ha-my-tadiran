"""Tadiran AC climate platform."""
from __future__ import annotations

import asyncio
import logging
from typing import Any

from homeassistant.components.climate import (
    SWING_OFF,
    SWING_ON,
    ClimateEntity,
    ClimateEntityFeature,
    HVACMode,
)
from homeassistant.config_entries import ConfigEntry
from homeassistant.const import ATTR_TEMPERATURE, UnitOfTemperature
from homeassistant.core import HomeAssistant, callback
from homeassistant.exceptions import ServiceValidationError
from homeassistant.helpers.device_registry import DeviceInfo
from homeassistant.helpers.entity_platform import AddEntitiesCallback
from homeassistant.helpers.update_coordinator import CoordinatorEntity

from .const import (
    DOMAIN,
    FAN_TO_WIND,
    HVAC_TO_MODE,
    MODE_TO_HVAC,
    SWING_HORIZONTAL_KEY,
    SWING_VERTICAL_KEY,
    TEMP_MAX,
    TEMP_MIN,
    WIND_TO_FAN,
)
from .coordinator import TadiranCoordinator

_LOGGER = logging.getLogger(__name__)

# After a command, mask polled state that disagrees with what we just sent
# for this many *consecutive* polls. Anchored to poll boundaries (rather than
# wall-clock seconds) so transitions only happen when fresh data arrives,
# avoiding mid-window dead zones where the UI flips to a stale polled value.
# With the default 30s poll interval, 3 = up to ~90s of cloud-shadow lag.
_PENDING_MAX_DISAGREEMENTS = 3

# When the user changes multiple controls in HA in quick succession (e.g.
# temp + fan together), each fires a separate service call. Coalesce all
# changes that arrive within this window into a single PUT — the Tadiran
# cloud can lose one of two PUTs sent back-to-back, but accepts a single
# multi-item body atomically.
_BATCH_WINDOW_SECONDS = 0.2


async def async_setup_entry(
    hass: HomeAssistant, entry: ConfigEntry, async_add_entities: AddEntitiesCallback
) -> None:
    coordinator: TadiranCoordinator = hass.data[DOMAIN][entry.entry_id]
    async_add_entities(
        TadiranClimate(coordinator, device_id) for device_id in coordinator.data
    )


def _normalize_temp(value: Any) -> float | None:
    """Tadiran sometimes returns int Celsius, sometimes tenths-of-degree.
    Range -200..600 in the schema is tenths; observed live values are degrees.
    Treat |value|>60 as tenths."""
    if value is None:
        return None
    try:
        v = float(value)
    except (TypeError, ValueError):
        return None
    if abs(v) > 60:
        return v / 10
    return v


# HA 2026.x renamed the climate temperature members to native_* and deprecated
# the old names (removal in 2027.11). Use the new names when available, but
# keep the old ones on older HA so the hacs.json minimum version still works.
_HAS_NATIVE_TEMP = hasattr(ClimateEntity, "native_temperature_unit")

# Horizontal swing (swing_horizontal_mode / SWING_HORIZONTAL_MODE) landed in HA
# 2024.12. hacs.json still allows 2024.10, so resolve the feature bit once and
# OR in a no-op flag on older versions instead of advertising a control the
# running HA cannot render or validate.
_HAS_SWING_HORIZONTAL = hasattr(ClimateEntityFeature, "SWING_HORIZONTAL_MODE")
_SWING_HORIZONTAL_FEATURE = (
    ClimateEntityFeature.SWING_HORIZONTAL_MODE
    if _HAS_SWING_HORIZONTAL
    else ClimateEntityFeature(0)
)


class TadiranClimate(CoordinatorEntity[TadiranCoordinator], ClimateEntity):
    """A single Tadiran AC."""

    _attr_has_entity_name = True
    _attr_name = None
    if _HAS_NATIVE_TEMP:
        _attr_native_temperature_unit = UnitOfTemperature.CELSIUS
    else:
        _attr_temperature_unit = UnitOfTemperature.CELSIUS
    _attr_min_temp = TEMP_MIN
    _attr_max_temp = TEMP_MAX
    _attr_target_temperature_step = 1
    _attr_hvac_modes = [
        HVACMode.OFF,
        HVACMode.COOL,
        HVACMode.HEAT,
        HVACMode.DRY,
        HVACMode.FAN_ONLY,
        HVACMode.HEAT_COOL,
    ]
    _attr_fan_modes = list(WIND_TO_FAN.values())

    def __init__(self, coordinator: TadiranCoordinator, device_id: str) -> None:
        super().__init__(coordinator)
        self._device_id = device_id
        self._attr_unique_id = device_id
        # field name -> (commanded value, number of polls the cloud has
        # disagreed with us). Cleared when cloud agrees or count exceeds
        # _PENDING_MAX_DISAGREEMENTS.
        self._pending: dict[str, tuple[Any, int]] = {}
        # Debounce buffer: every caller within _BATCH_WINDOW_SECONDS adds its
        # updates here, then awaits the shared flush task so it sees the PUT
        # outcome (and any error) directly.
        self._batch_buffer: dict[str, Any] = {}
        self._batch_task: asyncio.Task | None = None
        self._batch_lock = asyncio.Lock()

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
    def _base_config(self) -> dict[str, Any]:
        """Configurations exactly as the cloud last reported them.

        Capability checks read this rather than `_config`: the optimistic
        overlay holds fields we just commanded and must not be able to invent a
        control the device does not report.
        """
        return self._device.get("configurations", {}) or {}

    @property
    def _config(self) -> dict[str, Any]:
        base = self._base_config
        if not self._pending:
            return base
        merged = dict(base)
        for key, (value, _count) in self._pending.items():
            merged[key] = value
        return merged

    @property
    def _vertical_swing_supported(self) -> bool:
        return SWING_VERTICAL_KEY in self._base_config

    @property
    def _horizontal_swing_supported(self) -> bool:
        return _HAS_SWING_HORIZONTAL and SWING_HORIZONTAL_KEY in self._base_config

    @property
    def available(self) -> bool:
        if not super().available or not self._device:
            return False
        return bool(self._config.get("online", True))

    @property
    def native_current_temperature(self) -> float | None:
        return _normalize_temp(self._config.get("temp_current"))

    @property
    def native_target_temperature(self) -> float | None:
        return _normalize_temp(self._config.get("temp_set"))

    if not _HAS_NATIVE_TEMP:
        current_temperature = native_current_temperature
        target_temperature = native_target_temperature

    @property
    def hvac_mode(self) -> HVACMode | None:
        if not self._config.get("power"):
            return HVACMode.OFF
        return MODE_TO_HVAC.get(self._config.get("mode", "").upper())

    @property
    def supported_features(self) -> ClimateEntityFeature:
        # Tadiran ACs don't let you set the target temperature when the mode
        # is AUTO (heat_cool) — the My Tadiran app hides the control there
        # too. Mirror that so the HA UI doesn't show a slider that would just
        # 400 against the API (or be silently ignored).
        features = (
            ClimateEntityFeature.FAN_MODE
            | ClimateEntityFeature.TURN_ON
            | ClimateEntityFeature.TURN_OFF
        )
        # Swing is advertised per device, not per integration: the cloud only
        # reports swing_ud / swing_lr on units with louver motors, so models
        # without them keep exactly the feature set they had before.
        if self._vertical_swing_supported:
            features |= ClimateEntityFeature.SWING_MODE
        if self._horizontal_swing_supported:
            features |= _SWING_HORIZONTAL_FEATURE
        if self.hvac_mode != HVACMode.HEAT_COOL:
            features |= ClimateEntityFeature.TARGET_TEMPERATURE
        return features

    @property
    def fan_mode(self) -> str | None:
        return WIND_TO_FAN.get(self._config.get("wind_speed", "").upper())

    # swing_ud / swing_lr are real JSON booleans in the devices response and
    # "true"/"false" strings in some shadow responses; the coordinator coerces
    # both (see _BOOL_FIELDS in coordinator.py), so _config holds a bool here.
    @property
    def swing_mode(self) -> str | None:
        if not self._vertical_swing_supported:
            return None
        return SWING_ON if self._config.get(SWING_VERTICAL_KEY) else SWING_OFF

    @property
    def swing_modes(self) -> list[str] | None:
        if not self._vertical_swing_supported:
            return None
        return [SWING_ON, SWING_OFF]

    @property
    def swing_horizontal_mode(self) -> str | None:
        if not self._horizontal_swing_supported:
            return None
        return SWING_ON if self._config.get(SWING_HORIZONTAL_KEY) else SWING_OFF

    @property
    def swing_horizontal_modes(self) -> list[str] | None:
        if not self._horizontal_swing_supported:
            return None
        return [SWING_ON, SWING_OFF]

    # ---- Commands ----

    async def _send(self, updates: dict[str, Any]) -> None:
        # The context tells apart a user action (user_id set) from an automation
        # (parent_id set) or a bridge such as HomeKit (usually neither).
        context = self._context
        _LOGGER.debug(
            "Command for %s: %s (context id=%s user_id=%s parent_id=%s)",
            self.entity_id,
            updates,
            context.id if context else None,
            context.user_id if context else None,
            context.parent_id if context else None,
        )
        # Add to the current batch and await the shared flush so any PUT
        # failure surfaces back to this service call.
        async with self._batch_lock:
            for key, value in updates.items():
                self._pending[key] = (value, 0)
                self._batch_buffer[key] = value
            if self._batch_task is None or self._batch_task.done():
                self._batch_task = self.hass.async_create_task(self._flush_batch())
            flush_task = self._batch_task
        self.async_write_ha_state()

        try:
            await flush_task
        except Exception as err:
            _LOGGER.debug("%s: command %s failed: %r", self.entity_id, updates, err)
            # The PUT failed — roll back the optimistic overlay for the fields
            # this call contributed, so HA stops claiming a change that didn't
            # land.
            for key in updates:
                self._pending.pop(key, None)
            self.async_write_ha_state()
            raise

    async def _flush_batch(self) -> None:
        await asyncio.sleep(_BATCH_WINDOW_SECONDS)
        async with self._batch_lock:
            to_send = self._batch_buffer
            self._batch_buffer = {}
            # Reset so any caller arriving after this point starts a fresh
            # batch (and isn't silently dropped into a buffer we already
            # flushed).
            self._batch_task = None
        if not to_send:
            return
        await self.coordinator.api.update_device_shadow(self._device_id, to_send)

    async def async_set_hvac_mode(self, hvac_mode: HVACMode) -> None:
        if hvac_mode == HVACMode.OFF:
            await self._send({"power": False})
            return
        mode_str = HVAC_TO_MODE.get(hvac_mode)
        if mode_str is None:
            return
        await self._send({"power": True, "mode": mode_str})

    async def async_set_temperature(self, **kwargs: Any) -> None:
        if self.hvac_mode == HVACMode.HEAT_COOL:
            raise ServiceValidationError(
                "Cannot set target temperature while in AUTO mode; "
                "switch to Cool, Heat, Dry, or Fan first."
            )
        temp = kwargs.get(ATTR_TEMPERATURE)
        if temp is None:
            return
        await self._send({"temp_set": int(round(float(temp)))})

    async def async_set_fan_mode(self, fan_mode: str) -> None:
        wind = FAN_TO_WIND.get(fan_mode)
        if wind is None:
            return
        await self._send({"wind_speed": wind})

    async def async_set_swing_mode(self, swing_mode: str) -> None:
        if not self._vertical_swing_supported:
            return
        await self._send({SWING_VERTICAL_KEY: swing_mode == SWING_ON})

    async def async_set_swing_horizontal_mode(self, swing_horizontal_mode: str) -> None:
        if not self._horizontal_swing_supported:
            return
        await self._send({SWING_HORIZONTAL_KEY: swing_horizontal_mode == SWING_ON})

    async def async_turn_on(self) -> None:
        await self._send({"power": True})

    async def async_turn_off(self) -> None:
        await self._send({"power": False})

    @callback
    def _handle_coordinator_update(self) -> None:
        # Drop pending overrides as the cloud agrees, or after enough
        # consecutive disagreeing polls to assume the command failed.
        if self._pending:
            base = self._base_config
            for key in list(self._pending):
                value, disagreements = self._pending[key]
                if base.get(key) == value:
                    del self._pending[key]
                elif disagreements >= _PENDING_MAX_DISAGREEMENTS:
                    _LOGGER.debug(
                        "%s: cloud never confirmed %s=%s, reverting to %s",
                        self.entity_id,
                        key,
                        value,
                        base.get(key),
                    )
                    del self._pending[key]
                else:
                    self._pending[key] = (value, disagreements + 1)
        _LOGGER.debug(
            "%s: showing mode=%s target=%s current=%s fan=%s "
            "swing_ud=%s swing_lr=%s (unconfirmed: %s)",
            self.entity_id,
            self.hvac_mode,
            self.native_target_temperature,
            self.native_current_temperature,
            self.fan_mode,
            self._config.get(SWING_VERTICAL_KEY),
            self._config.get(SWING_HORIZONTAL_KEY),
            self._pending,
        )
        self.async_write_ha_state()
