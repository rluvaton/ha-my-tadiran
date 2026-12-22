"""Constants for the Tadiran AC integration."""
from __future__ import annotations

from homeassistant.components.climate import (
    FAN_AUTO,
    FAN_HIGH,
    FAN_LOW,
    FAN_MEDIUM,
    HVACMode,
)

DOMAIN = "tadiran"

COGNITO_URL = "https://cognito-idp.eu-west-1.amazonaws.com/"
COGNITO_CLIENT_ID = "312eed498hlvku8pdup0lvfpir"

TADIRAN_BASE_URL = "https://api.tadiran-iot.co.il"

ORG_ID_IL = "tenant-f365f952-9143-4004-95b6-5042aed5b7cd"
ORG_ID_EU = "tenant-a978a082-5052-47ff-baa3-9514a14699cd"

CONF_PHONE = "phone"
CONF_REFRESH_TOKEN = "refresh_token"
CONF_ORG_ID = "org_id"
CONF_SESSION = "session"

DEFAULT_SCAN_INTERVAL_SECONDS = 30

# Tadiran mode string <-> HA HVACMode
MODE_TO_HVAC: dict[str, HVACMode] = {
    "COOL": HVACMode.COOL,
    "HEAT": HVACMode.HEAT,
    "DRY": HVACMode.DRY,
    "FAN": HVACMode.FAN_ONLY,
    "AUTO": HVACMode.HEAT_COOL,
}
HVAC_TO_MODE: dict[HVACMode, str] = {v: k for k, v in MODE_TO_HVAC.items()}

# Tadiran wind_speed <-> HA fan mode
WIND_TO_FAN: dict[str, str] = {
    "LOW": FAN_LOW,
    "MEDIUM": FAN_MEDIUM,
    "HIGH": FAN_HIGH,
    "AUTO": FAN_AUTO,
}
FAN_TO_WIND: dict[str, str] = {v: k for k, v in WIND_TO_FAN.items()}

# Shadow field names for the louver swing motors. The cloud reports these keys
# only for devices that actually have the hardware, so their presence in a
# device's `configurations` is the capability check. See the README note about
# models where they are phantoms.
SWING_VERTICAL_KEY = "swing_ud"
SWING_HORIZONTAL_KEY = "swing_lr"

TEMP_MIN = 16
TEMP_MAX = 30

# AC model_ids the integration has been verified against. Any device whose
# model_id is not in this set still loads, but we fire a persistent notification
# in HA asking the user to report it so the whitelist can be extended.
# Open a PR to add new entries.
KNOWN_TESTED_MODELS: frozenset[str] = frozenset(
    {
        "hyfpizc9xabvyyl3",  # Ducted inverter
        "tadiran-slim-inv-g",  # Ducted slim (#3)
        "alpha-pro-inv-ng",  # Alpha Pro Inverter 140NG / 180NG (#2)
        "supreme-inv-ng-airow",  # Supreme Inverter 370NG (#1)
    }
)
