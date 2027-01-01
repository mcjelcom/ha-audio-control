"""Regressions found by the second 2.2.0 review and by mutation testing."""

from __future__ import annotations

import asyncio
from datetime import timedelta
from pathlib import Path
from typing import Any
from unittest.mock import patch

import pytest
from homeassistant.core import HomeAssistant, ServiceCall
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers import entity_registry as er
from homeassistant.setup import async_setup_component
from homeassistant.util import dt as dt_util
from homeassistant.util import yaml as hass_yaml
from pytest_homeassistant.common import (
    MockConfigEntry,
    async_fire_time_changed,
    async_mock_service,
)
from rs232_protocol import connection as connection_module

from custom_components.audio_control import config_flow as cf
from custom_components.audio_control import dashboard_writer
from custom_components.audio_control.const import DOMAIN
from custom_components.audio_control.services import _resolve_targets

from .fake_device import FakeDevice, connection, settle
from .flows import finish_names
from .test_config_flow_helpers import usb_info
from .test_library_edges import mapped
from .test_review_2027_01 import AMC, add_entry, start, submit, until, zone_ids

BLUEPRINT = (
    Path(__file__).parents[2]
    / "blueprints/automation/audio_control/tone_preset_on_source.yaml"
)
SOCKET = "socket://192.0.2.10:4999"
NAD = "NAD C 368 / C 388"


@pytest.fixture(autouse=True)
def _enable_custom_integrations(enable_custom_integrations: None) -> None:
    """Let HA load the integration from custom_components/."""


def defaults(result: Any) -> dict[str, Any]:
    return {
        str(k): k.default()
        for k in result["data_schema"].schema
        if callable(getattr(k, "default", None))
    }


# ─── Setup pages ─────────────────────────────────────────────────────────────


async def test_failed_setup_keeps_what_was_entered(hass: HomeAssistant) -> None:
    """It went back to the first amplifier in the list: easy to add by mistake."""
    with (
        patch.object(cf, "_list_serial_ports", return_value=["/dev/a"]),
        patch.object(cf, "_test_port", return_value="refused"),
    ):
        result = await start(hass, NAD, SOCKET)
        assert result["errors"] == {"base": "cannot_connect"}
        assert defaults(result) == {"device_profile": NAD, "port": SOCKET}


@pytest.mark.parametrize("typed", [cf.DEMO_LABEL, "demo", " Demo "])
async def test_demo_connection_however_it_is_entered(
    hass: HomeAssistant, typed: str
) -> None:
    """The field showed the bare word "demo" instead of the option's label."""
    result = await finish_names(hass, await start(hass, AMC, typed))
    assert result["data"]["port"] == "demo"
    entry = result["result"]
    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": "reconfigure", "entry_id": entry.entry_id}
    )
    result = await submit(hass, result, {"port": typed})
    await hass.async_block_till_done()
    assert result["reason"] == "reconfigure_successful"
    assert entry.data["port"] == "demo"


async def test_failed_reconfigure_keeps_the_port(hass: HomeAssistant) -> None:
    entry = await add_entry(hass)
    with (
        patch.object(cf, "_list_serial_ports", return_value=["/dev/a"]),
        patch.object(cf, "_test_port", return_value="refused"),
    ):
        result = await entry.start_reconfigure_flow(hass)
        assert defaults(result) == {"port": cf.DEMO_LABEL}
        result = await submit(hass, result, {"port": SOCKET})
    assert defaults(result) == {"port": SOCKET}


async def test_discovery_card_does_not_block_reconfigure(hass: HomeAssistant) -> None:
    """Moving the adapter makes HA show that card, just when it is needed."""
    entry = await add_entry(hass)
    with (
        patch.object(cf, "_list_serial_ports", return_value=["/dev/ttyUSB0"]),
        patch.object(cf, "_test_port", return_value=None),
        patch.object(hass.config_entries, "async_schedule_reload"),
        patch.object(hass.config_entries, "async_reload"),
    ):
        await hass.config_entries.flow.async_init(
            DOMAIN, context={"source": "usb"}, data=usb_info()
        )
        result = await entry.start_reconfigure_flow(hass)
        result = await submit(hass, result, {"port": "/dev/ttyUSB0"})
        await hass.async_block_till_done()
    assert result["reason"] == "reconfigure_successful"
    assert entry.data["port"] == "/dev/ttyUSB0"


async def test_reconfigure_restarts_an_amplifier_that_failed_setup(
    hass: HomeAssistant,
) -> None:
    """Such an entry has no listener that would reload it."""
    entry = MockConfigEntry(
        domain=DOMAIN,
        unique_id="ac_demo",
        data={"port": "demo", "device_profile": AMC},
        version=3,
    )
    entry.add_to_hass(hass)
    with patch.object(hass.config_entries, "async_schedule_reload") as reload:
        result = await entry.start_reconfigure_flow(hass)
        await submit(hass, result, {"port": "demo"})
    reload.assert_called_once_with(entry.entry_id)


async def test_cleared_volume_buttons_stay_cleared(hass: HomeAssistant) -> None:
    """The browser leaves an emptied field out; the default brought it back."""
    result = await start(hass, cf.CUSTOM_DEVICE_OPTION)
    result = await submit(hass, result, {})
    result = await submit(hass, result, {})
    assert result["step_id"] == "custom_commands"
    suggested = {
        str(k): k.description["suggested_value"]
        for k in result["data_schema"].schema
        if k.description
    }
    assert suggested == {"volume_up": "Z{zone:02d}VU", "volume_down": "Z{zone:02d}VD"}

    # A mistake elsewhere on the page must not bring them back either.
    result = await submit(hass, result, {"status": "{zone[0]}"})
    assert result["errors"] == {"status": "invalid_template"}
    assert [
        k.description["suggested_value"]
        for k in result["data_schema"].schema
        if k.description
    ] == ["", ""]
    result = await submit(hass, result, {"status": "S{zone}"})
    assert result["step_id"] == "custom_response"
    flow = hass.config_entries.flow._progress[result["flow_id"]]
    assert "volume_up" not in flow._custom_data["commands"]


# ─── Dashboard ───────────────────────────────────────────────────────────────


async def test_removed_amplifier_leaves_the_dashboard(
    hass: HomeAssistant, tmp_path: Path
) -> None:
    path = tmp_path / "audio_control.yaml"
    path.write_text(dashboard_writer.MANAGED_MARKER)
    with patch.object(hass.config, "path", return_value=str(path)):
        one = await add_entry(hass, title="One", zones=2)
        two = await add_entry(hass, title="Two", zones=2)
        assert path.read_text().count("type: tile") == 4
        await hass.config_entries.async_remove(one.entry_id)
        await hass.async_block_till_done()
        assert path.read_text().count("type: tile") == 2
        await hass.config_entries.async_remove(two.entry_id)
        await hass.async_block_till_done()
    assert "Add your amplifier" in path.read_text()
    assert path.read_text().startswith(dashboard_writer.MANAGED_MARKER)


# ─── Blueprint ───────────────────────────────────────────────────────────────

ZONE = "media_player.room"


async def tone_after(
    hass: HomeAssistant, before: dict[str, Any] | None, after: dict[str, Any]
) -> int | None:
    """The bass level two presets for one zone leave behind, or None."""
    bass = async_mock_service(hass, DOMAIN, "set_bass")
    async_mock_service(hass, DOMAIN, "set_treble")
    raw = hass_yaml.load_yaml(str(BLUEPRINT))
    assert isinstance(raw, dict)
    raw.pop("blueprint")
    automations = [
        hass_yaml.substitute(
            raw,
            {
                "zone": ZONE,
                "trigger_source": source,
                "active_bass": level,
                "active_treble": 0,
                "restore_bass": 0,
                "restore_treble": 0,
            },
        )
        | {"id": source, "alias": source}
        for source, level in (("Turntable", 6), ("TV", 4))
    ]
    hass.states.async_set(ZONE, "on" if before else "off", before or {})
    assert await async_setup_component(hass, "automation", {"automation": automations})
    await hass.async_block_till_done()
    hass.states.async_set(ZONE, "on", after)
    await hass.async_block_till_done()
    async_fire_time_changed(hass, dt_util.utcnow() + timedelta(seconds=2))
    await hass.async_block_till_done()
    return bass[-1].data["level"] if bass else None


@pytest.mark.parametrize(
    ("before", "after", "expected"),
    [
        ({"source": "CD", "bass": 0}, {"source": "Turntable", "bass": 0}, 6),
        ({"source": "TV", "bass": 4}, {"source": "Turntable", "bass": 4}, 6),
        ({"source": "Turntable", "bass": 6}, {"source": "TV", "bass": 6}, 4),
        ({"source": "TV", "bass": 4}, {"source": "CD", "bass": 4}, 0),
        # Set by hand, and neither input has a preset: leave it.
        ({"source": "CD", "bass": 2}, {"source": "Radio", "bass": 2}, None),
        # Comes on elsewhere with the TV preset still set.
        (None, {"source": "CD", "bass": 4}, 0),
        (None, {"source": "CD", "bass": 2}, None),
        (None, {"source": "Turntable", "bass": 4}, 6),
    ],
)
async def test_two_tone_presets_for_one_zone(
    hass: HomeAssistant,
    before: dict[str, Any] | None,
    after: dict[str, Any],
    expected: int | None,
) -> None:
    before = before and before | {"treble": 0}
    assert await tone_after(hass, before, after | {"treble": 0}) == expected


# ─── Connection (survivors of mutation testing) ──────────────────────────────


async def test_tone_change_reaches_the_entities(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The device only acknowledges it, so nothing else would announce it."""
    FakeDevice(monkeypatch, lambda _: b"")
    conn = connection(AMC)
    await conn.connect()
    seen: list[int | None] = []
    conn.add_listener(lambda *_: seen.append(conn.zones[2].bass))
    with patch.object(conn, "_send_with_retry", return_value=True):
        await conn.send_command("bass_set", zone=2, level=4)
        assert seen == [4]
        # Nothing to store: no level, or a zone this amplifier doesn't have.
        await conn.send_command("bass_set", zone=2)
        await conn.send_command("bass_set", zone=99, level=4)
    assert seen == [4]
    await conn.disconnect()


async def test_silence_and_the_first_reply_after_it_are_announced(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The room turns unavailable once, not every round, and comes back."""
    monkeypatch.setattr(connection_module, "STATE_REFRESH_INTERVAL", 0.01)
    device = FakeDevice(monkeypatch, lambda _: b"Main.Power=On\r")
    conn = connection(NAD, response_timeout_s=0.01)
    await conn.connect()
    await asyncio.sleep(0.2)
    assert conn.responding, "a device that answers never counts as silent"
    states: list[bool] = []
    device.answer = lambda _: b""
    await settle()
    conn.add_listener(lambda *_: states.append(conn.responding))
    await until(lambda: not conn.responding)
    await asyncio.sleep(0.2)
    assert states.count(False) == 1
    device.push(b"Main.Power=On\r")
    await settle()
    assert states[-1] is True
    await conn.disconnect()


async def test_a_cut_sent_as_flat_is_stored_as_flat(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    FakeDevice(monkeypatch, lambda _: b"")
    conn = connection(AMC)
    conn.engine._commands["bass_set"] = "B{level}"
    conn.engine._mapping.pop("bass", None)
    with patch.object(conn, "_send_with_retry", return_value=True):
        await conn.send_command("bass_set", zone=1, level=-8)
        assert conn.zones[1].bass == 0
        await conn.send_command("bass_set", zone=1, level=8)
        assert conn.zones[1].bass == 8


async def test_reply_from_the_old_link_does_not_answer_the_new_login(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    FakeDevice(monkeypatch, lambda _: b"")
    conn = connection(AMC)
    conn._response_queue.put_nowait("left over")
    with (
        patch.object(
            conn,
            "_async_login",
            side_effect=lambda: (
                pytest.fail("stale reply")
                if not conn._response_queue.empty()
                else asyncio.sleep(0)
            ),
        ),
    ):
        await conn.connect()
    await conn.disconnect()


def test_a_stopped_cd_player_is_not_off() -> None:
    engine = connection("Rotel RCD-1572 CD Player").engine
    reply = "play_status={},track=01,time=00:00"
    assert "power" not in (engine.parse_response(reply.format("stop")) or {})
    assert (engine.parse_response(reply.format("play")) or {})["power"] is True


async def test_one_input_is_not_offered_for_naming(hass: HomeAssistant) -> None:
    result = await start(hass, "Rotel RCD-1572 CD Player")
    assert [str(k) for k in result["data_schema"].schema] == ["zone_1"]
    entry = await add_entry(hass, "Rotel RCD-1572 CD Player", zones=1, sources=1)
    menu = await hass.config_entries.options.async_init(entry.entry_id)
    assert menu["menu_options"] == ["zones", "streamers"]


async def test_reconnecting_by_hand_after_a_disconnect(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The refresh loop must run again, not just the port be open."""
    FakeDevice(monkeypatch, lambda _: b"")
    conn = connection(AMC)
    await conn.connect()
    await conn.disconnect()
    assert conn._shutting_down
    await conn.connect()
    assert not conn._shutting_down
    await conn.disconnect()


async def test_every_zone_is_asked_on_connect(monkeypatch: pytest.MonkeyPatch) -> None:
    device = FakeDevice(monkeypatch, lambda _: b"")
    conn = connection(AMC)
    await conn.connect()
    await settle()
    asked = b"".join(device.sent)
    for zone in range(1, 7):
        assert conn._engine.format_command("status", zone=zone).encode() in asked
    await conn.disconnect()


def test_first_negative_level_is_zero() -> None:
    """Scales that count 20, 21, 22 for 0, -1, -2."""
    assert [
        mapped(raw, type="signed_int", negative_base=20) for raw in ("19", "20", "22")
    ] == [19, 0, -2]


# ─── Actions ─────────────────────────────────────────────────────────────────


async def test_all_means_every_enabled_zone(hass: HomeAssistant) -> None:
    entry = await add_entry(hass, zones=3)
    registry = er.async_get(hass)
    ids = zone_ids(hass, entry)
    registry.async_update_entity(ids[2], disabled_by=er.RegistryEntryDisabler.USER)
    call = ServiceCall(hass, DOMAIN, "set_bass", {"entity_id": "all"})
    assert _resolve_targets(hass, call) == ids[:2]


async def test_tone_in_a_mixed_area_reaches_the_amplifier_that_has_it(
    hass: HomeAssistant,
) -> None:
    amp = await add_entry(hass, title="One", zones=1)
    plain = await add_entry(hass, NAD, title="Two", zones=1, sources=6)
    plain.runtime_data.engine.features["has_tone_controls"] = False
    targets = zone_ids(hass, amp) + zone_ids(hass, plain)
    for entity_id in zone_ids(hass, amp):
        await hass.services.async_call(
            "media_player", "turn_on", {"entity_id": entity_id}, blocking=True
        )
    await hass.services.async_call(
        DOMAIN, "set_bass", {"entity_id": targets, "level": 4}, blocking=True
    )
    assert amp.runtime_data.zones[1].bass == 4
    with pytest.raises(HomeAssistantError):
        await hass.services.async_call(
            DOMAIN,
            "set_bass",
            {"entity_id": zone_ids(hass, plain), "level": 4},
            blocking=True,
        )
