"""Diagnostics support for Audio Control."""

from __future__ import annotations

from typing import Any

from homeassistant.components.diagnostics import async_redact_data
from homeassistant.config_entries import ConfigEntry
from homeassistant.const import CONF_HOST
from homeassistant.core import HomeAssistant

from .const import CONF_LOGIN_PASSWORD, CONF_LOGIN_USERNAME
from .rti_http import RtiHttpCoordinator
from .serial_manager import SerialManager

# Keys to redact from config entry data and options.
# `custom_profile` is included because a user-supplied profile may carry a
# `json.login` block, and device credentials must not appear in a diagnostics
# download that people routinely paste into public issue trackers.
TO_REDACT = {
    CONF_HOST,
    "port",
    "username",
    "password",
    CONF_LOGIN_USERNAME,
    CONF_LOGIN_PASSWORD,
    "custom_profile",
}


async def async_get_config_entry_diagnostics(
    hass: HomeAssistant, entry: ConfigEntry
) -> dict[str, Any]:
    """Return diagnostics for a config entry."""
    if isinstance(entry.runtime_data, RtiHttpCoordinator):
        coordinator = entry.runtime_data
        snapshot = coordinator.data
        return {
            "config_entry": async_redact_data(dict(entry.data), TO_REDACT),
            "connection": {"connected": coordinator.last_update_success},
            "zone_states": {
                str(index): {
                    "split_mono": zone.split,
                    "channels": [
                        {
                            "power": channel.state.power,
                            "source": channel.raw_source,
                            "volume": channel.state.volume,
                            "mute": channel.state.mute,
                            "max_volume": channel.max_volume,
                            "startup_volume": channel.startup_volume,
                        }
                        for channel in zone.channels
                    ],
                }
                for index, zone in (snapshot.zones.items() if snapshot else ())
            },
        }

    manager: SerialManager = entry.runtime_data

    zone_states = {}
    for zone_num, state in manager.zones.items():
        zone_states[str(zone_num)] = {
            "power": state.power,
            "source": state.source,
            "volume": state.volume,
            "mute": state.mute,
            "bass": state.bass,
            "treble": state.treble,
            "balance": state.balance,
            "group": state.group,
        }

    return {
        "config_entry": async_redact_data(dict(entry.data), TO_REDACT),
        # Options were previously dumped unredacted, which would have leaked any
        # credential override stored there.
        "options": async_redact_data(dict(entry.options), TO_REDACT),
        "connection": {
            "connected": manager.connected,
            "demo_mode": manager.demo_mode,
        },
        "device": {
            "profile_name": entry.title,
            "zones": manager.engine.num_zones,
            "sources": manager.engine.num_sources,
            "baud_rate": manager.engine.baud_rate,
            "volume_max": manager.engine.volume_max,
            "volume_inverted": manager.engine.volume_inverted,
            "features": manager.engine.features,
        },
        "zone_states": zone_states,
    }
