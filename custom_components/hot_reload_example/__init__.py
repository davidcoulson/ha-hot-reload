"""A minimal integration with hot reload: one sensor showing const.MESSAGE.

Edit MESSAGE in const.py, call hot_reload_example.reload_code, and the sensor shows the new
text without a restart.
"""

from __future__ import annotations

from homeassistant.config_entries import ConfigEntry
from homeassistant.const import Platform
from homeassistant.core import HomeAssistant

from . import hot_reload

PLATFORMS = [Platform.SENSOR]


async def async_setup_entry(hass: HomeAssistant, entry: ConfigEntry) -> bool:
    hot_reload.async_register(hass)
    await hass.config_entries.async_forward_entry_setups(entry, PLATFORMS)
    await hot_reload.async_setup_entry_done(hass)
    return True


async def async_unload_entry(hass: HomeAssistant, entry: ConfigEntry) -> bool:
    if ok := await hass.config_entries.async_unload_platforms(entry, PLATFORMS):
        hot_reload.unload_entry_done(hass, entry)
    return ok
