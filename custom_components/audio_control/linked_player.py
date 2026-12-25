"""The combined "<zone> player": one speaker made of a streamer and an amplifier zone.

Media (play, pause, next, browse, play_media, now-playing) goes to the linked
streamer; power, volume and mute go to the amplifier zone. Turning it on also
selects the streamer's input. Music Assistant, Google/Alexa (via Home Assistant
Cloud), dashboards and Assist then see one complete speaker per room.

It is its OWN device (via the amplifier), so it gets its own area: if it shared
the zone's device, an area-wide "volume up" would step the zone twice.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

from homeassistant.components.media_player import (
    BrowseMedia,
    MediaPlayerDeviceClass,
    MediaPlayerEntity,
    MediaPlayerEntityFeature,
    MediaPlayerState,
    RepeatMode,
)
from homeassistant.const import ATTR_ENTITY_ID, STATE_UNAVAILABLE, STATE_UNKNOWN
from homeassistant.core import Event, EventStateChangedData, State, callback
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers import device_registry as dr
from homeassistant.helpers.device_registry import DeviceInfo
from homeassistant.helpers.event import async_track_state_change_event

from .const import DOMAIN
from .entity import AudioControlEntity
from .streamer_link import features_of

if TYPE_CHECKING:
    from .serial_manager import SerialManager
    from .streamer_link import StreamerLink

MEDIA_PLAYER = "media_player"
try:  # the media_player EntityComponent's key (a HassKey equal to "media_player")
    from homeassistant.components.media_player.const import (
        DATA_COMPONENT as _DATA_COMPONENT,
    )
except ImportError:  # pragma: no cover - older HA
    _DATA_COMPONENT = MEDIA_PLAYER  # type: ignore[assignment]

# HA 2026.10 replaced DeviceInfo's via_device (identifier) with via_device_id.
_VIA_DEVICE_ID = "via_device_id" in DeviceInfo.__annotations__

# What the combined player takes from the amplifier zone ...
ZONE_FEATURES = (
    MediaPlayerEntityFeature.TURN_ON
    | MediaPlayerEntityFeature.TURN_OFF
    | MediaPlayerEntityFeature.VOLUME_SET
    | MediaPlayerEntityFeature.VOLUME_STEP
    | MediaPlayerEntityFeature.VOLUME_MUTE
)
# ... and what it takes from the streamer.
STREAMER_FEATURES = (
    MediaPlayerEntityFeature.PLAY
    | MediaPlayerEntityFeature.PAUSE
    | MediaPlayerEntityFeature.STOP
    | MediaPlayerEntityFeature.NEXT_TRACK
    | MediaPlayerEntityFeature.PREVIOUS_TRACK
    | MediaPlayerEntityFeature.SEEK
    | MediaPlayerEntityFeature.PLAY_MEDIA
    | MediaPlayerEntityFeature.BROWSE_MEDIA
    | MediaPlayerEntityFeature.SHUFFLE_SET
    | MediaPlayerEntityFeature.REPEAT_SET
    | MediaPlayerEntityFeature.CLEAR_PLAYLIST
    | MediaPlayerEntityFeature.MEDIA_ENQUEUE
    | MediaPlayerEntityFeature.MEDIA_ANNOUNCE
    # Added in Home Assistant 2025.5; a plain reference breaks loading before it.
    | getattr(MediaPlayerEntityFeature, "SEARCH_MEDIA", MediaPlayerEntityFeature(0))
)

# Streamer states the combined player passes through while the room hears it.
_PASS_THROUGH = (
    MediaPlayerState.PLAYING,
    MediaPlayerState.PAUSED,
    MediaPlayerState.BUFFERING,
)


class AudioControlLinkedPlayer(AudioControlEntity, MediaPlayerEntity):
    """A zone and its linked streamer, as one speaker."""

    _attr_device_class = MediaPlayerDeviceClass.SPEAKER
    # Its own device carries the name ("Kitchen player"); the entity has none of
    # its own, so the entity id is media_player.kitchen_player.
    _attr_name = None

    def __init__(
        self,
        manager: SerialManager,
        *,
        zone: Any,
        link: StreamerLink,
        zone_name: str,
        source_name: str,
        profile_name: str,
    ) -> None:
        """Initialize from the zone entity (same platform) and its link."""
        super().__init__(manager, profile_name)
        self._zone_entity = zone
        self._link = link
        self._source_name = source_name
        self._zone_name = zone_name
        self._attr_unique_id = f"ac_{manager.entry_id}_zone_{link.zone}_player"
        # Last streamer features seen, so a streamer blip doesn't make Google,
        # Alexa or Music Assistant see the speaker's capabilities come and go.
        self._streamer_features = MediaPlayerEntityFeature(0)

    @property
    def device_info(self) -> DeviceInfo:
        """Its own device, attached to the amplifier."""
        # Build it in one call: DeviceInfo is a dict before HA 2026.12 and a
        # dataclass after, where setting keys is deprecated.
        parent_field: dict[str, Any] = {}
        amp = (DOMAIN, self._manager.entry_id)
        if _VIA_DEVICE_ID:  # HA 2026.10+: the parent's registry id
            registry = dr.async_get(self.hass)
            parent = registry.async_get_device_by_identifier(
                amp, self._manager.entry_id
            )
            if parent is not None:
                parent_field["via_device_id"] = parent.id
        else:  # pragma: no cover - older HA: the parent's identifier
            parent_field["via_device"] = amp
        return DeviceInfo(
            identifiers={
                (DOMAIN, f"{self._manager.entry_id}_zone_{self._link.zone}_player")
            },
            name=f"{self._zone_name} player",
            manufacturer="Audio Control",
            model="Linked streamer",
            **parent_field,
        )

    # -- helpers ---------------------------------------------------------------

    @property
    def _streamer(self) -> State | None:
        return self.hass.states.get(self._link.entity_id)

    def _streamer_attr(self, key: str) -> Any:
        state = self._streamer
        return None if state is None else state.attributes.get(key)

    @property
    def _on_linked_input(self) -> bool:
        return bool(
            self._zone_entity.state == MediaPlayerState.ON
            and self._zone_entity.source == self._source_name
        )

    def _media_attr(self, key: str) -> Any:
        """Now-playing info, only while the zone is on the streamer's input."""
        return self._streamer_attr(key) if self._on_linked_input else None

    def _zone_can(self, feature: MediaPlayerEntityFeature) -> bool:
        return feature in MediaPlayerEntityFeature(self._zone_entity.supported_features)

    async def _call_streamer(self, service: str, **data: Any) -> None:
        await self.hass.services.async_call(
            MEDIA_PLAYER,
            service,
            {ATTR_ENTITY_ID: self._link.entity_id, **data},
            blocking=True,
            context=self._context,
        )

    def _streamer_entity(self) -> MediaPlayerEntity:
        """The streamer's entity, for browse/search (no service exists for those)."""
        component = self.hass.data.get(_DATA_COMPONENT)
        entity = component.get_entity(self._link.entity_id) if component else None
        if entity is None:
            raise HomeAssistantError(
                translation_domain=DOMAIN,
                translation_key="streamer_unavailable",
                translation_placeholders={"entity_id": self._link.entity_id},
            )
        return entity

    # -- state -----------------------------------------------------------------

    @property
    def available(self) -> bool:
        """Follows the zone; a missing streamer only disables media controls."""
        # A disabled zone entity is never added to Home Assistant: nothing to drive.
        return self._zone_entity.hass is not None and bool(self._zone_entity.available)

    @property
    def state(self) -> MediaPlayerState | None:
        if self._zone_entity.state != MediaPlayerState.ON:
            return MediaPlayerState.OFF
        streamer = self._streamer
        # Only while the room actually hears the streamer: on another input the
        # stream (and its title, pause, next) is not what is playing here.
        if self._on_linked_input and streamer is not None:
            for passed in _PASS_THROUGH:
                if streamer.state == passed:
                    return passed
        return MediaPlayerState.ON

    @property
    def supported_features(self) -> MediaPlayerEntityFeature:
        zone_raw = MediaPlayerEntityFeature(self._zone_entity.supported_features)
        zone = zone_raw & ZONE_FEATURES
        if MediaPlayerEntityFeature.SELECT_SOURCE in zone_raw:
            # "On" also means "on the streamer's input": amps without power
            # control (front-panel powered) still get a working turn_on.
            zone |= MediaPlayerEntityFeature.TURN_ON
        streamer = self._streamer
        if streamer is not None and streamer.state not in (
            STATE_UNAVAILABLE,
            STATE_UNKNOWN,
        ):
            self._streamer_features = features_of(streamer) & STREAMER_FEATURES
        return zone | self._streamer_features

    @property
    def volume_level(self) -> float | None:
        return self._zone_entity.volume_level  # type: ignore[no-any-return]

    @property
    def is_volume_muted(self) -> bool | None:
        return self._zone_entity.is_volume_muted  # type: ignore[no-any-return]

    @property
    def media_content_id(self) -> str | None:
        return self._media_attr("media_content_id")  # type: ignore[no-any-return]

    @property
    def media_content_type(self) -> str | None:
        return self._media_attr("media_content_type")  # type: ignore[no-any-return]

    @property
    def media_title(self) -> str | None:
        return self._media_attr("media_title")  # type: ignore[no-any-return]

    @property
    def media_artist(self) -> str | None:
        return self._media_attr("media_artist")  # type: ignore[no-any-return]

    @property
    def media_album_name(self) -> str | None:
        return self._media_attr("media_album_name")  # type: ignore[no-any-return]

    @property
    def media_duration(self) -> int | None:
        return self._media_attr("media_duration")  # type: ignore[no-any-return]

    @property
    def media_position(self) -> int | None:
        return self._media_attr("media_position")  # type: ignore[no-any-return]

    @property
    def media_position_updated_at(self) -> Any:
        return self._media_attr("media_position_updated_at")

    @property
    def shuffle(self) -> bool | None:
        return self._media_attr("shuffle")  # type: ignore[no-any-return]

    @property
    def repeat(self) -> RepeatMode | None:
        value = self._media_attr("repeat")
        try:
            return RepeatMode(value) if value else None
        except ValueError:
            return None

    @property
    def entity_picture(self) -> str | None:
        # The streamer's picture is already a proxied URL; reuse it as is.
        return self._media_attr("entity_picture")  # type: ignore[no-any-return]

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        return {"streamer": self._link.entity_id, "input": self._source_name}

    # -- lifecycle -------------------------------------------------------------

    async def async_added_to_hass(self) -> None:
        self._manager.register_listener(self._link.zone, self._state_updated)
        self.async_on_remove(
            async_track_state_change_event(
                self.hass, [self._link.entity_id], self._streamer_changed
            )
        )

    async def async_will_remove_from_hass(self) -> None:
        self._manager.unregister_listener(self._link.zone, self._state_updated)

    @callback
    def _state_updated(self) -> None:
        self.async_write_ha_state()

    @callback
    def _streamer_changed(self, _event: Event[EventStateChangedData]) -> None:
        self.async_write_ha_state()

    # -- zone side ---------------------------------------------------------------

    async def async_turn_on(self) -> None:
        """Zone on (only if off and the amp has power control), on the linked input."""
        if self._zone_entity.state != MediaPlayerState.ON and self._zone_can(
            MediaPlayerEntityFeature.TURN_ON
        ):
            await self._zone_entity.async_turn_on()
            if self._zone_entity.state != MediaPlayerState.ON:
                return  # power-on failed and rolled back; don't send the input
        if (
            self._zone_can(MediaPlayerEntityFeature.SELECT_SOURCE)
            and self._zone_entity.source != self._source_name
        ):
            await self._zone_entity.async_select_source(self._source_name)

    async def async_turn_off(self) -> None:
        """Zone off. The streamer keeps playing: it may feed other zones too."""
        await self._zone_entity.async_turn_off()

    async def async_set_volume_level(self, volume: float) -> None:
        await self._zone_entity.async_set_volume_level(volume)

    async def async_volume_up(self) -> None:
        await self._zone_entity.async_volume_up()

    async def async_volume_down(self) -> None:
        await self._zone_entity.async_volume_down()

    async def async_mute_volume(self, mute: bool) -> None:
        await self._zone_entity.async_mute_volume(mute)

    # -- streamer side -----------------------------------------------------------

    async def async_media_play(self) -> None:
        await self.async_turn_on()
        await self._call_streamer("media_play")

    async def async_media_pause(self) -> None:
        await self._call_streamer("media_pause")

    async def async_media_stop(self) -> None:
        await self._call_streamer("media_stop")

    async def async_media_next_track(self) -> None:
        await self._call_streamer("media_next_track")

    async def async_media_previous_track(self) -> None:
        await self._call_streamer("media_previous_track")

    async def async_media_seek(self, position: float) -> None:
        await self._call_streamer("media_seek", seek_position=position)

    async def async_set_shuffle(self, shuffle: bool) -> None:
        await self._call_streamer("shuffle_set", shuffle=shuffle)

    async def async_set_repeat(self, repeat: RepeatMode) -> None:
        await self._call_streamer("repeat_set", repeat=repeat)

    async def async_clear_playlist(self) -> None:
        await self._call_streamer("clear_playlist")

    async def async_play_media(
        self, media_type: str, media_id: str, **kwargs: Any
    ) -> None:
        """Zone on + input first, then play on the streamer.

        Not for announcements: a chime or TTS must not move the amp off (say)
        the TV and leave it there.
        """
        if not kwargs.get("announce"):
            await self.async_turn_on()
        data: dict[str, Any] = {
            "media_content_type": media_type,
            "media_content_id": media_id,
        }
        for key in ("enqueue", "announce", "extra"):
            if kwargs.get(key) is not None:
                data[key] = kwargs[key]
        await self._call_streamer("play_media", **data)

    async def async_browse_media(
        self,
        media_content_type: str | None = None,
        media_content_id: str | None = None,
    ) -> BrowseMedia:
        return await self._streamer_entity().async_browse_media(
            media_content_type, media_content_id
        )

    async def async_get_browse_image(
        self,
        media_content_type: str,
        media_content_id: str,
        media_image_id: str | None = None,
    ) -> tuple[bytes | None, str | None]:
        """Browse thumbnails come from the streamer (its proxy URLs point here)."""
        return await self._streamer_entity().async_get_browse_image(
            media_content_type, media_content_id, media_image_id
        )

    async def async_search_media(self, query: Any) -> Any:
        return await self._streamer_entity().async_search_media(query)
