"""Linked streamers: a zone follows the streamer wired into one of its inputs.

A zone cannot play a stream. A streamer (any Home Assistant media player: Cast,
AirPlay, Sonos, an Echo...) plays, and its audio reaches the amplifier through a
cable into input N. A link ties that streamer to a zone and input:

- When the streamer STARTS playing, turn the zone on and select input N.
  "Starts" means a real stop -> play edge: buffering between tracks counts as
  playing, and an unavailable/unknown blip or the first state after a restart is
  not a start. So a zone the user turned off stays off while the stream goes on.
- Optionally, when the streamer has stopped playing for N minutes and the zone is
  still on that input, turn the zone off. Any change to the zone in the meantime
  (power or input) cancels this: someone is using it.

Actions go through the zone's own media_player services, so they get the same
optimistic update and rollback as a tap on the dashboard.
"""

from __future__ import annotations

import logging
import time
from dataclasses import dataclass
from datetime import timedelta
from typing import TYPE_CHECKING, Any

from homeassistant.components.media_player import (
    ATTR_INPUT_SOURCE,
    MediaPlayerEntityFeature,
    MediaPlayerState,
)
from homeassistant.const import (
    ATTR_ENTITY_ID,
    ATTR_SUPPORTED_FEATURES,
    STATE_UNAVAILABLE,
    STATE_UNKNOWN,
)
from homeassistant.core import (
    Event,
    EventStateChangedData,
    HomeAssistant,
    State,
    callback,
)
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers import entity_registry as er
from homeassistant.helpers.event import async_call_later, async_track_state_change_event
from homeassistant.util import dt as dt_util

from .const import CONF_STREAMERS, DOMAIN

if TYPE_CHECKING:
    from collections.abc import Callable, Coroutine

    from homeassistant.config_entries import ConfigEntry

_LOGGER = logging.getLogger(__name__)

MEDIA_PLAYER = "media_player"
_PLAYING = {MediaPlayerState.PLAYING, MediaPlayerState.BUFFERING}
# A start must last this long before the zone follows: announcements, TTS and
# doorbell chimes sent to the streamer play for a moment and must not switch the
# amp away from (say) the TV, then turn the zone off afterwards.
START_DELAY = timedelta(seconds=3)
_NOT_REAL = {None, STATE_UNAVAILABLE, STATE_UNKNOWN}
# Stopped states a re-armed auto-off may trust ("on" is not one: TV apps report
# "on" while showing something).
_STOPPED = {
    MediaPlayerState.IDLE,
    MediaPlayerState.PAUSED,
    MediaPlayerState.OFF,
    "standby",  # MediaPlayerState.STANDBY, removed from newer Home Assistant
}


def _now() -> float:
    """Monotonic seconds (a function so tests can move it)."""
    return time.monotonic()


def is_announcement(state: State | None) -> bool:
    """Home Assistant text-to-speech playing on the streamer (not music)."""
    if state is None:
        return False
    content = str(state.attributes.get("media_content_id") or "")
    return content.startswith("media-source://tts") or "/api/tts_proxy/" in content


@dataclass(frozen=True)
class StreamerLink:
    """One zone <- streamer link, as stored in the entry options."""

    zone: int
    entity_id: str
    source: int
    auto_off_minutes: int = 0


def links_from_options(
    options: dict[str, Any],
    num_sources: int | None = None,
    num_zones: int | None = None,
    source_names: dict[int, str] | None = None,
) -> dict[int, StreamerLink]:
    """Parse the stored links, skipping anything malformed (never raise at setup)."""
    links: dict[int, StreamerLink] = {}
    raw = options.get(CONF_STREAMERS) or {}
    if not isinstance(raw, dict):
        return links
    for key, value in raw.items():
        try:
            zone = int(key)
            entity_id = str(value["entity_id"])
            source = int(value["source"])
            minutes = max(0, int(value.get("auto_off_minutes") or 0))
        except (KeyError, TypeError, ValueError):
            _LOGGER.warning("Ignoring malformed streamer link for zone %r", key)
            continue
        if not entity_id.startswith(f"{MEDIA_PLAYER}."):
            continue
        if source < 1 or (num_sources is not None and source > num_sources):
            _LOGGER.warning(
                "Ignoring streamer link for zone %s: no input %s", zone, source
            )
            continue
        if zone < 1 or (num_zones is not None and zone > num_zones):
            continue
        if source_names is not None and not input_name_is_unique(
            source, source_names, num_sources or source
        ):
            # Inputs are selected by name: a shared name could pick another one.
            _LOGGER.warning(
                "Ignoring streamer link for zone %s: input %s's name is not unique",
                zone,
                source,
            )
            continue
        links[zone] = StreamerLink(zone, entity_id, source, minutes)
    return links


def input_name_is_unique(source: int, names: dict[int, str], num_sources: int) -> bool:
    """Whether input `source` has a name no other input shares (any letter case)."""
    label = names.get(source, f"Source {source}").casefold()
    labels = [names.get(i, f"Source {i}").casefold() for i in range(1, num_sources + 1)]
    return labels.count(label) <= 1


def zone_entity_id(hass: HomeAssistant, entry_id: str, zone: int) -> str | None:
    """The zone's media_player entity id, by unique id (so renames are fine)."""
    return er.async_get(hass).async_get_entity_id(
        MEDIA_PLAYER, DOMAIN, f"ac_{entry_id}_zone_{zone}"
    )


def is_playing(state: str | None) -> bool:
    """Whether a media player state counts as playing (buffering included)."""
    return state in _PLAYING


def features_of(state: State) -> MediaPlayerEntityFeature:
    raw = state.attributes.get(ATTR_SUPPORTED_FEATURES) or 0
    try:
        return MediaPlayerEntityFeature(int(raw))
    except (TypeError, ValueError):
        return MediaPlayerEntityFeature(0)


class StreamerLinker:
    """Runs every link of one config entry."""

    def __init__(
        self,
        hass: HomeAssistant,
        entry: ConfigEntry,
        source_names: dict[int, str],
        num_sources: int,
        num_zones: int,
    ) -> None:
        """Set up from the entry's options."""
        self.hass = hass
        self.entry = entry
        self._source_names = source_names
        registry = er.async_get(hass)
        self.links: dict[int, StreamerLink] = {}
        parsed = links_from_options(
            dict(entry.options), num_sources, num_zones, source_names
        )
        for zone, link in parsed.items():
            target = registry.async_get(link.entity_id)
            if target is not None and target.platform == DOMAIN:
                # A zone fed by one of our own entities would loop.
                _LOGGER.warning(
                    "Ignoring streamer link for zone %s: %s is ours",
                    zone,
                    link.entity_id,
                )
                continue
            self.links[zone] = link
        self._unsubs: list[Callable[[], None]] = []
        # Per streamer: last REAL state (never unavailable/unknown), and when it
        # last stopped (a gap shorter than START_DELAY is between tracks).
        self._last_real: dict[str, str | None] = {}
        self._stopped_at: dict[str, float] = {}
        self._play_began: dict[str, float] = {}
        self._announcing: set[str] = set()  # the current play is TTS
        # Per zone: debounced start, its zone snapshot, and a start whose timer
        # fired during a streamer blip (decided by the next real state).
        self._start_timers: dict[int, Callable[[], None]] = {}
        self._start_snapshot: dict[int, tuple[str, Any]] = {}
        self._pending_start: set[int] = set()
        # Per zone: auto-off timer and the zone (state, input) when it was armed.
        self._off_timers: dict[int, Callable[[], None]] = {}
        self._armed_zone: dict[int, tuple[str, Any]] = {}
        # Per zone: our own follow is running; a follow waiting for the zone to
        # come back (it was unavailable); zones seen in a real state since start.
        self._following: set[int] = set()
        self._pending_follow: set[int] = set()
        self._zone_seen: set[int] = set()

    def source_name(self, number: int) -> str:
        """The zone's display name for an input number (what select_source takes)."""
        return self._source_names.get(number, f"Source {number}")

    # -- lifecycle -------------------------------------------------------------

    @callback
    def async_start(self) -> None:
        """Start watching every linked streamer and zone."""
        by_streamer: dict[str, list[StreamerLink]] = {}
        for link in self.links.values():
            by_streamer.setdefault(link.entity_id, []).append(link)
        for entity_id, links in by_streamer.items():
            current = self.hass.states.get(entity_id)
            state = current.state if current else None
            self._last_real[entity_id] = None if state in _NOT_REAL else state
            self._unsubs.append(
                async_track_state_change_event(
                    self.hass, [entity_id], self._streamer_handler(entity_id, links)
                )
            )
        zone_ids: dict[str, StreamerLink] = {}
        for link in self.links.values():
            zid = zone_entity_id(self.hass, self.entry.entry_id, link.zone)
            if zid:
                zone_ids[zid] = link
        if zone_ids:
            self._unsubs.append(
                async_track_state_change_event(
                    self.hass, list(zone_ids), self._zone_handler(zone_ids)
                )
            )
        # A reload (every options save) cancels pending timers: re-arm auto-off
        # for zones already known. After a restart the zone usually isn't up
        # yet; its first real state re-arms it instead (_zone_handler).
        for link in self.links.values():
            zone = self._zone_state(link)
            if zone is not None and zone.state not in _NOT_REAL:
                self._zone_seen.add(link.zone)
                self._maybe_rearm(link, zone)

    @callback
    def async_stop(self) -> None:
        """Stop watching and cancel pending timers."""
        for unsub in self._unsubs:
            unsub()
        self._unsubs.clear()
        for timers in (self._off_timers, self._start_timers):
            for cancel in timers.values():
                cancel()
            timers.clear()
        for state in (
            self._announcing,
            self._armed_zone,
            self._start_snapshot,
            self._pending_start,
            self._pending_follow,
            self._following,
            self._zone_seen,
        ):
            state.clear()

    # -- events ------------------------------------------------------------------

    def _streamer_handler(
        self, entity_id: str, links: list[StreamerLink]
    ) -> Callable[[Event[EventStateChangedData]], None]:
        @callback
        def _handle(event: Event[EventStateChangedData]) -> None:
            new = event.data["new_state"]
            new_state = new.state if new else None
            if new_state in _NOT_REAL:
                # A blip: not a stop, not a start, and never a reason to cut
                # the audio (a Cast speaker can drop off Wi-Fi and keep playing).
                return
            before = self._last_real.get(entity_id)
            self._last_real[entity_id] = new_state
            now = _now()
            if is_playing(new_state):
                if not is_playing(before):
                    self._play_began[entity_id] = now
                    if is_announcement(new):
                        self._announcing.add(entity_id)
                    else:
                        self._announcing.discard(entity_id)
                gap = now - self._stopped_at.get(entity_id, float("-inf"))
                real_start = (
                    before is not None
                    and not is_playing(before)
                    and gap >= START_DELAY.total_seconds()
                    and not is_announcement(new)
                )
                for link in links:
                    self._cancel_off(link.zone)
                    if link.zone in self._pending_start:
                        self._pending_start.discard(link.zone)
                        self._start_snapshot.pop(link.zone, None)
                        self._follow(link)
                    elif real_start:
                        self._schedule_start(link)
                return
            # A stop. It only counts (for the between-tracks gap and auto-off)
            # if the play before it lasted: a chime or a stutter right after a
            # start must not block the next start or turn the zone off.
            began = self._play_began.get(entity_id, float("-inf"))
            counted = (
                is_playing(before)
                and now - began >= START_DELAY.total_seconds()
                and entity_id not in self._announcing  # TTS isn't music
            )
            if counted:
                self._stopped_at[entity_id] = now
            for link in links:
                self._pending_start.discard(link.zone)
                self._cancel_start(link.zone)  # stopped within START_DELAY
                if (
                    link.auto_off_minutes
                    and is_playing(before)
                    and link.zone not in self._off_timers
                ):
                    self._schedule_off(link)
                elif before is None and link.zone in self._zone_seen:
                    # The streamer's first real state after a restart (its
                    # integration loaded after ours): re-arm now.
                    zone = self._zone_state(link)
                    if zone is not None:
                        self._maybe_rearm(link, zone)

        return _handle

    def _zone_handler(
        self, zone_ids: dict[str, StreamerLink]
    ) -> Callable[[Event[EventStateChangedData]], None]:
        @callback
        def _handle(event: Event[EventStateChangedData]) -> None:
            link = zone_ids.get(event.data["entity_id"])
            new = event.data["new_state"]
            if link is None or new is None or new.state in _NOT_REAL:
                return  # a zone blip (serial reconnect) is not a user action
            zone = link.zone
            now = (new.state, new.attributes.get(ATTR_INPUT_SOURCE))
            if zone not in self._zone_seen:  # first real state since start
                self._zone_seen.add(zone)
                self._maybe_rearm(link, new)
            if zone in self._pending_follow:
                self._pending_follow.discard(zone)
                if is_playing(self._last_real.get(link.entity_id)):
                    self._follow(link)
                    return
            if zone in self._following:
                # Our own follow is changing the zone: re-take the snapshots.
                if zone in self._off_timers:
                    self._armed_zone[zone] = now
                return
            if zone in self._start_timers or zone in self._pending_start:
                snap = self._start_snapshot.get(zone)
                if snap is None or snap[0] in _NOT_REAL:
                    self._start_snapshot[zone] = now  # scheduled while it was down
                elif now != snap:
                    self._cancel_start(zone)  # the user acted during the delay
                    self._pending_start.discard(zone)
            if zone in self._off_timers:
                armed = self._armed_zone.get(zone)
                if armed is None or armed[0] in _NOT_REAL:
                    self._armed_zone[zone] = now  # armed while the zone was down
                elif now != armed:
                    self._cancel_off(zone)  # someone changed the zone: leave it

        return _handle

    @callback
    def _maybe_rearm(self, link: StreamerLink, zone: State) -> None:
        """Re-arm auto-off if the streamer is stopped and the zone is on its input."""
        streamer = self.hass.states.get(link.entity_id)
        if (
            link.auto_off_minutes
            and link.zone not in self._off_timers
            and streamer is not None
            and streamer.state in _STOPPED
            and self._on_linked_input(zone, link)
        ):
            # Only the time that is left: it has been stopped since last_changed.
            # Count from whichever changed last: on a reload the user may have
            # only just put the zone on this input.
            since = max(streamer.last_changed, zone.last_changed)
            stopped_for = (dt_util.utcnow() - since).total_seconds()
            left = link.auto_off_minutes * 60 - stopped_for
            self._schedule_off(link, max(left, 1.0))

    # -- actions -------------------------------------------------------------------

    def _spawn(self, coro: Coroutine[Any, Any, None]) -> None:
        self.entry.async_create_background_task(
            self.hass, coro, f"{DOMAIN} streamer link", eager_start=True
        )

    def _zone_state(self, link: StreamerLink) -> State | None:
        zid = zone_entity_id(self.hass, self.entry.entry_id, link.zone)
        return self.hass.states.get(zid) if zid else None

    @staticmethod
    def _snapshot(zone: State | None) -> tuple[str, Any]:
        if zone is None:
            return (STATE_UNAVAILABLE, None)
        return (zone.state, zone.attributes.get(ATTR_INPUT_SOURCE))

    def _on_linked_input(self, zone: State | None, link: StreamerLink) -> bool:
        return (
            zone is not None
            and zone.state == MediaPlayerState.ON
            and zone.attributes.get(ATTR_INPUT_SOURCE) == self.source_name(link.source)
        )

    async def _call(self, service: str, entity_id: str, **data: Any) -> bool:
        try:
            await self.hass.services.async_call(
                MEDIA_PLAYER,
                service,
                {ATTR_ENTITY_ID: entity_id, **data},
                blocking=True,
            )
        except (HomeAssistantError, TimeoutError) as err:
            _LOGGER.warning(
                "Streamer link: %s on %s failed: %s", service, entity_id, err
            )
            return False
        return True

    @callback
    def _schedule_start(self, link: StreamerLink) -> None:
        self._cancel_start(link.zone)
        self._start_snapshot[link.zone] = self._snapshot(self._zone_state(link))

        @callback
        def _fire(_now: Any) -> None:
            self._start_timers.pop(link.zone, None)
            streamer = self.hass.states.get(link.entity_id)
            state = streamer.state if streamer else None
            if state in _NOT_REAL:
                # Mid-blip: the next real state decides (playing = follow); the
                # snapshot stays, so a user change meanwhile still cancels it.
                self._pending_start.add(link.zone)
                return
            self._start_snapshot.pop(link.zone, None)
            if is_playing(state):
                self._follow(link)

        self._start_timers[link.zone] = async_call_later(self.hass, START_DELAY, _fire)

    @callback
    def _cancel_start(self, zone: int) -> None:
        self._start_snapshot.pop(zone, None)
        cancel = self._start_timers.pop(zone, None)
        if cancel is not None:
            cancel()

    @callback
    def _follow(self, link: StreamerLink) -> None:
        if link.zone not in self._following:  # one follow per zone at a time
            self._following.add(link.zone)
            self._spawn(self._async_follow(link))

    async def _async_follow(self, link: StreamerLink) -> None:
        """Streamer started: zone on, linked input selected (only what is needed)."""
        try:
            await self._async_follow_inner(link)
        finally:
            self._following.discard(link.zone)

    async def _async_follow_inner(self, link: StreamerLink) -> None:
        zone = self._zone_state(link)
        if zone is None or zone.state in _NOT_REAL:
            # The amp is reconnecting: follow when it is back (_zone_handler).
            self._pending_follow.add(link.zone)
            return
        features = features_of(zone)
        powered_on = False
        if (
            zone.state != MediaPlayerState.ON
            and MediaPlayerEntityFeature.TURN_ON in features
        ):
            # An amp powered from its front panel (no power command) is left
            # alone; its input is still selected below.
            if not await self._call("turn_on", zone.entity_id):
                return
            zone = self.hass.states.get(zone.entity_id)
            if zone is None or zone.state != MediaPlayerState.ON:
                return
            powered_on = True
        wanted = self.source_name(link.source)
        if not is_playing(self._last_real.get(link.entity_id)):
            # The stream stopped while we were powering the zone on: undo it,
            # rather than leave the zone on its old input with nothing to stop it.
            if powered_on and MediaPlayerEntityFeature.TURN_OFF in features:
                await self._call("turn_off", zone.entity_id)
            return
        if (
            MediaPlayerEntityFeature.SELECT_SOURCE in features
            and zone.attributes.get(ATTR_INPUT_SOURCE) != wanted
        ):
            await self._call("select_source", zone.entity_id, source=wanted)

    @callback
    def _schedule_off(self, link: StreamerLink, seconds: float | None = None) -> None:
        self._cancel_off(link.zone)
        self._armed_zone[link.zone] = self._snapshot(self._zone_state(link))

        @callback
        def _fire(_now: Any) -> None:
            self._off_timers.pop(link.zone, None)
            self._armed_zone.pop(link.zone, None)
            self._spawn(self._async_auto_off(link))

        delay = link.auto_off_minutes * 60 if seconds is None else seconds
        self._off_timers[link.zone] = async_call_later(self.hass, delay, _fire)

    @callback
    def _cancel_off(self, zone: int) -> None:
        self._armed_zone.pop(zone, None)
        cancel = self._off_timers.pop(zone, None)
        if cancel is not None:
            cancel()

    async def _async_auto_off(self, link: StreamerLink) -> None:
        """Timer ran out: off only if still stopped and the zone is on that input.

        A streamer that went unavailable after it stopped (switched off at the
        wall, most often) counts as stopped: its last real state was a stop.
        """
        streamer = self.hass.states.get(link.entity_id)
        if streamer is not None and is_playing(streamer.state):
            return
        zone = self._zone_state(link)
        if zone is None or not self._on_linked_input(zone, link):
            return
        if MediaPlayerEntityFeature.TURN_OFF in features_of(zone):
            await self._call("turn_off", zone.entity_id)
