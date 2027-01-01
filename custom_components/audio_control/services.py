"""Service handlers for Audio Control integration.

All five services are registered unconditionally -- HA services are global, not
per-entry, and with several devices configured a registration-time gate would
have to be the union of every profile's capabilities anyway. Capability is
therefore checked per CALL, against both the profile's feature flag and the
presence of the underlying command:

- set_bass / set_treble: has_tone_controls AND bass_set / treble_set
- all_zones_off:         has_all_off       AND all_off
- group_mode_on/off:     has_group_mode    AND group_on / group_off

Checking the flag alone was not enough: ten of the 26 shipped profiles declare a
has_* flag with no matching command, so the call reached send_command, which
returned False and reported "command failed -- check device connection" for a
device that simply lacks the feature.
"""

from __future__ import annotations

import logging
import re
from typing import Any

from homeassistant.config_entries import ConfigEntryState
from homeassistant.core import HomeAssistant, ServiceCall
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers import config_validation as cv
from homeassistant.helpers import entity_registry as er

from ._schema import vol

try:
    # HA 2025.x moved target expansion out of helpers.service into
    # helpers.target. Importing only from helpers.service made the WHOLE
    # integration fail to load on 2026.8.1 with "cannot import name
    # async_extract_referenced_entity_ids" -- every entity went unavailable.
    from homeassistant.helpers.target import async_extract_referenced_entity_ids
except ImportError:  # pragma: no cover - depends on HA version
    from homeassistant.helpers.service import (  # type: ignore[attr-defined,no-redef]
        async_extract_referenced_entity_ids,
    )

try:
    # HA 2026.x takes a TargetSelection rather than the ServiceCall itself.
    # Passing the call raised "'ServiceCall' object has no attribute
    # 'has_any_target'", so set_bass / set_treble failed on every invocation.
    # HA core builds it the same way: TargetSelection(service_call.data).
    from homeassistant.helpers.target import TargetSelection
except ImportError:  # pragma: no cover - depends on HA version
    try:
        # HA 2025.8 .. 2025.12: the same class under its first name.
        from homeassistant.helpers.target import (  # type: ignore[attr-defined,no-redef]
            TargetSelectorData as TargetSelection,
        )
    except ImportError:  # HA before 2025.8 accepts the call directly
        TargetSelection = None  # type: ignore[assignment,misc]

from .const import DOMAIN
from .serial_manager import SerialManager

_LOGGER = logging.getLogger(__name__)

# Human-readable names for the profile feature flags used by global services.
# The flag name itself reached the user verbatim -- "This device does not support
# has_all_off." -- while the per-entity handlers already passed prose such as
# "tone controls".
_FEATURE_LABELS = {
    "has_all_off": "turning all zones off",
    "has_group_mode": "group mode",
    "has_tone_controls": "tone controls",
}

# Tone levels the devices accept, per the profiles' own step tables.
_TONE_LEVEL = vol.All(vol.Coerce(int), vol.Range(min=-12, max=12))
# Levels for profiles that do not declare `tone: levels:` -- the even -8..+8
# steps every profile accepted before per-profile levels existed. Profiles with
# finer (Monoprice/Xantech: every step -7..+7) or wider (AMC XOir: -12..+12)
# ranges declare their own.
DEFAULT_TONE_LEVELS: tuple[int, ...] = (-8, -6, -4, -2, 0, 2, 4, 6, 8)

# Service schemas. `cv.TARGET_SERVICE_FIELDS` admits area_id / device_id /
# floor_id / label_id alongside entity_id: services.yaml advertises
# `target: entity:`, so the Actions UI renders all of those pickers, but a closed
# schema rejected every one with "extra keys not allowed". Picking an area -- the
# natural way to target "Kitchen" -- simply failed, as did `entity_id: all`.
# Annotated explicitly: mypy --strict cannot infer the key type through a `**`
# spread of TARGET_SERVICE_FIELDS, whose keys are vol.Marker objects.
_TONE_SCHEMA_DICT: dict[Any, Any] = {
    **cv.TARGET_SERVICE_FIELDS,
    vol.Required("level"): _TONE_LEVEL,
}

SERVICE_SET_BASS_SCHEMA = vol.Schema(_TONE_SCHEMA_DICT)
SERVICE_SET_TREBLE_SCHEMA = vol.Schema(_TONE_SCHEMA_DICT)

SERVICE_GROUP_MODE_ON_SCHEMA = vol.Schema(
    {
        vol.Required("source"): vol.All(vol.Coerce(int), vol.Range(min=1, max=16)),
    }
)


# A zone entity's unique id ends in _zone_<N> -- and nothing after it.
_ZONE_UID = re.compile(r"_zone_(\d+)$")


def _get_manager_and_zone(
    hass: HomeAssistant, entity_id: str
) -> tuple[SerialManager | None, int | None]:
    """Resolve entity_id to its SerialManager and zone number."""
    registry = er.async_get(hass)
    entry = registry.async_get(entity_id)
    if not entry or not entry.unique_id or not entry.config_entry_id:
        return None, None

    # unique_id format: ac_{entry_id}_zone_{N}. Strict: the combined
    # "<zone> player" (..._zone_{N}_player, 2.1.0) is not a zone.
    match = _ZONE_UID.search(entry.unique_id)
    if match is None:
        return None, None
    zone_num = int(match.group(1))

    # Get manager from config entry runtime_data
    config_entry = hass.config_entries.async_get_entry(entry.config_entry_id)
    if config_entry and hasattr(config_entry, "runtime_data"):
        manager = config_entry.runtime_data
        if isinstance(manager, SerialManager):
            return manager, zone_num

    return None, None


def _resolve_targets(hass: HomeAssistant, call: ServiceCall) -> list[str]:
    """Expand a service call's target into audio_control media_player entity ids.

    services.yaml advertises `target: entity:`, so the Actions UI renders area,
    device, floor and label pickers in addition to the entity picker. The
    handlers previously read `call.data["entity_id"]` directly, which meant every
    other picker -- and `entity_id: all` -- failed with "extra keys not allowed".

    async_extract_referenced_entity_ids does the expansion HA does for entity
    platform services, including `all`. The result is filtered to this
    integration's own media_player entities so that targeting a whole area
    containing unrelated players does not produce spurious not_valid_zone errors.
    """
    if call.data.get("entity_id") in ("all", ["all"]):
        # HA's helper drops `all` instead of expanding it.
        return sorted(
            e.entity_id
            for entry in hass.config_entries.async_entries(DOMAIN)
            for e in er.async_entries_for_config_entry(
                er.async_get(hass), entry.entry_id
            )
            if e.domain == "media_player"
            and e.disabled_by is None
            and _ZONE_UID.search(e.unique_id)
        )
    if TargetSelection is not None:
        referenced = async_extract_referenced_entity_ids(
            hass, TargetSelection(call.data), expand_group=True
        )
    else:  # pragma: no cover - HA before 2026.x takes the call itself
        referenced = async_extract_referenced_entity_ids(
            hass,
            call,  # type: ignore[arg-type]
            expand_group=True,
        )
    candidates = referenced.referenced | referenced.indirectly_referenced
    registry = er.async_get(hass)
    ours = []
    for entity_id in candidates:
        entry = registry.async_get(entity_id)
        if (
            entry
            and entry.platform == DOMAIN
            and entry.domain == "media_player"
            and entry.unique_id
            and _ZONE_UID.search(entry.unique_id)
        ):
            # Zones only: an area or `all` target also reaches the combined
            # "<zone> player" (2.1.0), which is not a zone and would fail with
            # not_valid_zone after the real zones were commanded.
            ours.append(entity_id)
    # An explicit entity target that is not ours must still reach the handler, so
    # it can raise not_valid_zone rather than being silently dropped.
    if not ours:
        return sorted(referenced.referenced)
    return sorted(ours)


def _get_all_managers(hass: HomeAssistant) -> list[SerialManager]:
    """All loaded SerialManagers, for global (device-wide) commands.

    Global services carry no target, so with multiple amplifiers configured we
    apply the command to every one rather than an arbitrary first entry -- which
    previously silenced only whichever device HA enumerated first, unstably
    across restarts.
    """
    managers: list[SerialManager] = []
    for entry in hass.config_entries.async_entries(DOMAIN):
        manager = getattr(entry, "runtime_data", None)
        if isinstance(manager, SerialManager):
            managers.append(manager)
    return managers


async def async_setup_services(hass: HomeAssistant) -> None:
    """Register services for Audio Control.

    Guards against double-registration on reload.
    """
    if hass.services.has_service(DOMAIN, "set_bass"):
        return

    async def _handle_tone(call: ServiceCall, command: str, service: str) -> None:
        """Send bass_set / treble_set to every targeted zone.

        Mirrors _broadcast: every valid zone is commanded before anything is
        reported, then ONE error is raised. Raising from inside the loop left an
        area target half-applied -- zones before the failing one changed, the
        rest untouched -- with an error that named only one zone.
        """
        level = int(call.data["level"])
        entity_ids = _resolve_targets(hass, call)
        if not entity_ids:
            # An area/label/device with no Audio Control zones used to "succeed"
            # silently, doing nothing.
            raise HomeAssistantError(
                translation_domain=DOMAIN,
                translation_key="no_target_zones",
            )

        problems: list[HomeAssistantError] = []
        capable = 0
        for entity_id in entity_ids:
            manager, zone_num = _get_manager_and_zone(hass, entity_id)
            if not manager or zone_num is None:
                problems.append(
                    HomeAssistantError(
                        translation_domain=DOMAIN,
                        translation_key="not_valid_zone",
                        translation_placeholders={"entity_id": entity_id},
                    )
                )
                continue
            engine = manager.engine
            # Both the flag AND the command must be present. Ten of the 26
            # profiles declare has_tone_controls / has_group_mode / has_balance
            # without the matching command, so a flag-only gate let the call
            # through to send_command, which returned False and surfaced
            # "command failed -- check device connection" for a device that
            # simply has no tone control. In a mixed area such devices are
            # skipped; it is an error only if NO target supports tone.
            if not (
                engine.features.get("has_tone_controls") and engine.has_command(command)
            ):
                continue
            capable += 1
            # A level the device can never accept (AMC: no +/-2) is rejected
            # here rather than sent, so the user gets the valid list instead of
            # "check the device connection".
            allowed = engine.tone_levels or DEFAULT_TONE_LEVELS
            if level not in allowed:
                problems.append(
                    HomeAssistantError(
                        translation_domain=DOMAIN,
                        translation_key="unsupported_tone_level",
                        translation_placeholders={
                            "level": f"{level:+d}" if level else "0",
                            "allowed": ", ".join(
                                f"{v:+d}" if v else "0" for v in allowed
                            ),
                        },
                    )
                )
                continue
            # Devices that refuse tone on an OFF zone (verified on the AMC X86i,
            # which answers "?") get a clear error instead of a failed send.
            zone_state = manager.zones.get(zone_num)
            # Only once power is actually KNOWN: before the first status poll the
            # default power=False is a placeholder, and refusing then rejected
            # tone on zones that were really on (the device would answer "?"
            # for a truly off zone anyway).
            if (
                engine.tone_requires_power
                and zone_state
                and zone_state.power_known
                and not zone_state.power
            ):
                problems.append(
                    HomeAssistantError(
                        translation_domain=DOMAIN,
                        translation_key="zone_off_tone",
                        translation_placeholders={"zone": str(zone_num)},
                    )
                )
                continue
            # Pass the signed level through; the protocol engine encodes it for
            # the profile's template style (sign+magnitude, :+d, or offset).
            if not await manager.async_send_command(
                command, zone=zone_num, level=level
            ):
                problems.append(
                    HomeAssistantError(
                        translation_domain=DOMAIN,
                        translation_key="command_failed",
                        translation_placeholders={
                            "command": service,
                            "zone": str(zone_num),
                        },
                    )
                )

        if capable == 0 and not any(
            p.translation_key == "not_valid_zone" for p in problems
        ):
            raise HomeAssistantError(
                translation_domain=DOMAIN,
                translation_key="feature_unsupported",
                translation_placeholders={"feature": "tone controls"},
            )
        if problems:
            # Every valid zone has already been commanded; report the first
            # problem (the others are logged so none is lost).
            for extra in problems[1:]:
                _LOGGER.warning("%s also failed: %s", service, extra.translation_key)
            raise problems[0]

    async def handle_set_bass(call: ServiceCall) -> None:
        """Handle set_bass service."""
        await _handle_tone(call, "bass_set", "set_bass")

    async def handle_set_treble(call: ServiceCall) -> None:
        """Handle set_treble service."""
        await _handle_tone(call, "treble_set", "set_treble")

    async def _broadcast(command: str, feature: str, **kwargs: object) -> None:
        """Send a global command to every loaded device that supports it."""
        managers = _get_all_managers(hass)
        if not managers:
            raise HomeAssistantError(
                translation_domain=DOMAIN,
                translation_key="integration_unavailable",
            )
        # Only devices whose profile advertises the feature AND defines the
        # command. Filtering on the flag alone did not achieve what the comment
        # claimed: RTI AD-810 and Russound RNET both set has_group_mode without
        # group_on/group_off, so they passed the filter and then produced exactly
        # the misleading "command failed" this was meant to avoid.
        capable = [
            m
            for m in managers
            if m.engine.features.get(feature) and m.engine.has_command(command)
        ]
        if not capable:
            raise HomeAssistantError(
                translation_domain=DOMAIN,
                translation_key="feature_unsupported",
                translation_placeholders={
                    "feature": _FEATURE_LABELS.get(feature, feature)
                },
            )
        # Command every capable device before reporting, then raise once. Raising
        # from inside the loop meant a failure on the first amplifier left the
        # rest untouched -- "all zones off" could leave half the house playing
        # while naming only one device in the error.
        failed = [
            manager
            for manager in capable
            if not await manager.async_send_command(command, **kwargs)
        ]
        if failed:
            raise HomeAssistantError(
                translation_domain=DOMAIN,
                translation_key="command_failed",
                translation_placeholders={
                    "command": command,
                    "zone": f"all ({len(failed)} of {len(capable)} devices)",
                },
            )

    async def handle_all_zones_off(_call: ServiceCall) -> None:
        """Handle all_zones_off service (all devices with all-off support)."""
        await _broadcast("all_off", "has_all_off")

    async def handle_group_mode_on(call: ServiceCall) -> None:
        """Handle group_mode_on service (all devices with group support)."""
        source = int(call.data["source"])
        inputs = max(
            (
                m.engine.num_sources
                for m in _get_all_managers(hass)
                if m.engine.has_command("group_on")
            ),
            default=source,
        )
        if source > inputs:
            raise HomeAssistantError(
                translation_domain=DOMAIN,
                translation_key="unknown_source",
                translation_placeholders={
                    "source": str(source),
                    "available": f"1-{inputs}",
                },
            )
        await _broadcast("group_on", "has_group_mode", source=source)

    async def handle_group_mode_off(_call: ServiceCall) -> None:
        """Handle group_mode_off service (all devices with group support)."""
        await _broadcast("group_off", "has_group_mode")

    hass.services.async_register(
        DOMAIN, "set_bass", handle_set_bass, schema=SERVICE_SET_BASS_SCHEMA
    )
    hass.services.async_register(
        DOMAIN, "set_treble", handle_set_treble, schema=SERVICE_SET_TREBLE_SCHEMA
    )
    hass.services.async_register(DOMAIN, "all_zones_off", handle_all_zones_off)
    hass.services.async_register(
        DOMAIN,
        "group_mode_on",
        handle_group_mode_on,
        schema=SERVICE_GROUP_MODE_ON_SCHEMA,
    )
    hass.services.async_register(DOMAIN, "group_mode_off", handle_group_mode_off)


_SERVICES = (
    "set_bass",
    "set_treble",
    "all_zones_off",
    "group_mode_on",
    "group_mode_off",
)


async def async_unload_services(hass: HomeAssistant) -> None:
    """Unload services when the last loaded entry is unloaded.

    The entry being unloaded is still listed (not LOADED any more), so count
    loaded ones; counting all entries meant the services were never removed.
    """
    if not any(
        entry.state is ConfigEntryState.LOADED
        for entry in hass.config_entries.async_entries(DOMAIN)
    ):
        for service in _SERVICES:
            hass.services.async_remove(DOMAIN, service)
