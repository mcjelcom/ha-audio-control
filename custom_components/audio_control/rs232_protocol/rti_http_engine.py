"""Decode the RTI AD-series /get.zones status response."""

from __future__ import annotations

import json
import math
from dataclasses import dataclass

from .models import ZoneState

OFF_SOURCE = 100
VOLUME_SCALE = 100
_CONTROL_CHARS = str.maketrans("", "", "\t\r\n\0")
# Verified /get.zones v1 fields. The response itself is never retained.
_SETTINGS = (
    "doorbell_source",
    "doorbell_sw",
    "doorbell_mode",
    "mix_volume",
    "dsp_preset",
    "not_disturb",
    "delay_ms",
    "mono_stereo",
    "bridge_mode",
    "test_tone",
    "test_tone_status",
)
# Physical input and amplified output banks for these chassis, independent of
# the currently available rows. These are protocol routing offsets.
_MODELS = {4: "AD-46-100", 8: "AD-810-100"}


class UnsupportedVersionError(ValueError):
    """The response uses an unsupported status format."""


@dataclass(frozen=True)
class HttpChannel:
    """One stereo output or independent channel and its reported settings."""

    name: str
    raw_source: int
    state: ZoneState
    max_volume: int | None
    startup_volume: int | None
    settings: dict[str, int | float]


@dataclass(frozen=True)
class HttpZone:
    """A physical output, with all reported channels kept in wire order."""

    name: str
    channels: tuple[HttpChannel, ...]
    split: bool

    def channel(self, position: int | None) -> HttpChannel | None:
        if position is None:
            return None if self.split else self.channels[0]
        return (
            self.channels[position]
            if self.split and position < len(self.channels)
            else None
        )


@dataclass(frozen=True)
class HttpSnapshot:
    """An amp-wide status reply keyed by zero-based physical output."""

    sources: dict[int, str]
    presets: dict[int, str]
    zones: dict[int, HttpZone]
    model: str | None
    amplifier_name: str | None

    def source_name(self, output: int, source: int) -> str | None:
        """Resolve physical input routes and preout feeds without shifting slots."""
        if source == OFF_SOURCE:
            return "Off"
        if source in self.sources:
            return self.sources[source]
        size = next((size for size, model in _MODELS.items() if model == self.model), 0)
        if size and size <= output < size + 2:
            feed = source - size
            if 0 <= feed < size and (zone := self.zones.get(feed)) is not None:
                return f"{zone.name} feed"
        return None


def _rows(value: object) -> list[dict[str, object]]:
    if not isinstance(value, list) or not all(isinstance(row, dict) for row in value):
        raise ValueError("Invalid status rows")
    return value


def _integer(value: object) -> int:
    if not isinstance(value, int) or isinstance(value, bool) or value < 0:
        raise ValueError("Invalid status integer")
    return value


def _channels(value: object) -> tuple[object, ...]:
    if isinstance(value, list):
        if len(value) not in (1, 2):
            raise ValueError("Invalid channel count")
        return tuple(value)
    return (value,)


def _name(value: object) -> str:
    if not isinstance(value, str):
        raise TypeError("Invalid status name")
    return value.strip()


def _at(values: tuple[object, ...], position: int) -> object:
    return values[position] if position < len(values) else None


def _volume(value: object) -> int:
    volume = _integer(value)
    if volume > VOLUME_SCALE:
        raise ValueError("Invalid status volume")
    return volume


def _optional_volume(value: object, position: int) -> int | None:
    try:
        return _volume(_at(_channels(value), position))
    except ValueError:
        return None


def _setting(
    value: object, position: int, *, shared: bool = False
) -> int | float | None:
    if isinstance(value, list):
        value = _at(tuple(value), 0 if shared and len(value) == 1 else position)
    elif position and not shared:
        return None
    if isinstance(value, int) and not isinstance(value, bool):
        return value
    if isinstance(value, float) and math.isfinite(value):
        return value
    return None


def _parse_zone(zone: dict[str, object], index: int, *, preout: bool) -> HttpZone:
    names = tuple(map(_name, _channels(zone.get("name"))))
    name = " / ".join(filter(None, names)) or f"Zone {index + 1}"
    volumes = _channels(zone.get("volume"))
    mutes = _channels(zone.get("mute_state"))
    sources = _channels(zone.get("primary_source_index"))
    split = (
        len(names) == 2
        or len(volumes) == 2
        or (preout and _setting(zone.get("mono_stereo"), 0) == 1)
    )
    channels = []
    for position, reported_volume in enumerate(volumes):
        source = _integer(_at(sources, position))
        mute = _integer(_at(mutes, position))
        if mute not in (0, 1):
            raise ValueError("Invalid mute state")
        settings = {
            key: value
            for key in _SETTINGS
            if (value := _setting(zone.get(key), position, shared=key == "mono_stereo"))
            is not None
            and (isinstance(value, int) or key in ("delay_ms", "mix_volume"))
        }
        channel_name = _at(names, position) if len(names) == 2 else None
        if not isinstance(channel_name, str) or not channel_name:
            channel_name = (
                f"{name} {'Top' if position == 0 else 'Bottom'}" if split else name
            )
        channels.append(
            HttpChannel(
                name=channel_name,
                raw_source=source,
                state=ZoneState(
                    power=source != OFF_SOURCE,
                    power_known=True,
                    source=source + 1 if source != OFF_SOURCE else 0,
                    volume=_volume(reported_volume),
                    mute=bool(mute),
                ),
                max_volume=_optional_volume(zone.get("max_volume"), position),
                startup_volume=_optional_volume(zone.get("startup_volume"), position),
                settings=settings,
            )
        )
    return HttpZone(name, tuple(channels), split)


def _presets(value: object) -> dict[int, str]:
    presets = {}
    if isinstance(value, list):
        for row in value:
            if not isinstance(row, dict):
                continue
            preset_id = row.get("id")
            if (
                isinstance(preset_id, str)
                and preset_id.isascii()
                and preset_id.isdecimal()
            ):
                preset_id = int(preset_id)
            name = row.get("name")
            if type(preset_id) is int and preset_id >= 0 and isinstance(name, str):
                presets[preset_id] = name.strip() or f"Preset {preset_id}"
    return presets


def parse_zones(body: str) -> HttpSnapshot:
    """Decode one complete reply or reject it without applying partial state."""
    payload = json.loads(body.translate(_CONTROL_CHARS))
    if not isinstance(payload, dict):
        raise TypeError("Invalid status object")
    if payload.get("version") != "1.0.0":
        raise UnsupportedVersionError("Unsupported /get.zones version")

    sources: dict[int, str] = {}
    for source in _rows(payload.get("source_list")):
        index = _integer(source.get("index"))
        if index in sources or index == OFF_SOURCE:
            raise ValueError("Invalid source index")
        sources[index] = _name(source.get("name")) or f"Source {index + 1}"

    rows = _rows(payload.get("zones"))
    indices = [_integer(zone.get("index")) for zone in rows]
    if not indices:
        raise ValueError("No outputs in status reply")
    if len(indices) != len(set(indices)):
        raise ValueError("Duplicate output index")

    size = len(sources)
    reported_model = payload.get("model")
    model = (
        reported_model
        if reported_model in _MODELS.values()
        else _MODELS.get(size)
        if sources.keys() == set(range(size)) and max(indices) < size + 2
        else None
    )
    preout_offset = next(
        (count for count, label in _MODELS.items() if label == model), 0
    )
    zones = {
        index: _parse_zone(
            zone,
            index,
            preout=bool(preout_offset and preout_offset <= index < preout_offset + 2),
        )
        for zone, index in zip(rows, indices, strict=True)
    }
    amplifier_name = payload.get("amp_name")
    return HttpSnapshot(
        sources,
        _presets(payload.get("preset_list")),
        zones,
        model,
        amplifier_name.strip() or None if isinstance(amplifier_name, str) else None,
    )
