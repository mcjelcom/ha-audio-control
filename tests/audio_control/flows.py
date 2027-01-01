"""Helpers that walk the setup and Configure pages the way a person does.

One place to change when a page is added or renamed.
"""

from __future__ import annotations

from typing import Any

from homeassistant.core import HomeAssistant
from homeassistant.data_entry_flow import FlowResultType


async def finish_names(
    hass: HomeAssistant, result: Any, names: dict[str, str] | None = None
) -> Any:
    """Submit the last setup page ("Name your rooms and inputs")."""
    assert result["type"] is FlowResultType.FORM, result
    assert result["step_id"] == "names", result
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], user_input=names or {}
    )
    await hass.async_block_till_done()
    return result


async def open_page(hass: HomeAssistant, entry: Any, page: str) -> Any:
    """Press Configure and pick a menu item."""
    result = await hass.config_entries.options.async_init(entry.entry_id)
    assert result["type"] is FlowResultType.MENU, result
    assert page in result["menu_options"], result
    return await hass.config_entries.options.async_configure(
        result["flow_id"], {"next_step_id": page}
    )


async def submit_page(
    hass: HomeAssistant, entry: Any, page: str, user_input: dict[str, Any]
) -> Any:
    """Open a Configure page and submit it."""
    result = await open_page(hass, entry, page)
    return await hass.config_entries.options.async_configure(
        result["flow_id"], user_input
    )


async def open_streamer(hass: HomeAssistant, entry: Any, zone: int) -> Any:
    """Open one room's linked-streamer page."""
    result = await open_page(hass, entry, "streamers")
    if result["step_id"] == "streamers":
        result = await hass.config_entries.options.async_configure(
            result["flow_id"], {"zone": str(zone)}
        )
    assert result["step_id"] == "streamer", result
    return result


async def link_streamer(
    hass: HomeAssistant, entry: Any, zone: int, user_input: dict[str, Any]
) -> Any:
    """Submit one room's linked-streamer page."""
    result = await open_streamer(hass, entry, zone)
    return await hass.config_entries.options.async_configure(
        result["flow_id"], user_input
    )
