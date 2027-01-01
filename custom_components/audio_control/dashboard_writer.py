"""Write the Audio Control dashboard from the live entity registry.

Why this lives in the integration rather than a boot script:

A script outside Home Assistant can only read `.storage/`, which HA
flushes on a timer (`SAVE_DELAY` 10s while running, `SAVE_DELAY_LONG` 180s
during startup). A boot script therefore reads a stale snapshot from the
*previous* session and cannot see zones added since. Reading the in-memory
registry here removes that race entirely -- the entities exist by the time this
runs, so the file is correct on first write.

Scope guard: this only ever writes `dashboards/audio_control.yaml`, only when
that file already exists (i.e. the deployment provisioned it) and still carries
our generated/starter header. It never creates a dashboard on an install that
did not ask for one, which keeps HACS installs untouched by default.
"""

from __future__ import annotations

import logging
from pathlib import Path
from typing import TYPE_CHECKING, Any

import yaml
from homeassistant.const import Platform
from homeassistant.helpers import entity_registry as er

from .const import CONF_NUM_SOURCES, CONF_SOURCE_NAMES, CONF_ZONE_NAMES, DOMAIN

if TYPE_CHECKING:
    from homeassistant.config_entries import ConfigEntry
    from homeassistant.core import HomeAssistant

_LOGGER = logging.getLogger(__name__)

DASHBOARD_RELPATH = "dashboards/audio_control.yaml"

# Written into every file we generate. Its presence is how we know a file is
# ours to overwrite -- a user who takes ownership just deletes this line.
MANAGED_MARKER = "# audio_control:managed"

_HEADER = f"""{MANAGED_MARKER}
# Generated from the live entity registry. Rewritten whenever the integration
# reloads, so edits here are lost -- remove the line above to take ownership,
# or copy this into a dashboard of your own.
"""

# Zone number is the trailing integer of the unique_id: ac_{entry_id}_zone_{n}
_ZONE_SUFFIX = "_zone_"


def _zone_number(unique_id: str) -> int | None:
    """Extract the trailing zone number from a unique_id."""
    _, sep, tail = unique_id.rpartition(_ZONE_SUFFIX)
    if not sep or not tail.isdigit():
        return None
    return int(tail)


def _collect_zones(hass: HomeAssistant, entry_id: str) -> list[tuple[int, str]]:
    """Return sorted [(zone_number, entity_id)] from the live registry."""
    registry = er.async_get(hass)
    zones: list[tuple[int, str]] = []

    for entity in er.async_entries_for_config_entry(registry, entry_id):
        if entity.domain != Platform.MEDIA_PLAYER:
            continue
        if entity.disabled_by is not None:
            continue
        zone = _zone_number(entity.unique_id)
        if zone is not None:
            zones.append((zone, entity.entity_id))

    return sorted(zones)


def _zone_label(entry: ConfigEntry, zone: int) -> str:
    """Human label for a zone, honouring names set in integration options."""
    names = entry.options.get(CONF_ZONE_NAMES) or {}
    label = names.get(str(zone)) or names.get(zone)
    return str(label) if label else f"Zone {zone}"


def _entry_features(entry: ConfigEntry) -> dict[str, bool]:
    """Profile feature flags for this entry, or {} if the engine is unavailable.

    Written defensively because the dashboard is best-effort: async_write_dashboard
    promises never to raise, so an entry without a live manager must degrade
    rather than break setup.
    """
    engine = getattr(getattr(entry, "runtime_data", None), "engine", None)
    features = getattr(engine, "features", None)
    return features if isinstance(features, dict) else {}


def _button(name: str, icon: str, service: str, **data: Any) -> dict[str, Any]:
    action: dict[str, Any] = {
        "action": "perform-action",
        "perform_action": f"{DOMAIN}.{service}",
    }
    if data:
        action["data"] = data
    return {
        "type": "button",
        "name": name,
        "icon": icon,
        "icon_height": "32px",
        "grid_options": {"columns": 4, "rows": 2},
        "tap_action": action,
    }


def _source_label(entry: ConfigEntry, source: int) -> str:
    names = entry.options.get(CONF_SOURCE_NAMES) or {}
    return str(names.get(str(source)) or names.get(source) or f"Source {source}")


def _global_buttons(entries: list[ConfigEntry]) -> list[dict[str, Any]]:
    """Whole-house buttons, for the features these devices actually have.

    An unavailable engine (no features known) shows them all. Group and Ungroup
    are separate buttons: ungrouping used to hide behind a long press.
    """

    def supporting(feature: str, command: str) -> list[ConfigEntry]:
        # The flag alone is not enough: some profiles set it without a command.
        return [
            e
            for e in entries
            if not (f := _entry_features(e))
            or (f.get(feature) and e.runtime_data.engine.has_command(command))
        ]

    buttons: list[dict[str, Any]] = []
    if supporting("has_all_off", "all_off"):
        buttons.append(_button("All off", "mdi:power", "all_zones_off"))
    if groups := supporting("has_group_mode", "group_on"):
        # Group mode plays one input everywhere; say which.
        label = f"{_source_label(groups[0], 1)} everywhere"
        buttons.append(
            _button(label, "mdi:speaker-multiple", "group_mode_on", source=1)
        )
        buttons.append(_button("Ungroup", "mdi:speaker", "group_mode_off"))
    return buttons


def _zone_card(entry: ConfigEntry, zone: int, entity_id: str) -> dict[str, Any]:
    """A tile with volume and input on the card itself.

    The media-control card used before offered only a power button for an
    amplifier zone; volume and input were two taps away in the details dialog.
    """
    engine = getattr(getattr(entry, "runtime_data", None), "engine", None)
    features: list[dict[str, Any]] = []
    if engine is None or engine.volume_max != engine.volume_min:
        features.append({"type": "media-player-volume-slider"})
    elif engine.has_command("volume_up"):
        features.append({"type": "media-player-volume-buttons"})
    if int(entry.data.get(CONF_NUM_SOURCES, 6)) > 1:
        features.append({"type": "media-player-source"})
    if _entry_features(entry).get("has_transport"):
        features.append({"type": "media-player-playback"})
    return {
        "type": "tile",
        "entity": entity_id,
        "name": _zone_label(entry, zone),
        "icon": "mdi:speaker",
        "icon_tap_action": {"action": "toggle"},
        "features": features,
        "grid_options": {"columns": 12},
    }


def build_config(
    devices: list[tuple[ConfigEntry, list[tuple[int, str]]]],
) -> dict[str, Any]:
    """Build the Lovelace config for every amplifier's zones."""
    sections: list[dict[str, Any]] = []

    def add_section(cards: list[dict[str, Any]]) -> None:
        sections.append({"type": "grid", "column_span": 3, "cards": cards})

    if sum(len(zones) for _, zones in devices) > 1 and (
        buttons := _global_buttons([entry for entry, _ in devices])
    ):
        add_section(buttons)
    for entry, zones in devices:
        cards = [_zone_card(entry, zone, entity_id) for zone, entity_id in zones]
        if len(devices) > 1:
            cards.insert(0, {"type": "heading", "heading": entry.title})
        add_section(cards)

    return {
        "title": "Audio Control",
        "views": [
            {
                "title": "Rooms",
                "path": "zones",
                "icon": "mdi:speaker-multiple",
                # Masonry fills the shortest column first, which shuffled the
                # rooms. This type takes `sections:`, not `cards:`; HA does not
                # check YAML dashboards, so a mismatch fails only in the browser.
                "type": "sections",
                "max_columns": 3,
                "sections": sections,
            }
        ],
    }


def _write_starter(path: Path) -> None:
    """Put back the "Add your amplifier" page (blocking)."""
    starter = Path(__file__).with_name("dashboard.yaml")
    path.write_text(starter.read_text(encoding="utf-8"), encoding="utf-8")


def _write(path: Path, body: str) -> None:
    """Write the dashboard file (blocking; call from the executor)."""
    path.write_text(_HEADER + body, encoding="utf-8")


def _should_write(path: Path) -> bool:
    """Whether we may overwrite this file.

    Only if it exists and is still marked as managed. A missing file means the
    deployment never provisioned a dashboard (e.g. a plain HACS install), and a
    missing marker means the user has taken ownership.
    """
    if not path.exists():
        return False
    try:
        head = path.read_text(encoding="utf-8")[:512]
    except OSError:
        return False
    return MANAGED_MARKER in head


async def async_write_dashboard(hass: HomeAssistant) -> None:
    """Regenerate the dashboard file if we own it.

    Never raises: a dashboard is a convenience, and failing to write one must
    not prevent the integration from setting up.
    """
    path = Path(hass.config.path(DASHBOARD_RELPATH))

    if not await hass.async_add_executor_job(_should_write, path):
        _LOGGER.debug(
            "Not writing %s: absent or no longer marked managed", DASHBOARD_RELPATH
        )
        return

    # Every amplifier shares this one file, so write all of them: each entry used
    # to write only its own zones and the last one to load hid the others.
    entries = hass.config_entries.async_entries(DOMAIN)
    devices = [
        (e, zones)
        for e in sorted(entries, key=lambda e: str(e.title))
        if (zones := _collect_zones(hass, e.entry_id))
    ]
    if entries and not devices:
        _LOGGER.debug("No zone entities registered yet; leaving dashboard as-is")
        return

    try:
        if devices:
            body = yaml.safe_dump(
                build_config(devices), sort_keys=False, allow_unicode=True
            )
            await hass.async_add_executor_job(_write, path, body)
        else:
            await hass.async_add_executor_job(_write_starter, path)
    except OSError as err:
        _LOGGER.warning("Could not write %s: %s", DASHBOARD_RELPATH, err)
        return

    _LOGGER.info("Wrote %s for %d device(s)", DASHBOARD_RELPATH, len(devices))
