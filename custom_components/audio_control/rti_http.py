"""Shared read-only HTTP coordinator and output entities for RTI amplifiers."""

from __future__ import annotations

import asyncio
import logging
import re
from collections.abc import Callable
from datetime import timedelta
from inspect import signature
from typing import Any

from aiohttp import ClientError
from homeassistant.components.media_player import (
    MediaPlayerDeviceClass,
    MediaPlayerEntity,
    MediaPlayerState,
)
from homeassistant.config_entries import ConfigEntry
from homeassistant.const import CONF_HOST, CONF_PORT
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers import device_registry as dr
from homeassistant.helpers import entity_registry as er
from homeassistant.helpers.aiohttp_client import async_get_clientsession
from homeassistant.helpers.entity_platform import AddEntitiesCallback
from homeassistant.helpers.update_coordinator import (
    CoordinatorEntity,
    DataUpdateCoordinator,
    UpdateFailed,
)
from yarl import URL

from .const import DOMAIN
from .rs232_protocol.rti_http_engine import (
    OFF_SOURCE,
    VOLUME_SCALE,
    HttpChannel,
    HttpSnapshot,
    HttpZone,
    UnsupportedVersionError,
    parse_zones,
)

_LOGGER = logging.getLogger(__name__)
_SUPPORTS_RETRY_AFTER = "retry_after" in signature(UpdateFailed).parameters


class RtiHttpCoordinator(DataUpdateCoordinator[HttpSnapshot]):
    """Read one status snapshot for all outputs of an amplifier."""

    def __init__(self, hass: HomeAssistant, entry: ConfigEntry) -> None:
        super().__init__(
            hass,
            _LOGGER,
            config_entry=entry,
            name="RTI HTTP",
            update_interval=timedelta(seconds=5),
            always_update=False,
        )
        self._url = URL.build(
            scheme="http",
            host=entry.data[CONF_HOST],
            port=entry.data.get(CONF_PORT, 80),
            path="/get.zones",
        )
        self._session = async_get_clientsession(hass)
        self.entry_id = entry.entry_id
        self._device_name = entry.title.removesuffix(" (HTTP read-only)")
        self._device_model = self._device_name
        self._reported_device_name: str | None = None
        self._device_id: str | None = None
        self._failed_polls = 0

    @property
    def device_info(self) -> dr.DeviceInfo:
        return dr.DeviceInfo(
            identifiers={(DOMAIN, self.entry_id)},
            name=self._device_name,
            manufacturer="RTI",
            model=self._device_model,
        )

    @property
    def connected(self) -> bool:
        return self.data is not None and self.last_update_success

    @callback
    def async_migrate_devices(self) -> None:
        """Reattach existing outputs to the chassis without changing entity IDs."""
        devices = dr.async_get(self.hass)
        chassis = devices.async_get_or_create(
            config_entry_id=self.entry_id,
            identifiers={(DOMAIN, self.entry_id)},
            manufacturer="RTI",
        )
        self._device_id = chassis.id
        self._device_name = chassis.name or self._device_name
        self._device_model = chassis.model or self._device_model
        if chassis.name and chassis.model and chassis.name != chassis.model:
            self._reported_device_name = chassis.name
        entities = er.async_get(self.hass)
        output_uid = re.compile(rf"ac_{re.escape(self.entry_id)}_output_([0-9]+)")
        for entity in er.async_entries_for_config_entry(entities, self.entry_id):
            match = output_uid.fullmatch(entity.unique_id)
            if (
                match is None
                or entity.platform != DOMAIN
                or entity.domain != "media_player"
            ):
                continue
            if entity.device_id is None or entity.device_id == chassis.id:
                continue
            previous = devices.async_get(entity.device_id)
            legacy_identifier = (DOMAIN, f"{self.entry_id}_output_{match[1]}")
            if previous is None or legacy_identifier not in previous.identifiers:
                continue
            entities.async_update_entity(
                entity.entity_id,
                device_id=chassis.id,
                name=entity.name if entity.name is not None else previous.name_by_user,
                area_id=entity.area_id
                if entity.area_id is not None
                else previous.area_id,
                labels=entity.labels | previous.labels,
            )
            # Keep old device records: device-ID triggers may still target them.

    def _failure(self, message: str) -> UpdateFailed:
        if not _SUPPORTS_RETRY_AFTER:
            return UpdateFailed(message)
        self._failed_polls += 1
        # The existing coordinator serializes scheduled and requested refreshes.
        retry_after = (5, 10, 20, 30)[min(self._failed_polls - 1, 3)]
        return UpdateFailed(message, retry_after=retry_after)

    async def _async_update_data(self) -> HttpSnapshot:
        try:
            async with (
                asyncio.timeout(5),
                self._session.get(self._url, allow_redirects=False) as response,
            ):
                status = response.status
                body = await response.text(encoding="utf-8") if status == 200 else ""
            if status != 200:
                raise self._failure(f"/get.zones returned HTTP {status}")
            snapshot = parse_zones(body)
        except TimeoutError:
            raise self._failure("/get.zones request timed out") from None
        except (ClientError, OSError):
            raise self._failure("/get.zones request failed") from None
        except UnsupportedVersionError:
            raise self._failure("Unsupported /get.zones version") from None
        except (ValueError, TypeError, RecursionError):
            raise self._failure("Invalid /get.zones response") from None

        self._failed_polls = 0
        self._device_model = snapshot.model or self._device_model
        self._reported_device_name = (
            snapshot.amplifier_name or self._reported_device_name
        )
        self._device_name = self._reported_device_name or self._device_model
        devices = dr.async_get(self.hass)
        device = devices.async_get(self._device_id) if self._device_id else None
        if isinstance(device, dr.DeviceEntry) and (
            device.name != self._device_name or device.model != self._device_model
        ):
            devices.async_update_device(
                device.id, name=self._device_name, model=self._device_model
            )
        return snapshot


@callback
def async_discover_http_outputs(
    entry: ConfigEntry,
    coordinator: RtiHttpCoordinator,
    discover: Callable[[HttpSnapshot], None],
) -> None:
    """Discover entities from each valid snapshot without starting another poller."""

    @callback
    def updated() -> None:
        if coordinator.connected:
            discover(coordinator.data)

    entry.async_on_unload(coordinator.async_add_listener(updated))
    updated()


def output_positions(snapshot: HttpSnapshot) -> list[tuple[int, int | None]]:
    """Use stable physical output and channel slots, including split-mono preouts."""
    return [
        (index, channel)
        for index, zone in sorted(snapshot.zones.items())
        for channel in ((None, *range(len(zone.channels))) if zone.split else (None,))
    ]


def output_id(index: int, channel: int | None) -> str:
    """Preserve the original HTTP output key and extend it for mono channels."""
    return f"output_{index}" if channel is None else f"output_{index}_channel_{channel}"


class RtiHttpEntity(CoordinatorEntity[RtiHttpCoordinator]):
    """Shared chassis registration and change notifications for cached readings."""

    _attr_has_entity_name = True

    def __init__(self, coordinator: RtiHttpCoordinator) -> None:
        super().__init__(coordinator)
        self._last_projection: tuple[object, ...] | None = None

    @property
    def device_info(self) -> dr.DeviceInfo:
        return self.coordinator.device_info

    @property
    def available(self) -> bool:
        return self.coordinator.connected

    def _projection(self) -> tuple[object, ...]:
        return (
            self.available,
            self.name,
            self.state,
            self.state_attributes,
            self.extra_state_attributes,
        )

    async def async_added_to_hass(self) -> None:
        await super().async_added_to_hass()
        self._last_projection = self._projection()

    @callback
    def _handle_coordinator_update(self) -> None:
        projection = self._projection()
        if projection == self._last_projection:
            return
        self._last_projection = projection
        if (
            self.registry_entry is not None
            and self.registry_entry.original_name != self.name
        ):
            er.async_get(self.hass).async_update_entity(
                self.entity_id, original_name=self.name
            )
        super()._handle_coordinator_update()


class RtiHttpOutputEntity(RtiHttpEntity):
    """A cached physical output or one of its independent channels."""

    def __init__(
        self, coordinator: RtiHttpCoordinator, index: int, channel: int | None
    ) -> None:
        super().__init__(coordinator)
        self._index = index
        self._channel = channel
        self.output_key = output_id(index, channel)
        self._output_name = self._reported_output_name() or f"Zone {index + 1}"

    @property
    def _zone(self) -> HttpZone | None:
        snapshot = self.coordinator.data
        return snapshot.zones.get(self._index) if snapshot is not None else None

    @property
    def _reading(self) -> HttpChannel | None:
        return self._zone.channel(self._channel) if self._zone is not None else None

    def _reported_output_name(self) -> str | None:
        if (reading := self._reading) is not None:
            return reading.name
        if self._channel is None and (zone := self._zone) is not None:
            return zone.name
        return None

    @callback
    def _handle_coordinator_update(self) -> None:
        self._output_name = self._reported_output_name() or self._output_name
        super()._handle_coordinator_update()

    @property
    def available(self) -> bool:
        if not super().available:
            return False
        return (
            self._zone is not None
            if self._channel is None
            else self._reading is not None
        )


@callback
def async_add_http_zones(
    entry: ConfigEntry,
    coordinator: RtiHttpCoordinator,
    async_add_entities: AddEntitiesCallback,
) -> None:
    """Discover physical outputs and independent channels as they appear."""
    added: set[tuple[int, int | None]] = set()

    @callback
    def discover(snapshot: HttpSnapshot) -> None:
        new = [slot for slot in output_positions(snapshot) if slot not in added]
        if new:
            added.update(new)
            async_add_entities([RtiHttpZone(coordinator, *slot) for slot in new])

    async_discover_http_outputs(entry, coordinator, discover)


class RtiHttpZone(RtiHttpOutputEntity, MediaPlayerEntity):
    """Read-only media player for an RTI output or independent channel."""

    _attr_device_class = MediaPlayerDeviceClass.RECEIVER

    def __init__(
        self, coordinator: RtiHttpCoordinator, index: int, channel: int | None
    ) -> None:
        super().__init__(coordinator, index, channel)
        self._attr_unique_id = f"ac_{coordinator.entry_id}_{self.output_key}"
        suffix = f"_channel_{channel + 1}" if channel is not None else ""
        self._attr_suggested_object_id = f"rti_output_{index + 1}{suffix}"

    @property
    def name(self) -> str:
        return self._output_name

    @property
    def state(self) -> MediaPlayerState | None:
        if (reading := self._reading) is not None:
            return MediaPlayerState.ON if reading.state.power else MediaPlayerState.OFF
        if self._channel is None and (zone := self._zone) is not None:
            # The original output entity remains an aggregate while split mono.
            return (
                MediaPlayerState.ON
                if any(channel.state.power for channel in zone.channels)
                else MediaPlayerState.OFF
            )
        return None

    @property
    def source(self) -> str | None:
        if (reading := self._reading) is None or reading.raw_source == OFF_SOURCE:
            return None
        return self.coordinator.data.source_name(self._index, reading.raw_source)

    @property
    def volume_level(self) -> float | None:
        return (
            reading.state.volume / VOLUME_SCALE
            if (reading := self._reading) is not None
            else None
        )

    @property
    def is_volume_muted(self) -> bool | None:
        return reading.state.mute if (reading := self._reading) is not None else None

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        if (reading := self._reading) is None:
            return {}
        return {
            "raw_volume": reading.state.volume,
            "primary_source_index": reading.raw_source,
        }
