"""The Home Assistant side: what each button sends, and what happens on failure."""

from __future__ import annotations

from typing import Any
from unittest.mock import AsyncMock, patch

import pytest
from homeassistant.components.media_player import (
    BrowseMedia,
    MediaPlayerEntity,
    MediaPlayerEntityFeature,
    RepeatMode,
)
from homeassistant.config_entries import ConfigEntryState
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers import entity_registry as er
from pytest_homeassistant.common import (
    MockConfigEntry,
    async_mock_service,
)

from custom_components.audio_control import async_migrate_entry, dashboard_writer
from custom_components.audio_control.const import DOMAIN
from custom_components.audio_control.services import _get_manager_and_zone

from .test_linked_streamer import LINK, STREAMER, call, player_id, setup, zone_id

F = MediaPlayerEntityFeature


@pytest.fixture(autouse=True)
def _enable_custom_integrations(enable_custom_integrations: None) -> None:
    """Let HA load the integration from custom_components/."""


def rotel_cd() -> str:
    from rs232_protocol.profile_loader import load_builtin_profiles

    return next(n for n in load_builtin_profiles() if "RCD-1572" in n)


def answer(entry: MockConfigEntry, ok: bool) -> Any:
    return patch.object(
        entry.runtime_data, "async_send_command", new=AsyncMock(return_value=ok)
    )


# ─── Players (CD, Blu-ray) ───────────────────────────────────────────────────


@pytest.mark.parametrize(
    ("service", "command"),
    [
        ("media_play", "play"),
        ("media_pause", "pause"),
        ("media_stop", "stop"),
        ("media_next_track", "next_track"),
        ("media_previous_track", "prev_track"),
    ],
)
async def test_transport_buttons(
    hass: HomeAssistant, service: str, command: str
) -> None:
    entry = await setup(hass, profile=rotel_cd(), zones=1, sources=1, names={})
    zid = zone_id(hass, entry)
    entry.runtime_data.set_zone_power(1, True)
    await hass.async_block_till_done()
    with answer(entry, True) as send:
        await call(hass, service, zid)
    send.assert_awaited_once_with(command, zone=1)
    with answer(entry, False), pytest.raises(HomeAssistantError) as err:
        await call(hass, service, zid)
    assert err.value.translation_key == "command_failed"


async def test_power_on_failure_is_reported_and_rolled_back(
    hass: HomeAssistant,
) -> None:
    entry = await setup(hass)
    with answer(entry, False), pytest.raises(HomeAssistantError):
        await call(hass, "turn_on", zone_id(hass, entry))
    assert entry.runtime_data.zones[1].power is False


async def test_a_zone_that_no_longer_exists(hass: HomeAssistant) -> None:
    """Commands fail with a reason; the state properties must not raise."""
    entry = await setup(hass)
    zid = zone_id(hass, entry)
    entity = hass.data["media_player"].get_entity(zid)
    del entry.runtime_data.zones[1]
    entity.async_write_ha_state()
    state = hass.states.get(zid)
    assert state is not None
    assert state.state == "unavailable"
    assert (entity.state, entity.volume_level, entity.source) == (None, None, None)
    assert entity.is_volume_muted is None
    assert entity.extra_state_attributes == {}
    for command in (
        entity.async_turn_on(),
        entity.async_turn_off(),
        entity.async_set_volume_level(0.5),
        entity.async_volume_up(),
        entity.async_mute_volume(True),
        entity.async_select_source("Input 1"),
    ):
        with pytest.raises(HomeAssistantError) as err:
            await command
        assert err.value.translation_key == "not_valid_zone"


# ─── Combined "<room> player" ────────────────────────────────────────────────


ALL_MEDIA = (
    F.PLAY
    | F.PAUSE
    | F.STOP
    | F.NEXT_TRACK
    | F.PREVIOUS_TRACK
    | F.SEEK
    | F.SHUFFLE_SET
    | F.REPEAT_SET
    | F.CLEAR_PLAYLIST
    | F.BROWSE_MEDIA
    | F.PLAY_MEDIA
)


async def combined(hass: HomeAssistant, **attrs: Any) -> tuple[MockConfigEntry, str]:
    entry = await setup(hass, LINK)
    hass.states.async_set(
        STREAMER, "playing", {"supported_features": int(ALL_MEDIA), **attrs}
    )
    pid = player_id(hass, entry)
    assert pid is not None
    await call(hass, "turn_on", pid)
    return entry, pid


@pytest.mark.parametrize(
    ("service", "data"),
    [
        ("media_play", {}),
        ("media_pause", {}),
        ("media_stop", {}),
        ("media_next_track", {}),
        ("media_previous_track", {}),
        ("media_seek", {"seek_position": 12.0}),
        ("shuffle_set", {"shuffle": True}),
        ("repeat_set", {"repeat": RepeatMode.ALL}),
        ("clear_playlist", {}),
    ],
)
async def test_media_buttons_go_to_the_streamer(
    hass: HomeAssistant, service: str, data: dict[str, Any]
) -> None:
    _, pid = await combined(hass)
    entity = hass.data["media_player"].get_entity(pid)
    method = {
        "shuffle_set": "async_set_shuffle",
        "repeat_set": "async_set_repeat",
    }.get(service, f"async_{service}")
    calls = async_mock_service(hass, "media_player", service)
    await getattr(entity, method)(*data.values())
    assert [dict(c.data) for c in calls] == [{"entity_id": STREAMER, **data}]


async def test_room_buttons_go_to_the_amplifier(hass: HomeAssistant) -> None:
    entry, pid = await combined(hass)
    zone = entry.runtime_data.zones[1]
    await call(hass, "volume_set", pid, volume_level=0.5)
    level = zone.volume
    await call(hass, "volume_up", pid)
    await call(hass, "volume_down", pid)
    assert zone.volume == level
    await call(hass, "volume_mute", pid, is_volume_muted=True)
    assert zone.mute is True


async def test_combined_player_shows_what_the_streamer_plays(
    hass: HomeAssistant,
) -> None:
    media = {
        "media_content_id": "spotify:1",
        "media_content_type": "music",
        "media_title": "Song",
        "media_artist": "Band",
        "media_album_name": "Album",
        "media_duration": 200,
        "media_position": 10,
        "shuffle": True,
        "repeat": "all",
    }
    _, pid = await combined(hass, **media, entity_picture="/api/p.jpg")
    await hass.async_block_till_done()
    state = hass.states.get(pid)
    assert state is not None
    assert state.state == "playing"
    assert media.items() <= state.attributes.items()
    hass.states.async_set(STREAMER, "playing", {"repeat": "sideways"})
    await hass.async_block_till_done()
    state = hass.states.get(pid)
    assert state is not None
    assert state.attributes.get("repeat") is None


async def test_browsing_goes_to_the_streamer(hass: HomeAssistant) -> None:
    _, pid = await combined(hass)
    entity = hass.data["media_player"].get_entity(pid)
    with pytest.raises(HomeAssistantError) as err:
        await entity.async_browse_media()
    assert err.value.translation_key == "streamer_unavailable"

    library = BrowseMedia(
        title="Library",
        media_class="directory",
        media_content_id="",
        media_content_type="",
        can_play=False,
        can_expand=True,
    )

    class Streamer(MediaPlayerEntity):
        entity_id = STREAMER
        async_browse_media = AsyncMock(return_value=library)
        async_get_browse_image = AsyncMock(return_value=(b"img", "image/png"))
        async_search_media = AsyncMock(return_value="found")

    component = hass.data["media_player"]
    with patch.object(component, "get_entity", return_value=Streamer()):
        assert await entity.async_browse_media() is library
        assert await entity.async_get_browse_image("a", "b") == (b"img", "image/png")
        assert await entity.async_search_media("q") == "found"


# ─── Dashboard file ──────────────────────────────────────────────────────────


async def test_dashboard_card_matches_the_device(hass: HomeAssistant) -> None:
    def features(entry: MockConfigEntry) -> list[str]:
        card = dashboard_writer._zone_card(entry, 1, "media_player.x")
        return [f["type"] for f in card["features"]]

    amp = await setup(hass)
    assert features(amp) == ["media-player-volume-slider", "media-player-source"]
    player = await setup(hass, profile=rotel_cd(), zones=1, sources=1, names={})
    assert "media-player-playback" in features(player)
    assert "media-player-source" not in features(player)
    xia = await setup(
        hass, profile="AMC XIA100e / XIA150e", zones=1, sources=6, names={}
    )
    assert features(xia) == ["media-player-volume-buttons", "media-player-source"]


def test_unreadable_dashboard_is_left_alone(tmp_path: Any) -> None:
    (tmp_path / "x.yaml").mkdir()
    assert dashboard_writer._should_write(tmp_path / "x.yaml") is False


# ─── Setup, migration, services ──────────────────────────────────────────────


def entry_with(hass: HomeAssistant, **kwargs: Any) -> MockConfigEntry:
    entry = MockConfigEntry(domain=DOMAIN, title="Amp", **kwargs)
    entry.add_to_hass(hass)
    return entry


@pytest.mark.parametrize("profile", ["__custom__", "Gone"])
async def test_missing_profile_fails_setup(hass: HomeAssistant, profile: str) -> None:
    entry = entry_with(
        hass, data={"port": "demo", "device_profile": profile}, version=3
    )
    await hass.config_entries.async_setup(entry.entry_id)
    assert entry.state is ConfigEntryState.SETUP_ERROR


async def test_migration_keeps_entities(hass: HomeAssistant) -> None:
    entry = entry_with(
        hass,
        data={"port": "demo", "device_profile": "AMC X86 / X86i"},
        unique_id="rs232mz_/dev/ttyUSB0",
        version=1,
    )
    registry = er.async_get(hass)
    old = registry.async_get_or_create(
        "media_player", DOMAIN, f"rs232a_{entry.entry_id}_zone_1", config_entry=entry
    )
    current = registry.async_get_or_create(
        "media_player", DOMAIN, f"ac_{entry.entry_id}_zone_2", config_entry=entry
    )
    assert await async_migrate_entry(hass, entry)
    assert (entry.version, entry.unique_id) == (3, "ac_/dev/ttyUSB0")
    for entity, zone in ((old, 1), (current, 2)):
        migrated = registry.async_get(entity.entity_id)
        assert migrated is not None
        assert migrated.unique_id == f"ac_{entry.entry_id}_zone_{zone}"
    assert await async_migrate_entry(hass, entry)


async def test_entry_without_a_unique_id_migrates(hass: HomeAssistant) -> None:
    entry = entry_with(hass, data={"port": "demo"}, version=2)
    assert await async_migrate_entry(hass, entry)
    assert entry.version == 3


async def test_entry_from_a_newer_version_is_refused(hass: HomeAssistant) -> None:
    entry = entry_with(hass, data={}, version=4)
    assert not await async_migrate_entry(hass, entry)


async def test_removing_an_entry(hass: HomeAssistant) -> None:
    entry = await setup(hass)
    await hass.config_entries.async_remove(entry.entry_id)
    assert hass.config_entries.async_entries(DOMAIN) == []


async def test_services_after_the_amplifier_is_gone(hass: HomeAssistant) -> None:
    """A service registered for one entry can be called while it is down."""
    entry = await setup(hass)
    zid = zone_id(hass, entry)
    with (
        patch(
            "custom_components.audio_control.services._get_all_managers",
            return_value=[],
        ),
        pytest.raises(HomeAssistantError) as err,
    ):
        await hass.services.async_call(DOMAIN, "all_zones_off", {}, blocking=True)
    assert err.value.translation_key == "integration_unavailable"
    entry.runtime_data = None
    assert _get_manager_and_zone(hass, zid) == (None, None)
    combined_id = er.async_get(hass).async_get_or_create(
        "media_player",
        DOMAIN,
        f"ac_{entry.entry_id}_zone_1_player",
        config_entry=entry,
    )
    assert _get_manager_and_zone(hass, combined_id.entity_id) == (None, None)


async def test_tone_on_several_zones_reports_after_trying_all(
    hass: HomeAssistant, caplog: pytest.LogCaptureFixture
) -> None:
    entry = await setup(hass)
    for zone in (1, 2):
        entry.runtime_data.set_zone_power(zone, True)
    with answer(entry, False) as send, pytest.raises(HomeAssistantError):
        await hass.services.async_call(
            DOMAIN,
            "set_bass",
            {
                "entity_id": [zone_id(hass, entry, 1), zone_id(hass, entry, 2)],
                "level": 4,
            },
            blocking=True,
        )
    assert send.await_count == 2
    assert "also failed" in caplog.text
