"""Read-only RTI readings from the shared HTTP snapshot."""

from __future__ import annotations

from dataclasses import dataclass

from homeassistant.components.sensor import SensorEntity, SensorEntityDescription
from homeassistant.const import PERCENTAGE, EntityCategory, UnitOfTime
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers.entity_platform import AddEntitiesCallback

from . import AudioControlConfigEntry
from .rs232_protocol.rti_http_engine import HttpSnapshot
from .rti_http import (
    RtiHttpCoordinator,
    RtiHttpOutputEntity,
    async_discover_http_outputs,
    output_positions,
)

PARALLEL_UPDATES = 0


@dataclass(frozen=True, kw_only=True)
class RtiSensorDescription(SensorEntityDescription):
    labels: tuple[str, ...] = ()


_DESCRIPTIONS = (
    RtiSensorDescription(
        key="volume", name="Volume", native_unit_of_measurement=PERCENTAGE
    ),
    RtiSensorDescription(
        key="max_volume", name="Maximum volume", native_unit_of_measurement=PERCENTAGE
    ),
    RtiSensorDescription(
        key="startup_volume",
        name="Startup volume",
        native_unit_of_measurement=PERCENTAGE,
    ),
    RtiSensorDescription(key="source", name="Primary source"),
    RtiSensorDescription(key="dsp_preset", name="DSP preset"),
    RtiSensorDescription(
        key="doorbell_source",
        name="Secondary source",
        entity_registry_enabled_default=False,
    ),
    RtiSensorDescription(
        key="doorbell_sw",
        name="Secondary source enabled",
        labels=("Disabled", "Enabled"),
        entity_registry_enabled_default=False,
    ),
    RtiSensorDescription(
        key="doorbell_mode",
        name="Secondary source mode",
        labels=("Priority", "Mix", "Auto-ducking"),
        entity_registry_enabled_default=False,
    ),
    RtiSensorDescription(
        key="mix_volume",
        name="Mix level",
        native_unit_of_measurement="dB",
        entity_registry_enabled_default=False,
    ),
    RtiSensorDescription(
        key="not_disturb",
        name="Do not disturb",
        labels=("Off", "On"),
        entity_registry_enabled_default=False,
    ),
    RtiSensorDescription(
        key="delay_ms",
        name="Audio delay",
        native_unit_of_measurement=UnitOfTime.MILLISECONDS,
        entity_registry_enabled_default=False,
    ),
    RtiSensorDescription(
        key="mono_stereo",
        name="Output mode",
        labels=("Stereo", "Mono"),
        entity_registry_enabled_default=False,
    ),
    RtiSensorDescription(
        key="bridge_mode",
        name="Bridge mode",
        labels=("Disabled", "Enabled"),
        entity_registry_enabled_default=False,
    ),
    RtiSensorDescription(
        key="test_tone",
        name="Test tone",
        labels=("White noise", "Pink noise", "Gray noise"),
        entity_registry_enabled_default=False,
    ),
    RtiSensorDescription(
        key="test_tone_status",
        name="Test tone status",
        labels=("Off", "On"),
        entity_registry_enabled_default=False,
        entity_category=EntityCategory.DIAGNOSTIC,
    ),
)


def _secondary_source(snapshot: HttpSnapshot, value: float) -> str | int | float:
    if value == 100:
        return "None"
    if value in (0, 1, 2):
        return ("Doorbell 1", "Doorbell 2", "Doorbell 1 & 2")[int(value)]
    return snapshot.sources.get(int(value - 3), f"Unknown ({value})")


class RtiHttpSensor(RtiHttpOutputEntity, SensorEntity):
    """Read one piece of RTI status without generating amplifier requests."""

    entity_description: RtiSensorDescription

    def __init__(
        self,
        coordinator: RtiHttpCoordinator,
        index: int,
        channel: int | None,
        description: RtiSensorDescription,
    ) -> None:
        super().__init__(coordinator, index, channel)
        self.entity_description = description
        self._attr_unique_id = (
            f"ac_{coordinator.entry_id}_{self.output_key}_{description.key}"
        )
        self._attr_suggested_object_id = f"rti_{self.output_key}_{description.key}"

    @property
    def name(self) -> str:
        return f"{self._output_name} {self.entity_description.name}"

    @property
    def available(self) -> bool:
        return super().available and self.native_value is not None

    @property
    def native_value(self) -> str | int | float | None:
        if (reading := self._reading) is None:
            return None
        key = self.entity_description.key
        snapshot = self.coordinator.data
        if key == "volume":
            return reading.state.volume
        if key == "max_volume":
            return reading.max_volume
        if key == "startup_volume":
            return reading.startup_volume
        if key == "source":
            raw = reading.raw_source
            return snapshot.source_name(self._index, raw) or f"Unknown ({raw})"
        if (value := reading.settings.get(key)) is None:
            return None
        if key == "dsp_preset":
            return snapshot.presets.get(int(value), f"Preset {value}")
        if key == "doorbell_source":
            return _secondary_source(snapshot, value)
        labels = self.entity_description.labels
        if labels:
            return (
                labels[value]
                if isinstance(value, int) and 0 <= value < len(labels)
                else f"Unknown ({value})"
            )
        return value


async def async_setup_entry(
    hass: HomeAssistant,  # noqa: ARG001 - HA platform signature
    entry: AudioControlConfigEntry,
    async_add_entities: AddEntitiesCallback,
) -> None:
    coordinator: RtiHttpCoordinator = entry.runtime_data
    added: set[tuple[int, int | None, str]] = set()

    @callback
    def discover(snapshot: HttpSnapshot) -> None:
        new = []
        for index, channel in output_positions(snapshot):
            if snapshot.zones[index].channel(channel) is None:
                continue
            for description in _DESCRIPTIONS:
                key = (index, channel, description.key)
                if key in added:
                    continue
                entity = RtiHttpSensor(coordinator, index, channel, description)
                if entity.native_value is not None:
                    added.add(key)
                    new.append(entity)
        if new:
            async_add_entities(new)

    async_discover_http_outputs(entry, coordinator, discover)
