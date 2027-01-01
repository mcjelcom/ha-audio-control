"""Linked streamers (2.1.0): a zone follows the streamer wired into one of its inputs.

The amplifier runs in demo mode (the real integration); the streamer is a fake
media player whose state the test sets, with its media services mocked so the
test can see exactly what the combined player forwards.
"""

from __future__ import annotations

from datetime import timedelta
from typing import Any
from unittest.mock import AsyncMock, patch

import pytest
from freezegun.api import FrozenDateTimeFactory
from homeassistant.components.media_player import (  # type: ignore[attr-defined]
    MediaPlayerEntityFeature,
)
from homeassistant.core import HomeAssistant, ServiceCall
from homeassistant.data_entry_flow import FlowResultType
from homeassistant.helpers import device_registry as dr
from homeassistant.helpers import entity_registry as er
from homeassistant.util import dt as dt_util
from pytest_homeassistant.common import (
    MockConfigEntry,
    async_fire_time_changed,
    async_mock_service,
)

from custom_components.audio_control import streamer_link
from custom_components.audio_control.const import (
    CONF_SOURCE_NAMES,
    CONF_STREAMERS,
    DOMAIN,
)
from custom_components.audio_control.streamer_link import (
    START_DELAY,
    StreamerLinker,
    links_from_options,
)

from .flows import link_streamer, open_page, submit_page

AMC = "AMC X86 / X86i"
STREAMER = "media_player.kitchen_cast"
NAMES = {str(i): f"Input {i}" for i in range(1, 9)} | {"3": "Streamer"}
STREAMER_FEATURES = int(
    MediaPlayerEntityFeature.PLAY
    | MediaPlayerEntityFeature.PAUSE
    | MediaPlayerEntityFeature.PLAY_MEDIA
    | MediaPlayerEntityFeature.NEXT_TRACK
)


@pytest.fixture(autouse=True)
def _enable_custom_integrations(enable_custom_integrations: None) -> None:
    """Let HA load the integration from custom_components/."""


class Clock:
    """The linker's monotonic clock, moved by hand (HA's timers don't move it)."""

    t = 1000.0

    def __call__(self) -> float:
        return self.t

    def advance(self, seconds: float) -> None:
        self.t += seconds


CLOCK = Clock()


@pytest.fixture(autouse=True)
def _clock(monkeypatch: pytest.MonkeyPatch) -> Clock:
    CLOCK.t = 1000.0
    monkeypatch.setattr(streamer_link, "_now", CLOCK)
    return CLOCK


def streamer(hass: HomeAssistant, state: str, **attrs: Any) -> None:
    hass.states.async_set(
        STREAMER, state, {"supported_features": STREAMER_FEATURES, **attrs}
    )


async def setup(
    hass: HomeAssistant,
    links: dict[str, Any] | None = None,
    *,
    profile: str = AMC,
    zones: int = 6,
    sources: int = 8,
    names: dict[str, str] | None = None,
    streamer_state: str | None = "idle",
) -> MockConfigEntry:
    options: dict[str, Any] = {CONF_SOURCE_NAMES: NAMES if names is None else names}
    if links is not None:
        options[CONF_STREAMERS] = links
    entry = MockConfigEntry(
        domain=DOMAIN,
        version=3,
        title=profile,
        data={
            "port": "demo",
            "device_profile": profile,
            "num_zones": zones,
            "num_sources": sources,
        },
        options=options,
    )
    entry.add_to_hass(hass)
    if streamer_state is not None:
        streamer(hass, streamer_state)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    return entry


def zone_id(hass: HomeAssistant, entry: MockConfigEntry, zone: int = 1) -> str:
    eid = er.async_get(hass).async_get_entity_id(
        "media_player", DOMAIN, f"ac_{entry.entry_id}_zone_{zone}"
    )
    assert eid is not None
    return eid


def player_id(hass: HomeAssistant, entry: MockConfigEntry, zone: int = 1) -> str | None:
    return er.async_get(hass).async_get_entity_id(
        "media_player", DOMAIN, f"ac_{entry.entry_id}_zone_{zone}_player"
    )


async def call(hass: HomeAssistant, service: str, entity_id: str, **data: Any) -> None:
    await hass.services.async_call(
        "media_player", service, {"entity_id": entity_id, **data}, blocking=True
    )
    await hass.async_block_till_done()


def zone(hass: HomeAssistant, entry: MockConfigEntry) -> tuple[str, str | None]:
    s = hass.states.get(zone_id(hass, entry))
    assert s is not None
    return s.state, s.attributes.get("source")


async def play(hass: HomeAssistant, **attrs: Any) -> None:
    """Streamer playing, and long enough to count as a start (START_DELAY)."""
    streamer(hass, "playing", **attrs)
    await hass.async_block_till_done()
    CLOCK.advance(START_DELAY.total_seconds() + 1)
    async_fire_time_changed(hass, dt_util.utcnow() + START_DELAY + timedelta(seconds=1))
    await hass.async_block_till_done()


LINK = {"1": {"entity_id": STREAMER, "source": 3, "auto_off_minutes": 0}}
LINK_OFF5 = {"1": {"entity_id": STREAMER, "source": 3, "auto_off_minutes": 5}}


# -- automatic switching -------------------------------------------------------


async def test_play_turns_zone_on_and_selects_input(hass: HomeAssistant) -> None:
    entry = await setup(hass, LINK)
    assert zone(hass, entry)[0] == "off"
    await play(hass)
    assert zone(hass, entry) == ("on", "Streamer")


async def test_play_moves_zone_from_another_input(hass: HomeAssistant) -> None:
    entry = await setup(hass, LINK)
    zid = zone_id(hass, entry)
    await call(hass, "turn_on", zid)
    await call(hass, "select_source", zid, source="Input 1")
    await play(hass)
    assert zone(hass, entry) == ("on", "Streamer")


async def test_does_not_fight_the_user(hass: HomeAssistant) -> None:
    """Zone turned off while the stream keeps going: it stays off."""
    entry = await setup(hass, LINK)
    await play(hass)
    await call(hass, "turn_off", zone_id(hass, entry))
    await play(hass, media_title="Next song")  # still playing, new track
    assert zone(hass, entry)[0] == "off"


async def test_unlinked_zone_untouched(hass: HomeAssistant) -> None:
    entry = await setup(hass, LINK)
    await play(hass)
    z2 = hass.states.get(zone_id(hass, entry, 2))
    assert z2 is not None
    assert z2.state == "off"


# -- automatic off -------------------------------------------------------------


async def _pause_and_wait(hass: HomeAssistant, minutes: float) -> None:
    streamer(hass, "paused")
    await hass.async_block_till_done()
    async_fire_time_changed(hass, dt_util.utcnow() + timedelta(minutes=minutes))
    await hass.async_block_till_done()


async def test_auto_off_after_the_delay(hass: HomeAssistant) -> None:
    entry = await setup(hass, LINK_OFF5)
    await play(hass)
    await _pause_and_wait(hass, 6)
    assert zone(hass, entry)[0] == "off"


async def test_auto_off_waits_for_the_delay(hass: HomeAssistant) -> None:
    entry = await setup(hass, LINK_OFF5)
    await play(hass)
    await _pause_and_wait(hass, 4)
    assert zone(hass, entry)[0] == "on"


async def test_auto_off_cancelled_by_playing_again(hass: HomeAssistant) -> None:
    entry = await setup(hass, LINK_OFF5)
    await play(hass)
    streamer(hass, "paused")
    await hass.async_block_till_done()
    await play(hass)
    async_fire_time_changed(hass, dt_util.utcnow() + timedelta(minutes=10))
    await hass.async_block_till_done()
    assert zone(hass, entry)[0] == "on"


async def test_auto_off_skipped_when_user_changed_input(hass: HomeAssistant) -> None:
    entry = await setup(hass, LINK_OFF5)
    await play(hass)
    streamer(hass, "paused")
    await hass.async_block_till_done()
    await call(hass, "select_source", zone_id(hass, entry), source="Input 1")
    async_fire_time_changed(hass, dt_util.utcnow() + timedelta(minutes=10))
    await hass.async_block_till_done()
    assert zone(hass, entry) == ("on", "Input 1")


async def test_auto_off_is_off_by_default(hass: HomeAssistant) -> None:
    entry = await setup(hass, LINK)
    await play(hass)
    await _pause_and_wait(hass, 120)
    assert zone(hass, entry)[0] == "on"


# -- combined player -----------------------------------------------------------


async def test_no_link_no_combined_player(hass: HomeAssistant) -> None:
    entry = await setup(hass)
    assert player_id(hass, entry) is None
    mps = [
        e
        for e in er.async_entries_for_config_entry(er.async_get(hass), entry.entry_id)
        if e.domain == "media_player"
    ]
    assert len(mps) == 6


async def test_combined_player_state_and_features(hass: HomeAssistant) -> None:
    entry = await setup(hass, LINK)
    pid = player_id(hass, entry)
    assert pid == "media_player.zone_1_player"
    s = hass.states.get(pid)
    assert s is not None
    assert s.state == "off"  # zone off
    features = MediaPlayerEntityFeature(s.attributes["supported_features"])
    for f in (
        MediaPlayerEntityFeature.TURN_ON,
        MediaPlayerEntityFeature.VOLUME_SET,
        MediaPlayerEntityFeature.PLAY,
        MediaPlayerEntityFeature.PLAY_MEDIA,
        MediaPlayerEntityFeature.NEXT_TRACK,
    ):
        assert f in features
    assert MediaPlayerEntityFeature.SELECT_SOURCE not in features

    await play(hass, media_title="So What", media_artist="Miles Davis")
    s = hass.states.get(pid)
    assert s is not None
    assert s.state == "playing"
    assert s.attributes["media_title"] == "So What"
    assert s.attributes["media_artist"] == "Miles Davis"
    z = hass.states.get(zone_id(hass, entry))
    assert z is not None
    assert s.attributes.get("volume_level") == z.attributes.get("volume_level")


async def test_combined_turn_on_selects_input_and_off_leaves_streamer(
    hass: HomeAssistant,
) -> None:
    entry = await setup(hass, LINK)
    pauses = async_mock_service(hass, "media_player", "media_pause")
    pid = player_id(hass, entry)
    assert pid is not None
    await call(hass, "turn_on", pid)
    assert zone(hass, entry) == ("on", "Streamer")
    await call(hass, "turn_off", pid)
    assert zone(hass, entry)[0] == "off"
    assert pauses == []  # the streamer may feed other zones


async def test_combined_play_media_forwards_to_streamer(hass: HomeAssistant) -> None:
    entry = await setup(hass, LINK)
    plays: list[ServiceCall] = async_mock_service(hass, "media_player", "play_media")
    pid = player_id(hass, entry)
    assert pid is not None
    # The mock replaces the play_media SERVICE (for every entity), so call the
    # combined player's method directly; its forward to the streamer hits the mock.
    entity = hass.data["media_player"].get_entity(pid)
    await entity.async_play_media("music", "radio:jazz")
    await hass.async_block_till_done()
    assert zone(hass, entry) == ("on", "Streamer")
    assert len(plays) == 1
    assert plays[0].data["entity_id"] in (STREAMER, [STREAMER])
    assert plays[0].data["media_content_id"] == "radio:jazz"


async def test_combined_volume_goes_to_the_zone(hass: HomeAssistant) -> None:
    entry = await setup(hass, LINK)
    pid = player_id(hass, entry)
    assert pid is not None
    await call(hass, "turn_on", pid)
    await call(hass, "volume_set", pid, volume_level=0.5)
    z = hass.states.get(zone_id(hass, entry))
    assert z is not None
    assert z.attributes["volume_level"] == pytest.approx(0.5, abs=0.05)


# -- options flow ----------------------------------------------------------------


async def test_renaming_rooms_keeps_the_links(hass: HomeAssistant) -> None:
    entry = await setup(hass, LINK)
    result = await submit_page(hass, entry, "zones", {"zone_1": "Kitchen"})
    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert entry.options[CONF_STREAMERS] == LINK


async def test_options_streamer_page_saves_a_link(hass: HomeAssistant) -> None:
    entry = await setup(hass)
    result = await link_streamer(
        hass, entry, 2, {"streamer": STREAMER, "streamer_input": "3", "auto_off": 10}
    )
    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert entry.options[CONF_STREAMERS] == {
        "2": {"entity_id": STREAMER, "source": 3, "auto_off_minutes": 10}
    }


async def test_options_clearing_the_streamer_unlinks_only_that_room(
    hass: HomeAssistant,
) -> None:
    other = {"entity_id": "media_player.other", "source": 2, "auto_off_minutes": 0}
    entry = await setup(hass, {**LINK, "2": other})
    await link_streamer(hass, entry, 1, {"streamer_input": "3"})
    assert entry.options[CONF_STREAMERS] == {"2": other}


async def test_options_room_picker_shows_what_is_linked(hass: HomeAssistant) -> None:
    entry = await setup(hass, LINK)
    streamer(hass, "idle")
    result = await open_page(hass, entry, "streamers")
    marker = next(iter(result["data_schema"].schema))
    labels = [
        o["label"] for o in result["data_schema"].schema[marker].config["options"]
    ]
    assert "Streamer)" in labels[0]
    assert labels[1].endswith("no streamer")


async def test_options_rejects_a_zone_as_streamer(hass: HomeAssistant) -> None:
    entry = await setup(hass)
    result = await link_streamer(
        hass, entry, 1, {"streamer": zone_id(hass, entry, 2), "streamer_input": "3"}
    )
    assert result["type"] is FlowResultType.FORM
    assert result["errors"] == {"streamer": "streamer_is_zone"}


async def test_options_requires_an_input(hass: HomeAssistant) -> None:
    entry = await setup(hass)
    result = await link_streamer(hass, entry, 1, {"streamer": STREAMER})
    assert result["errors"] == {"streamer_input": "input_required"}


def test_malformed_links_are_ignored() -> None:
    links = links_from_options(
        {
            CONF_STREAMERS: {
                "1": {"entity_id": STREAMER, "source": 3},
                "x": {"entity_id": STREAMER, "source": 3},
                "2": {"entity_id": "switch.not_a_player", "source": 1},
                "3": {"source": 1},
                "4": "garbage",
            }
        }
    )
    assert list(links) == [1]
    assert links[1].auto_off_minutes == 0


# -- review findings (2026-11-29, 4-model review) ------------------------------


async def _user_turns_off_while_playing(hass: HomeAssistant) -> MockConfigEntry:
    entry = await setup(hass, LINK)
    await play(hass)
    await call(hass, "turn_off", zone_id(hass, entry))
    return entry


async def test_buffering_between_tracks_is_not_a_start(hass: HomeAssistant) -> None:
    entry = await _user_turns_off_while_playing(hass)
    streamer(hass, "buffering")
    await hass.async_block_till_done()
    await play(hass)
    assert zone(hass, entry)[0] == "off"


async def test_unavailable_blip_is_not_a_start(hass: HomeAssistant) -> None:
    entry = await _user_turns_off_while_playing(hass)
    streamer(hass, "unavailable")
    await hass.async_block_till_done()
    await play(hass)
    assert zone(hass, entry)[0] == "off"


async def test_first_state_after_restart_is_not_a_start(hass: HomeAssistant) -> None:
    """The streamer's integration loads after ours, already playing."""
    entry = await setup(hass, LINK, streamer_state=None)
    await play(hass)
    assert zone(hass, entry)[0] == "off"


async def test_resume_after_a_blip_still_follows(hass: HomeAssistant) -> None:
    entry = await setup(hass, LINK)
    streamer(hass, "paused")
    await hass.async_block_till_done()
    streamer(hass, "unavailable")
    await hass.async_block_till_done()
    await play(hass)
    assert zone(hass, entry) == ("on", "Streamer")


async def test_tone_service_on_the_device_ignores_the_combined_player(
    hass: HomeAssistant,
) -> None:
    """A device target used to pick up the "<zone> player" and fail not_valid_zone."""
    entry = await setup(hass, LINK)
    for z in range(1, 7):  # AMC rejects tone changes on an off zone
        await call(hass, "turn_on", zone_id(hass, entry, z))
    zid = zone_id(hass, entry)
    reg = er.async_get(hass).async_get(zid)
    assert reg is not None
    assert reg.device_id is not None
    await hass.services.async_call(
        DOMAIN, "set_bass", {"device_id": reg.device_id, "level": 0}, blocking=True
    )


async def test_unlinking_removes_the_combined_player(hass: HomeAssistant) -> None:
    entry = await setup(hass, LINK)
    assert player_id(hass, entry) is not None
    hass.config_entries.async_update_entry(
        entry, options={**entry.options, CONF_STREAMERS: {}}
    )
    await hass.async_block_till_done()
    assert player_id(hass, entry) is None


async def test_combined_player_on_another_input_is_not_playing(
    hass: HomeAssistant,
) -> None:
    entry = await setup(hass, LINK)
    pid = player_id(hass, entry)
    assert pid is not None
    await play(hass, media_title="Elsewhere")
    await call(hass, "select_source", zone_id(hass, entry), source="Input 1")
    s = hass.states.get(pid)
    assert s is not None
    assert s.state == "on"
    assert "media_title" not in s.attributes


async def test_auto_off_cancelled_by_moving_away_and_back(hass: HomeAssistant) -> None:
    entry = await setup(hass, LINK_OFF5)
    await play(hass)
    streamer(hass, "paused")
    await hass.async_block_till_done()
    zid = zone_id(hass, entry)
    await call(hass, "select_source", zid, source="Input 1")
    await call(hass, "select_source", zid, source="Streamer")
    async_fire_time_changed(hass, dt_util.utcnow() + timedelta(minutes=10))
    await hass.async_block_till_done()
    assert zone(hass, entry) == ("on", "Streamer")


async def test_resume_really_cancels_the_first_timer(
    hass: HomeAssistant, freezer: FrozenDateTimeFactory
) -> None:
    """Pause, resume, pause again: only the SECOND timer may turn the zone off."""
    entry = await setup(hass, LINK_OFF5)
    await play(hass)
    streamer(hass, "paused")  # timer 1 at t+5
    await hass.async_block_till_done()
    await play(hass)  # must cancel timer 1
    freezer.tick(timedelta(minutes=4))
    async_fire_time_changed(hass)
    await hass.async_block_till_done()
    streamer(hass, "paused")  # timer 2 at t+9
    await hass.async_block_till_done()
    freezer.tick(timedelta(minutes=2))  # t+6: timer 1 would fire now
    async_fire_time_changed(hass)
    await hass.async_block_till_done()
    assert zone(hass, entry)[0] == "on"
    freezer.tick(timedelta(minutes=4))  # t+10: timer 2 fires
    async_fire_time_changed(hass)
    await hass.async_block_till_done()
    assert zone(hass, entry)[0] == "off"


async def _fresh_linker(hass: HomeAssistant, entry: MockConfigEntry) -> StreamerLinker:
    """What a reload/restart does: a new linker starting against the live states.

    (Reloading the demo entry itself resets its zones to off, which would make
    these tests pass for the wrong reason.)
    """
    names = {int(k): v for k, v in NAMES.items()}
    linker = StreamerLinker(hass, entry, names, num_sources=8, num_zones=6)
    linker.async_start()
    return linker


async def test_auto_off_survives_a_reload(hass: HomeAssistant) -> None:
    entry = await setup(hass, LINK_OFF5)
    zid = zone_id(hass, entry)
    await call(hass, "turn_on", zid)
    await call(hass, "select_source", zid, source="Streamer")
    # Stopped without a counted play, so the running linker has armed nothing.
    streamer(hass, "paused")
    await hass.async_block_till_done()
    linker = await _fresh_linker(hass, entry)
    try:
        assert zone(hass, entry) == ("on", "Streamer")  # not vacuous
        async_fire_time_changed(hass, dt_util.utcnow() + timedelta(minutes=6))
        await hass.async_block_till_done()
        assert zone(hass, entry)[0] == "off"
    finally:
        linker.async_stop()


async def test_amp_without_power_command_still_gets_its_input(
    hass: HomeAssistant,
) -> None:
    """AMC XIA100e has no power_on: follow must still select the input, quietly."""
    xia_names = {"1": "Aux", "2": "Streamer", "3": "Tuner"}
    entry = await setup(
        hass,
        {"1": {"entity_id": STREAMER, "source": 2}},
        profile="AMC XIA100e / XIA150e",
        zones=1,
        sources=6,
        names=xia_names,
    )
    await play(hass)
    # The demo XIA reports its zone "off" (no power control), and HA hides the
    # source attribute of an off player: check the amplifier's own state.
    assert entry.runtime_data.zones[1].source == 2


async def test_options_error_keeps_what_was_typed(hass: HomeAssistant) -> None:
    entry = await setup(hass)
    zone_2 = zone_id(hass, entry, 2)
    result = await link_streamer(
        hass, entry, 1, {"streamer": zone_2, "streamer_input": "3", "auto_off": 7}
    )
    suggested = {
        str(k): (k.description or {}).get("suggested_value")
        for k in result["data_schema"].schema
    }
    assert suggested == {"streamer": zone_2, "streamer_input": "3", "auto_off": 7}


@pytest.mark.parametrize("name", ["Streamer", "streamer"])
async def test_options_rejects_a_shared_input_name(
    hass: HomeAssistant, name: str
) -> None:
    """Names are compared without case, like source selection does."""
    entry = await setup(hass, names={**NAMES, "5": name})
    result = await link_streamer(
        hass, entry, 1, {"streamer": STREAMER, "streamer_input": "3"}
    )
    assert result["errors"] == {"streamer_input": "input_name_not_unique"}


async def test_combined_turn_off_sends_nothing_to_the_streamer(
    hass: HomeAssistant,
) -> None:
    entry = await setup(hass, LINK)
    mocks = [
        async_mock_service(hass, "media_player", svc)
        for svc in ("media_pause", "media_stop", "media_play_pause")
    ]
    pid = player_id(hass, entry)
    assert pid is not None
    await call(hass, "turn_on", pid)
    await call(hass, "turn_off", pid)
    assert all(m == [] for m in mocks)
    s = hass.states.get(STREAMER)
    assert s is not None
    assert s.state == "idle"  # untouched


def test_links_outside_the_input_range_are_ignored() -> None:
    links = links_from_options(
        {CONF_STREAMERS: {"1": {"entity_id": STREAMER, "source": 9}}}, num_sources=8
    )
    assert links == {}


# -- second review round (2026-11-29) --------------------------------------------


async def test_a_short_announcement_does_not_switch_the_zone(
    hass: HomeAssistant,
) -> None:
    """A chime or TTS on the streamer plays for a moment: leave the zone alone."""
    entry = await setup(hass, LINK)
    zid = zone_id(hass, entry)
    await call(hass, "turn_on", zid)
    await call(hass, "select_source", zid, source="Input 1")  # watching TV
    streamer(hass, "playing")
    await hass.async_block_till_done()
    streamer(hass, "idle")  # 1 s later
    await hass.async_block_till_done()
    async_fire_time_changed(hass, dt_util.utcnow() + timedelta(seconds=10))
    await hass.async_block_till_done()
    assert zone(hass, entry) == ("on", "Input 1")


async def test_zone_blip_keeps_the_auto_off(hass: HomeAssistant) -> None:
    entry = await setup(hass, LINK_OFF5)
    await play(hass)
    streamer(hass, "paused")
    await hass.async_block_till_done()
    zid = zone_id(hass, entry)
    before = hass.states.get(zid)
    assert before is not None
    hass.states.async_set(zid, "unavailable")  # serial reconnect
    await hass.async_block_till_done()
    hass.states.async_set(zid, before.state, before.attributes)
    await hass.async_block_till_done()
    async_fire_time_changed(hass, dt_util.utcnow() + timedelta(minutes=6))
    await hass.async_block_till_done()
    assert zone(hass, entry)[0] == "off"


async def test_volume_change_keeps_the_auto_off(hass: HomeAssistant) -> None:
    entry = await setup(hass, LINK_OFF5)
    await play(hass)
    streamer(hass, "paused")
    await hass.async_block_till_done()
    await call(hass, "volume_set", zone_id(hass, entry), volume_level=0.4)
    async_fire_time_changed(hass, dt_util.utcnow() + timedelta(minutes=6))
    await hass.async_block_till_done()
    assert zone(hass, entry)[0] == "off"


async def test_unavailable_streamer_never_cuts_the_music(hass: HomeAssistant) -> None:
    """A Cast speaker can drop off Wi-Fi and keep playing: no auto-off from a blip."""
    entry = await setup(hass, LINK_OFF5)
    await play(hass)
    streamer(hass, "unavailable")
    await hass.async_block_till_done()
    async_fire_time_changed(hass, dt_util.utcnow() + timedelta(minutes=10))
    await hass.async_block_till_done()
    assert zone(hass, entry) == ("on", "Streamer")


async def test_combined_player_is_its_own_device(hass: HomeAssistant) -> None:
    """So an area target doesn't reach the zone twice (double volume step)."""
    entry = await setup(hass, LINK)
    registry = er.async_get(hass)
    pid = player_id(hass, entry)
    assert pid is not None
    player = registry.async_get(pid)
    zone_reg = registry.async_get(zone_id(hass, entry))
    assert player is not None
    assert zone_reg is not None
    assert player.device_id != zone_reg.device_id
    device = dr.async_get(hass).async_get(player.device_id or "")
    assert device is not None
    assert device.name == "Zone 1 player"
    assert device.via_device_id == zone_reg.device_id


async def test_unlinking_removes_the_player_device(hass: HomeAssistant) -> None:
    entry = await setup(hass, LINK)
    devices = dr.async_get(hass)
    ident = (DOMAIN, f"{entry.entry_id}_zone_1_player")

    def player_devices() -> list[dr.DeviceEntry]:
        return [
            d
            for d in dr.async_entries_for_config_entry(devices, entry.entry_id)
            if ident in d.identifiers
        ]

    assert len(player_devices()) == 1
    hass.config_entries.async_update_entry(
        entry, options={**entry.options, CONF_STREAMERS: {}}
    )
    await hass.async_block_till_done()
    assert player_devices() == []


async def test_combined_turn_on_without_power_command_sends_no_power(
    hass: HomeAssistant,
) -> None:
    xia_names = {"1": "Aux", "2": "Streamer", "3": "Tuner"}
    entry = await setup(
        hass,
        {"1": {"entity_id": STREAMER, "source": 2}},
        profile="AMC XIA100e / XIA150e",
        zones=1,
        sources=6,
        names=xia_names,
    )
    pid = player_id(hass, entry)
    assert pid is not None
    await call(hass, "turn_on", pid)  # must not raise or send power_on
    assert entry.runtime_data.zones[1].source == 2


def test_links_with_a_shared_input_name_are_ignored_at_runtime() -> None:
    names = {1: "TV", 2: "Streamer", 3: "streamer"}
    links = links_from_options(
        {CONF_STREAMERS: {"1": {"entity_id": STREAMER, "source": 2}}},
        num_sources=3,
        num_zones=6,
        source_names=names,
    )
    assert links == {}


def test_links_for_zones_that_dont_exist_are_ignored() -> None:
    links = links_from_options(
        {CONF_STREAMERS: {"9": {"entity_id": STREAMER, "source": 1}}},
        num_sources=8,
        num_zones=6,
    )
    assert links == {}


# -- third review round (2026-11-29) ---------------------------------------------


async def test_short_gap_between_tracks_is_not_a_start(hass: HomeAssistant) -> None:
    """playing -> idle (a moment) -> playing: the zone the user turned off stays off."""
    entry = await setup(hass, LINK)
    await play(hass)
    await call(hass, "turn_off", zone_id(hass, entry))
    streamer(hass, "idle")
    await hass.async_block_till_done()
    await play(hass)
    assert zone(hass, entry)[0] == "off"


async def test_blip_during_the_start_delay_keeps_the_start(hass: HomeAssistant) -> None:
    entry = await setup(hass, LINK)
    streamer(hass, "playing")
    await hass.async_block_till_done()
    streamer(hass, "unavailable")  # re-announce right after starting
    await hass.async_block_till_done()
    async_fire_time_changed(hass, dt_util.utcnow() + START_DELAY + timedelta(seconds=1))
    await hass.async_block_till_done()
    assert zone(hass, entry)[0] == "off"  # undecided while unavailable
    streamer(hass, "playing")  # back: the start counts
    await hass.async_block_till_done()
    assert zone(hass, entry) == ("on", "Streamer")


async def test_user_change_during_the_start_delay_wins(hass: HomeAssistant) -> None:
    entry = await setup(hass, LINK)
    zid = zone_id(hass, entry)
    await call(hass, "turn_on", zid)
    await call(hass, "select_source", zid, source="Input 2")
    streamer(hass, "playing")
    await hass.async_block_till_done()
    await call(hass, "select_source", zid, source="Input 1")  # within 3 s
    async_fire_time_changed(hass, dt_util.utcnow() + START_DELAY + timedelta(seconds=1))
    await hass.async_block_till_done()
    assert zone(hass, entry) == ("on", "Input 1")


async def test_follow_waits_for_an_unavailable_amp(hass: HomeAssistant) -> None:
    entry = await setup(hass, LINK)
    zid = zone_id(hass, entry)
    before = hass.states.get(zid)
    assert before is not None
    hass.states.async_set(zid, "unavailable")  # serial reconnecting
    await hass.async_block_till_done()
    await play(hass)
    hass.states.async_set(zid, before.state, before.attributes)  # back
    await hass.async_block_till_done()
    assert zone(hass, entry) == ("on", "Streamer")


async def test_announcement_through_the_combined_player_keeps_the_input(
    hass: HomeAssistant,
) -> None:
    entry = await setup(hass, LINK)
    async_mock_service(hass, "media_player", "play_media")
    zid = zone_id(hass, entry)
    await call(hass, "turn_on", zid)
    await call(hass, "select_source", zid, source="Input 1")
    pid = player_id(hass, entry)
    assert pid is not None
    entity = hass.data["media_player"].get_entity(pid)
    await entity.async_play_media("music", "media-source://tts/x", announce=True)
    await hass.async_block_till_done()
    assert zone(hass, entry) == ("on", "Input 1")


async def test_renaming_a_linked_input_to_a_shared_name_is_refused(
    hass: HomeAssistant,
) -> None:
    entry = await setup(hass, LINK)
    result = await submit_page(
        hass, entry, "inputs", {"source_5": "streamer"}
    )  # input 3 is "Streamer"
    assert result["type"] is FlowResultType.FORM
    assert result["errors"] == {
        "source_3": "input_name_not_unique",
        "source_5": "input_name_not_unique",
    }


async def test_an_invalid_link_keeps_its_player(hass: HomeAssistant) -> None:
    """Stored but invalid (shared name) is not "removed": keep area, name, id."""
    entry = await setup(hass, LINK)
    assert player_id(hass, entry) is not None
    hass.config_entries.async_update_entry(
        entry,
        options={**entry.options, CONF_SOURCE_NAMES: {**NAMES, "5": "Streamer"}},
    )
    await hass.async_block_till_done()
    assert player_id(hass, entry) is not None


# -- fourth review round (2026-11-29) --------------------------------------------


async def test_resume_after_a_real_gap_follows_again(hass: HomeAssistant) -> None:
    """playing -> idle (> START_DELAY) -> playing is a new start."""
    entry = await setup(hass, LINK)
    await play(hass)
    await call(hass, "turn_off", zone_id(hass, entry))
    streamer(hass, "idle")
    await hass.async_block_till_done()
    CLOCK.advance(60)
    await play(hass)
    assert zone(hass, entry) == ("on", "Streamer")


async def test_a_stutter_right_after_a_start_still_follows(hass: HomeAssistant) -> None:
    """idle -> playing -> idle (1 s) -> playing: the start must not be lost."""
    entry = await setup(hass, LINK)
    streamer(hass, "playing")
    await hass.async_block_till_done()
    CLOCK.advance(1)
    streamer(hass, "idle")
    await hass.async_block_till_done()
    CLOCK.advance(1)
    await play(hass)
    assert zone(hass, entry) == ("on", "Streamer")


async def test_tts_on_the_streamer_does_not_switch(hass: HomeAssistant) -> None:
    entry = await setup(hass, LINK)
    zid = zone_id(hass, entry)
    await call(hass, "turn_on", zid)
    await call(hass, "select_source", zid, source="Input 1")
    await play(hass, media_content_id="media-source://tts/google_translate?message=x")
    assert zone(hass, entry) == ("on", "Input 1")


async def test_user_change_while_a_start_is_pending_wins(hass: HomeAssistant) -> None:
    entry = await setup(hass, LINK)
    zid = zone_id(hass, entry)
    await call(hass, "turn_on", zid)
    await call(hass, "select_source", zid, source="Input 2")
    streamer(hass, "playing")
    await hass.async_block_till_done()
    streamer(hass, "unavailable")
    await hass.async_block_till_done()
    async_fire_time_changed(hass, dt_util.utcnow() + START_DELAY + timedelta(seconds=1))
    await hass.async_block_till_done()  # pending
    await call(hass, "select_source", zid, source="Input 1")  # the user, meanwhile
    streamer(hass, "playing")
    await hass.async_block_till_done()
    assert zone(hass, entry) == ("on", "Input 1")


async def test_reload_does_not_arm_for_a_streamer_that_is_merely_on(
    hass: HomeAssistant,
) -> None:
    """TV apps report "on" while showing something: not a stop to time from."""
    entry = await setup(hass, LINK_OFF5, streamer_state="on")
    zid = zone_id(hass, entry)
    await call(hass, "turn_on", zid)
    await call(hass, "select_source", zid, source="Streamer")
    linker = await _fresh_linker(hass, entry)
    try:
        async_fire_time_changed(hass, dt_util.utcnow() + timedelta(minutes=10))
        await hass.async_block_till_done()
        assert zone(hass, entry) == ("on", "Streamer")
    finally:
        linker.async_stop()


async def test_streamer_loading_after_us_still_rearms(hass: HomeAssistant) -> None:
    entry = await setup(hass, LINK_OFF5)
    zid = zone_id(hass, entry)
    await call(hass, "turn_on", zid)
    await call(hass, "select_source", zid, source="Streamer")
    streamer(hass, "unavailable")  # its integration isn't up yet
    assert await hass.config_entries.async_reload(entry.entry_id)
    await hass.async_block_till_done()
    await call(hass, "turn_on", zid)
    await call(hass, "select_source", zid, source="Streamer")
    streamer(hass, "paused")  # first real state, after us
    await hass.async_block_till_done()
    async_fire_time_changed(hass, dt_util.utcnow() + timedelta(minutes=6))
    await hass.async_block_till_done()
    assert zone(hass, entry)[0] == "off"


async def test_a_streamer_gone_after_a_stop_counts_as_stopped(
    hass: HomeAssistant,
) -> None:
    """Paused, then switched off at the wall (unavailable): the zone still turns off."""
    entry = await setup(hass, LINK_OFF5)
    await play(hass)
    streamer(hass, "paused")  # real stop: armed
    await hass.async_block_till_done()
    streamer(hass, "unavailable")
    await hass.async_block_till_done()
    async_fire_time_changed(hass, dt_util.utcnow() + timedelta(minutes=6))
    await hass.async_block_till_done()
    assert zone(hass, entry)[0] == "off"


async def test_rename_page_tolerates_malformed_stored_links(
    hass: HomeAssistant,
) -> None:
    entry = await setup(hass, {"1": "garbage", **LINK})
    result = await submit_page(hass, entry, "zones", {"zone_1": "Kitchen"})
    assert result["type"] is FlowResultType.CREATE_ENTRY
    await hass.async_block_till_done()
    result = await open_page(hass, entry, "streamers")
    assert result["type"] is FlowResultType.FORM


# -- final review (2026-11-29) ---------------------------------------------------


async def test_a_brief_play_does_not_lose_the_auto_off(hass: HomeAssistant) -> None:
    """paused -> playing (1 s, e.g. a Spotify hand-off) -> paused: still turns off."""
    entry = await setup(hass, LINK_OFF5)
    await play(hass)
    streamer(hass, "paused")
    await hass.async_block_till_done()
    streamer(hass, "playing")  # cancels the timer
    await hass.async_block_till_done()
    CLOCK.advance(1)
    streamer(hass, "paused")  # must arm again
    await hass.async_block_till_done()
    async_fire_time_changed(hass, dt_util.utcnow() + timedelta(minutes=6))
    await hass.async_block_till_done()
    assert zone(hass, entry)[0] == "off"


async def test_reload_counts_from_the_users_last_zone_change(
    hass: HomeAssistant, freezer: FrozenDateTimeFactory
) -> None:
    """Idle for 2 h, the user just put the zone on the input: not off a second later."""
    entry = await setup(hass, LINK_OFF5)
    streamer(hass, "paused")
    await hass.async_block_till_done()
    freezer.tick(timedelta(hours=2))
    zid = zone_id(hass, entry)
    await call(hass, "turn_on", zid)
    await call(hass, "select_source", zid, source="Streamer")
    linker = await _fresh_linker(hass, entry)
    try:
        freezer.tick(timedelta(minutes=1))
        async_fire_time_changed(hass)
        await hass.async_block_till_done()
        assert zone(hass, entry) == ("on", "Streamer")
        freezer.tick(timedelta(minutes=5))
        async_fire_time_changed(hass)
        await hass.async_block_till_done()
        assert zone(hass, entry)[0] == "off"
    finally:
        linker.async_stop()


async def test_music_right_after_an_announcement_still_starts(
    hass: HomeAssistant,
) -> None:
    """A TTS clip's stop is not a between-tracks gap for the music that follows."""
    entry = await setup(hass, LINK)
    tts = "media-source://tts/google_translate?message=dinner"
    await play(hass, media_content_id=tts)  # 4 s of TTS: no start
    assert zone(hass, entry)[0] == "off"
    streamer(hass, "idle")
    await hass.async_block_till_done()
    CLOCK.advance(1)
    await play(hass, media_content_id="spotify:track:x")
    assert zone(hass, entry) == ("on", "Streamer")


# -- timing and failure edges ----------------------------------------------------


def _linker_of(hass: HomeAssistant, entry: MockConfigEntry) -> StreamerLinker:
    names = {int(k): v for k, v in NAMES.items()}
    return StreamerLinker(hass, entry, names, num_sources=8, num_zones=6)


def test_links_that_are_not_a_mapping_are_ignored() -> None:
    assert links_from_options({CONF_STREAMERS: ["x"]}) == {}
    assert streamer_link.is_announcement(None) is False


async def test_unreadable_features_mean_no_features(hass: HomeAssistant) -> None:
    hass.states.async_set("media_player.odd", "on", {"supported_features": "many"})
    state = hass.states.get("media_player.odd")
    assert state is not None
    assert streamer_link.features_of(state) == 0


async def test_one_of_our_own_zones_is_not_a_streamer(hass: HomeAssistant) -> None:
    """Zone 1 fed by zone 2 would loop."""
    entry = await setup(hass)
    own = {"1": {"entity_id": zone_id(hass, entry, 2), "source": 3}}
    hass.config_entries.async_update_entry(
        entry, options={**entry.options, CONF_STREAMERS: own}
    )
    assert _linker_of(hass, entry).links == {}


async def test_follow_waits_for_an_amp_that_is_reconnecting(
    hass: HomeAssistant,
) -> None:
    entry = await setup(hass, LINK)
    zid = zone_id(hass, entry)
    before = hass.states.get(zid)
    assert before is not None
    hass.states.async_set(zid, "unavailable")
    await hass.async_block_till_done()
    await play(hass)
    assert entry.runtime_data.zones[1].power is False
    hass.states.async_set(zid, before.state, before.attributes)
    await hass.async_block_till_done()
    assert zone(hass, entry) == ("on", "Streamer")


async def test_amp_back_during_the_start_delay_still_follows(
    hass: HomeAssistant,
) -> None:
    """The zone coming back is not the user changing it."""
    entry = await setup(hass, LINK)
    zid = zone_id(hass, entry)
    before = hass.states.get(zid)
    assert before is not None
    hass.states.async_set(zid, "unavailable")
    streamer(hass, "playing")
    await hass.async_block_till_done()
    hass.states.async_set(zid, before.state, before.attributes)
    await hass.async_block_till_done()
    async_fire_time_changed(hass, dt_util.utcnow() + START_DELAY * 2)
    await hass.async_block_till_done()
    assert zone(hass, entry) == ("on", "Streamer")


async def test_auto_off_armed_while_the_amp_was_away(hass: HomeAssistant) -> None:
    entry = await setup(hass, LINK_OFF5)
    await play(hass)
    zid = zone_id(hass, entry)
    before = hass.states.get(zid)
    assert before is not None
    hass.states.async_set(zid, "unavailable")
    streamer(hass, "paused")
    await hass.async_block_till_done()
    hass.states.async_set(zid, before.state, before.attributes)
    await hass.async_block_till_done()
    async_fire_time_changed(hass, dt_util.utcnow() + timedelta(minutes=6))
    await hass.async_block_till_done()
    assert zone(hass, entry)[0] == "off"


@pytest.mark.parametrize("missing", [True, False])
async def test_auto_off_leaves_a_zone_that_is_gone_or_playing(
    hass: HomeAssistant, missing: bool
) -> None:
    entry = await setup(hass, LINK_OFF5)
    await play(hass)
    linker = _linker_of(hass, entry)
    with patch.object(linker, "_call") as sent:
        if missing:
            streamer(hass, "paused")
            hass.states.async_remove(zone_id(hass, entry))
            assert linker._snapshot(linker._zone_state(linker.links[1])) == (
                "unavailable",
                None,
            )
        await linker._async_auto_off(linker.links[1])
    sent.assert_not_called()


async def test_power_on_failure_sends_nothing_more(
    hass: HomeAssistant, caplog: pytest.LogCaptureFixture
) -> None:
    entry = await setup(hass, LINK)
    with patch.object(
        entry.runtime_data, "async_send_command", AsyncMock(return_value=False)
    ) as send:
        await play(hass)
    assert [c.args[0] for c in send.await_args_list] == ["power_on"]
    assert "turn_on on" in caplog.text
    assert zone(hass, entry)[0] == "off"


@pytest.mark.parametrize(
    ("zone_after", "expected"),
    [
        ("off", ["turn_on"]),  # the amp did not come on
        ("on", ["turn_on", "turn_off"]),  # the stream stopped meanwhile: undo
    ],
)
async def test_things_change_while_the_amp_powers_on(
    hass: HomeAssistant, zone_after: str, expected: list[str]
) -> None:
    entry = await setup(hass, LINK)
    linker = _linker_of(hass, entry)
    link = linker.links[1]
    linker._last_real[STREAMER] = "playing"
    sent: list[str] = []

    async def call_service(service: str, entity_id: str, **_: Any) -> bool:
        sent.append(service)
        state = hass.states.get(entity_id)
        assert state is not None
        hass.states.async_set(entity_id, zone_after, state.attributes)
        linker._last_real[STREAMER] = "paused"
        return True

    with patch.object(linker, "_call", call_service):
        await linker._async_follow_inner(link)
    assert sent == expected


async def test_our_own_follow_does_not_disarm_the_auto_off(
    hass: HomeAssistant,
) -> None:
    """Stopped while the amp was still switching: auto-off must survive that."""
    entry = await setup(hass, LINK_OFF5)
    linker = _linker_of(hass, entry)
    linker.async_start()
    try:
        linker._following.add(1)
        linker._schedule_off(linker.links[1])
        await call(hass, "turn_on", zone_id(hass, entry))
        await call(hass, "select_source", zone_id(hass, entry), source="Streamer")
        linker._following.clear()
        async_fire_time_changed(hass, dt_util.utcnow() + timedelta(minutes=6))
        await hass.async_block_till_done()
        assert zone(hass, entry)[0] == "off"
    finally:
        linker.async_stop()


async def test_picker_survives_a_broken_stored_input(hass: HomeAssistant) -> None:
    broken = {"1": {"entity_id": STREAMER, "source": "x"}}
    entry = await setup(hass, broken)
    result = await open_page(hass, entry, "streamers")
    assert result["type"] is FlowResultType.FORM


async def test_auto_off_rearms_when_the_amp_appears_after_a_restart(
    hass: HomeAssistant,
) -> None:
    entry = await setup(hass, LINK_OFF5)
    zid = zone_id(hass, entry)
    await call(hass, "turn_on", zid)
    await call(hass, "select_source", zid, source="Streamer")
    before = hass.states.get(zid)
    assert before is not None
    hass.states.async_set(zid, "unavailable")
    await hass.async_block_till_done()
    linker = await _fresh_linker(hass, entry)
    try:
        hass.states.async_set(zid, before.state, before.attributes)
        await hass.async_block_till_done()
        async_fire_time_changed(hass, dt_util.utcnow() + timedelta(minutes=6))
        await hass.async_block_till_done()
        assert zone(hass, entry)[0] == "off"
    finally:
        linker.async_stop()
