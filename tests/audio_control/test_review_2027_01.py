"""Regression tests for the four-model review of 2027-01-01.

Most of these run a shipped profile end to end against a scripted device: the
bugs sat between layers (a pattern that parsed, mapped onto the wrong setting),
where unit tests of either layer passed.
"""

from __future__ import annotations

import asyncio
import json
from typing import Any

import pytest
from homeassistant.config_entries import SOURCE_REAUTH, ConfigEntryState
from homeassistant.const import ATTR_ENTITY_ID
from homeassistant.core import HomeAssistant
from homeassistant.data_entry_flow import FlowResultType
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers import entity_registry as er
from pytest_homeassistant.common import MockConfigEntry
from rs232_protocol import connection as connection_module
from rs232_protocol import create_engine
from rs232_protocol.connection import (
    MAX_SILENT_POLLS,
    AsyncSerialConnection,
    AuthenticationError,
)
from rs232_protocol.profile_loader import load_builtin_profiles

from custom_components.audio_control import config_flow as cf
from custom_components.audio_control import dashboard_writer
from custom_components.audio_control.const import DOMAIN
from custom_components.audio_control.diagnostics import (
    async_get_config_entry_diagnostics,
)

from .fake_device import FakeDevice, connection, settle
from .flows import finish_names, open_page

NAD = "NAD C 368 / C 388"
YAMAHA = "Yamaha RX-A / RX-V Series"
MARANTZ = "Marantz PM7000N / SR Series"
AMC = "AMC X86 / X86i"
RTI = "RTI AD-810-100 / AD-46-100"
MONOPRICE_31028 = "Monoprice 31028 (Commercial 70V)"


@pytest.fixture(autouse=True)
def _enable_custom_integrations(enable_custom_integrations: None) -> None:
    """Let HA load the integration from custom_components/."""


def profile_named(part: str) -> str:
    return next(n for n in load_builtin_profiles() if part in n)


# ─── Devices that send one setting per reply ─────────────────────────────────


@pytest.mark.parametrize(
    ("name", "on", "others", "expected"),
    [
        (
            NAD,
            b"Main.Power=On\r",
            b"Main.Volume=-30\rMain.Mute=On\rMain.Source=Coaxial\r",
            (-30, True, 4),
        ),
        (
            YAMAHA,
            b"@MAIN:PWR=On\r\n",
            b"@MAIN:VOL=-30.5\r\n@MAIN:MUTE=On\r\n@MAIN:INP=HDMI4\r\n",
            (-30, True, 4),
        ),
        (MARANTZ, b"PWON\r", b"MV505\rMVMAX 98\rMUON\rSICD\r", (50, True, 1)),
        (
            "Rotel RA-1572 / RA-1592",
            b"power=on\r",
            b"volume=33\rmute=on\r",
            (33, True, None),
        ),
    ],
)
async def test_each_reply_changes_only_its_own_setting(
    monkeypatch: pytest.MonkeyPatch,
    name: str,
    on: bytes,
    others: bytes,
    expected: tuple[int, bool, int | None],
) -> None:
    """A volume reply used to be read as "power is not On": the zone went off."""
    device = FakeDevice(monkeypatch, lambda _: b"")
    conn = connection(name)
    terminator = conn.engine.response_terminator.encode()
    device.answer = lambda _: on.replace(b"\r\n", b"\r").replace(b"\r", terminator)
    await conn.connect()
    device.push(others.replace(b"\r\n", b"\r").replace(b"\r", terminator))
    await settle()
    zone = conn.zones[1]
    volume, mute, source = expected
    assert zone.power is True
    assert (zone.volume, zone.mute) == (volume, mute)
    if source is not None:
        assert zone.source == source
    await conn.disconnect()


async def test_one_setting_devices_are_asked_for_every_setting(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """`status` only asks for power; volume stayed at its default forever."""
    answers = {
        b"Main.Power?\r": b"Main.Power=On\r",
        b"Main.Volume?\r": b"Main.Volume=-42\r",
        b"Main.Mute?\r": b"Main.Mute=Off\r",
        b"Main.Source?\r": b"Main.Source=Analog1\r",
    }
    device = FakeDevice(monkeypatch, lambda sent: answers[sent])
    conn = connection(NAD)
    await conn.connect()
    assert device.sent == list(answers)
    zone = conn.zones[1]
    assert (zone.power, zone.volume, zone.mute, zone.source) == (True, -42, False, 5)
    await conn.disconnect()


def test_an_unknown_input_name_is_ignored() -> None:
    parsed = create_engine(load_builtin_profiles()[NAD]).parse_response(
        "Main.Source=BluOS"
    )
    assert parsed is not None
    assert "source" not in parsed


def test_yamaha_error_is_recognised() -> None:
    engine = create_engine(load_builtin_profiles()[YAMAHA])
    assert engine.parse_response("UNDEFINED") == {"error": True}


def test_31028_inputs_are_numbered_from_zero_on_the_wire() -> None:
    """Input 2 was sent as 2, which the unit doesn't have."""
    engine = create_engine(load_builtin_profiles()[MONOPRICE_31028])
    sent = [engine.format_command("source_set", zone=1, source=n) for n in (1, 2)]
    assert sent == ["!1IS0+", "!1IS1+"]


@pytest.mark.parametrize(
    ("line", "expected"),
    [
        ("QPL OK OFF", {"power": False}),
        ("QPL OK PLAY", {"power": True}),
        ("OK", {}),
        ("ER INVALID", {"error": True}),
        ("QPL ER OVERTIME", {"error": True}),
    ],
)
def test_oppo_replies(line: str, expected: dict[str, Any]) -> None:
    parsed = create_engine(
        load_builtin_profiles()[profile_named("Oppo")]
    ).parse_response(line)
    assert parsed is not None
    assert expected.items() <= parsed.items()
    if not expected:
        assert "power" not in parsed


# ─── Connection life cycle ───────────────────────────────────────────────────


def rti_answer(accept: list[bool]) -> Any:
    def answer(sent: bytes) -> bytes:
        message = json.loads(sent)
        if message["type"] == "login":
            code = 200 if accept[0] else 400
            return b'{"type":"login","status":%d}\n' % code
        return json.dumps({"type": message["type"], "status": 200}).encode() + b"\n"

    return answer


@pytest.fixture
def fast_reconnect(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(connection_module, "RECONNECT_DELAY_FAST", 0.01)


async def until(condition: Any, seconds: float = 2.0) -> None:
    async with asyncio.timeout(seconds):
        while not condition():  # noqa: ASYNC110 - polls arbitrary state
            await asyncio.sleep(0.01)


def logins(device: FakeDevice) -> int:
    return sum(b'"login"' in sent for sent in device.sent)


@pytest.mark.usefixtures("fast_reconnect")
async def test_reconnect_logs_in_again(monkeypatch: pytest.MonkeyPatch) -> None:
    """A login belongs to one link; the second link was used without one."""
    device = FakeDevice(monkeypatch, rti_answer([True]))
    conn = connection(RTI)
    await conn.connect()
    assert logins(device) == 1
    device.hang_up()
    await until(lambda: device.opens == 2 and conn.connected)
    assert logins(device) == 2
    await conn.disconnect()


@pytest.mark.usefixtures("fast_reconnect")
async def test_login_refused_on_reconnect_asks_for_new_credentials(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    accept = [True]
    device = FakeDevice(monkeypatch, rti_answer(accept))
    conn = connection(RTI)
    asked: list[bool] = []
    conn.on_auth_failed = lambda: asked.append(True)
    await conn.connect()
    accept[0] = False
    device.hang_up()
    await until(lambda: asked)
    await asyncio.sleep(0.05)
    assert device.opens == 2, "kept retrying a password that was refused"
    await conn.disconnect()


async def test_refused_login_at_setup_raises(monkeypatch: pytest.MonkeyPatch) -> None:
    FakeDevice(monkeypatch, rti_answer([False]))
    with pytest.raises(AuthenticationError):
        await connection(RTI).connect()


async def test_link_that_closes_during_setup_is_an_error(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """It used to load, offline, with no retry pending."""
    device = FakeDevice(monkeypatch, lambda _: b"")

    def answer(_: bytes) -> bytes:
        device.hang_up()
        return b""

    device.answer = answer
    with pytest.raises(ConnectionError):
        await connection(NAD).connect()


@pytest.mark.usefixtures("fast_reconnect")
async def test_reconnect_survives_a_port_that_fails_to_close(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """An unplugged adapter raises from close(); every retry then died there."""
    device = FakeDevice(monkeypatch, lambda _: b"Main.Power=On\r")
    conn = connection(NAD)
    await conn.connect()
    device.close_error = OSError("unplugged")
    device.hang_up()
    await until(lambda: device.opens == 2 and conn.connected)
    device.close_error = None
    await conn.disconnect()


@pytest.mark.usefixtures("fast_reconnect")
async def test_disconnect_wins_over_a_running_reconnect(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    device = FakeDevice(monkeypatch, lambda _: b"Main.Power=On\r")
    conn = connection(NAD)
    await conn.connect()
    device.open_error = OSError("gone")
    device.hang_up()
    await until(lambda: device.opens > 2)
    assert conn._shutting_down is False
    await conn.disconnect()
    opens = device.opens
    await asyncio.sleep(0.05)
    assert device.opens == opens
    assert conn._shutting_down is True


async def test_a_silent_device_stops_counting_as_connected(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Amplifier off at the wall: the USB adapter still looks "connected"."""
    monkeypatch.setattr(connection_module, "STATE_REFRESH_INTERVAL", 0.01)
    device = FakeDevice(monkeypatch, lambda _: b"Main.Power=On\r")
    conn = connection(NAD, response_timeout_s=0.01)
    await conn.connect()
    assert conn.responding
    device.answer = lambda _: b""
    await until(lambda: not conn.responding)
    assert conn.connected, "the port itself is still open"
    assert conn._silent_polls >= MAX_SILENT_POLLS
    device.push(b"Main.Power=On\r")
    await settle()
    assert conn.responding
    await conn.disconnect()


async def test_device_silent_from_the_start_is_not_responding(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    FakeDevice(monkeypatch, lambda _: b"")
    conn = connection(NAD, response_timeout_s=0.01)
    await conn.connect()
    assert conn.connected
    assert not conn.responding
    await conn.disconnect()


# ─── State after commands the device only acknowledges ───────────────────────


def demo(name: str) -> AsyncSerialConnection:
    return AsyncSerialConnection(
        port="demo", engine=create_engine(load_builtin_profiles()[name]), demo_mode=True
    )


async def test_all_off_turns_every_zone_off_and_remembers_the_volume() -> None:
    conn = demo(AMC)
    await conn.connect()
    conn.set_zone_power(1, True)
    conn.zones[1].mute, conn.zones[1].volume = False, 20
    assert await conn.send_command("all_off")
    assert [z.power for z in conn.zones.values()] == [False] * len(conn.zones)
    conn.set_zone_power(1, True)
    assert (conn.zones[1].mute, conn.zones[1].volume) == (False, 20)


async def test_group_and_tone_are_shown_once_confirmed() -> None:
    conn = demo(AMC)
    await conn.connect()
    await conn.send_command("group_on", source=2)
    assert all(z.group for z in conn.zones.values())
    await conn.send_command("group_off")
    assert not any(z.group for z in conn.zones.values())
    await conn.send_command("bass_set", zone=2, level=-4)
    await conn.send_command("treble_set", zone=2, level=6)
    assert (conn.zones[2].bass, conn.zones[2].treble) == (-4, 6)


async def test_power_off_uses_the_quiet_end_and_power_on_restores() -> None:
    """On a dB scale a bare 0 is FULL volume."""
    conn = demo(NAD)
    await conn.connect()
    conn.set_zone_power(1, True)
    conn.zones[1].mute, conn.zones[1].volume = False, -35
    conn.set_zone_power(1, False)
    assert conn.zones[1].volume == -80
    conn.set_zone_power(1, True)
    assert (conn.zones[1].mute, conn.zones[1].volume) == (False, -35)


async def test_json_reply_about_several_zones_confirms_each() -> None:
    conn = demo(RTI)
    line = (
        '{"type":"set_outputvol","status":200,'
        '"value":[{"index":1,"value":40},{"index":2,"value":70}]}'
    )
    conn._process_response(line)
    assert (conn.zones[1].volume, conn.zones[2].volume) == (40, 70)
    assert await conn._wait_for_response("volume_set", 2)


# ─── Home Assistant layer ────────────────────────────────────────────────────


async def add_entry(
    hass: HomeAssistant,
    profile: str = AMC,
    *,
    port: str = "demo",
    zones: int = 6,
    sources: int = 8,
    title: str = "Amp",
    options: dict[str, Any] | None = None,
) -> MockConfigEntry:
    entry = MockConfigEntry(
        domain=DOMAIN,
        title=title,
        unique_id=f"ac_{port}_{title}",
        data={
            "port": port,
            "device_profile": profile,
            "num_zones": zones,
            "num_sources": sources,
        },
        options=options or {},
        version=3,
    )
    entry.add_to_hass(hass)
    await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    return entry


def zone_ids(hass: HomeAssistant, entry: MockConfigEntry) -> list[str]:
    return sorted(
        e.entity_id
        for e in er.async_entries_for_config_entry(er.async_get(hass), entry.entry_id)
        if e.domain == "media_player"
    )


async def test_connection_sensor_follows_the_device_not_the_port(
    hass: HomeAssistant,
) -> None:
    entry = await add_entry(hass)
    sensor = next(
        e.entity_id
        for e in er.async_entries_for_config_entry(er.async_get(hass), entry.entry_id)
        if e.domain == "binary_sensor"
    )
    connection_ = entry.runtime_data._connection
    connection_._silent_polls = MAX_SILENT_POLLS
    connection_._notify_all()
    await hass.async_block_till_done()
    state = hass.states.get(sensor)
    assert state is not None
    assert state.state == "off"
    # The zones stay usable: a command is how you find out it is back.
    zone = hass.states.get(zone_ids(hass, entry)[0])
    assert zone is not None
    assert zone.state != "unavailable"


async def test_refused_login_while_running_starts_reauth(hass: HomeAssistant) -> None:
    entry = await add_entry(hass, RTI, zones=2, sources=2)
    callback = entry.runtime_data._connection.on_auth_failed
    assert callback is not None
    callback()
    await hass.async_block_till_done()
    flows = hass.config_entries.flow.async_progress_by_handler(DOMAIN)
    assert [f["context"]["source"] for f in flows] == [SOURCE_REAUTH]


async def test_failed_platform_setup_closes_the_port(
    hass: HomeAssistant, monkeypatch: pytest.MonkeyPatch
) -> None:
    from custom_components import audio_control

    closed: list[bool] = []
    original = audio_control.SerialManager.async_disconnect

    async def spy(self: Any) -> None:
        closed.append(True)
        await original(self)

    async def boom(_: HomeAssistant) -> None:
        raise RuntimeError("later step failed")

    monkeypatch.setattr(audio_control.SerialManager, "async_disconnect", spy)
    monkeypatch.setattr(audio_control, "async_setup_services", boom)
    entry = await add_entry(hass)
    assert entry.state is ConfigEntryState.SETUP_ERROR
    assert closed


async def test_tone_service_accepts_all(hass: HomeAssistant) -> None:
    """`entity_id: all` was dropped by HA's helper, so nothing happened."""
    entry = await add_entry(hass)
    for zone in range(1, 7):
        entry.runtime_data.set_zone_power(zone, True)
    await hass.services.async_call(
        DOMAIN, "set_bass", {ATTR_ENTITY_ID: "all", "level": 4}, blocking=True
    )
    assert {z.bass for z in entry.runtime_data.zones.values()} == {4}


async def test_group_mode_refuses_an_input_no_amplifier_has(
    hass: HomeAssistant,
) -> None:
    await add_entry(hass)
    with pytest.raises(HomeAssistantError) as err:
        await hass.services.async_call(
            DOMAIN, "group_mode_on", {"source": 12}, blocking=True
        )
    assert err.value.translation_key == "unknown_source"
    await hass.services.async_call(
        DOMAIN, "group_mode_on", {"source": 8}, blocking=True
    )


async def test_services_go_away_with_the_last_amplifier(hass: HomeAssistant) -> None:
    first = await add_entry(hass, title="One")
    second = await add_entry(hass, title="Two")
    await hass.config_entries.async_unload(first.entry_id)
    assert hass.services.has_service(DOMAIN, "set_bass")
    await hass.config_entries.async_unload(second.entry_id)
    await hass.async_block_till_done()
    assert not hass.services.has_service(DOMAIN, "set_bass")


async def test_diagnostics_work_when_setup_failed(hass: HomeAssistant) -> None:
    """That is exactly when someone downloads them."""
    entry = await add_entry(hass, "No such profile")
    assert entry.state is not ConfigEntryState.LOADED
    assert await async_get_config_entry_diagnostics(hass, entry)


async def test_dashboard_shows_every_amplifier(hass: HomeAssistant) -> None:
    """Each entry wrote only its own zones; the last one to load won."""
    one = await add_entry(
        hass, title="One", options={"source_names": {1: "Radio"}}, zones=2
    )
    two = await add_entry(hass, NAD, title="Two", zones=1, sources=6)
    config = dashboard_writer.build_config(
        [(e, dashboard_writer._collect_zones(hass, e.entry_id)) for e in (two, one)]
    )
    buttons, *amps = [s["cards"] for s in config["views"][0]["sections"]]
    assert [a[0]["heading"] for a in amps] == ["Two", "One"]
    tiles = [c["entity"] for a in amps for c in a[1:]]
    assert tiles == zone_ids(hass, two) + zone_ids(hass, one)
    # NAD comes first but has no group mode: name the AMC's input.
    assert [b["name"] for b in buttons] == [
        "All off",
        "Radio everywhere",
        "Ungroup",
    ]


async def test_no_group_button_when_the_profile_has_no_command(
    hass: HomeAssistant,
) -> None:
    """RTI sets the group flag without defining a group command."""
    entry = await add_entry(hass, RTI, zones=8, sources=8)
    buttons = dashboard_writer._global_buttons([entry])
    assert "group_mode_on" not in str(buttons)


# ─── Setup and Configure pages ───────────────────────────────────────────────


async def start(hass: HomeAssistant, device: str, port: str = "demo") -> Any:
    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": "user"}
    )
    return await hass.config_entries.flow.async_configure(
        result["flow_id"], {"device_profile": device, "port": port}
    )


async def submit(hass: HomeAssistant, result: Any, data: dict[str, Any]) -> Any:
    return await hass.config_entries.flow.async_configure(result["flow_id"], data)


async def test_names_given_during_setup_are_used(hass: HomeAssistant) -> None:
    result = await start(hass, AMC)
    result = await finish_names(
        hass, result, {"zone_1": " Kitchen ", "zone_2": "", "source_1": "TV"}
    )
    options = result["result"].options
    assert (options["zone_names"][1], options["zone_names"][2]) == ("Kitchen", "Zone 2")
    assert options["source_names"][1] == "TV"


async def test_setup_refuses_two_inputs_with_one_name(hass: HomeAssistant) -> None:
    """Inputs are selected by name: the second could never be chosen."""
    result = await start(hass, AMC)
    result = await submit(hass, result, {"source_1": "TV", "source_2": "tv"})
    assert result["type"] is FlowResultType.FORM
    assert set(result["errors"]) == {"source_1", "source_2"}
    await finish_names(hass, result, {"source_2": "Radio"})


async def test_setup_by_hand_works_while_a_usb_card_waits(
    hass: HomeAssistant, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(cf, "_list_serial_ports", lambda: ["/dev/ttyUSB0"])
    monkeypatch.setattr(cf, "_test_port", lambda _: None)
    usb = cf.UsbServiceInfo(
        device="/dev/ttyUSB0",
        vid="0403",
        pid="6001",
        serial_number="A1",
        manufacturer="FTDI",
        description="USB Serial",
    )
    await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": "usb"}, data=usb
    )
    result = await start(hass, AMC, "/dev/ttyUSB0")
    assert result["step_id"] == "names"


async def test_port_error_says_why(
    hass: HomeAssistant, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(cf, "_test_port", lambda _: "Add user to 'dialout' group.")
    result = await start(hass, AMC, "/dev/ttyUSB0")
    assert result["errors"] == {"base": "cannot_connect"}
    assert "dialout" in result["description_placeholders"]["error_detail"]


def test_rfc2217_is_refused_instead_of_never_connecting() -> None:
    message = cf._test_port("rfc2217://192.0.2.1:4001")
    assert message is not None
    assert "socket://" in message


SERIAL = {
    "command_prefix": "",
    "command_suffix": "\\r",
    "response_prefix": "",
    "response_terminator": "\\r",
    "command_delay_ms": 100,
}


async def custom_serial_page(hass: HomeAssistant) -> Any:
    result = await start(hass, cf.CUSTOM_DEVICE_OPTION)
    result = await submit(hass, result, {"device_name": "X", "zones": 2, "sources": 2})
    assert result["step_id"] == "custom_serial"
    return result


@pytest.mark.parametrize(
    ("change", "errors"),
    [
        ({"response_terminator": ""}, {"response_terminator": "terminator_required"}),
        ({"command_suffix": "\\x"}, {"command_suffix": "invalid_escape"}),
        ({"response_terminator": "é"}, {"response_terminator": "invalid_escape"}),
    ],
)
async def test_custom_device_framing_is_checked(
    hass: HomeAssistant, change: dict[str, str], errors: dict[str, str]
) -> None:
    result = await submit(hass, await custom_serial_page(hass), {**SERIAL, **change})
    assert result["errors"] == errors


async def test_custom_device_commands_are_checked_and_blanks_dropped(
    hass: HomeAssistant,
) -> None:
    result = await submit(hass, await custom_serial_page(hass), SERIAL)
    result = await submit(hass, result, {"status": "Z{zone"})
    assert result["errors"] == {"status": "invalid_template"}
    result = await submit(
        hass, result, {"status": "Z{zone}", "volume_up": "", "volume_down": "D{zone}"}
    )
    assert result["step_id"] == "custom_response"
    base = {
        "volume_min": 0,
        "volume_max": 10,
        "volume_inverted": False,
        "error_response": "?",
    }
    result = await submit(hass, result, {"status_pattern": r"V(?P<volume>\d+)", **base})
    assert result["errors"] == {"status_pattern": "zone_group_required"}
    result = await submit(
        hass, result, {"status_pattern": r"Z(?P<zone>\d)V(?P<volume>\d+)", **base}
    )
    result = await finish_names(hass, result)
    commands = result["data"]["custom_profile"]["commands"]
    assert "volume_up" not in commands
    assert "volume_down" in commands


async def test_custom_device_on_a_used_port_stops_at_the_first_page(
    hass: HomeAssistant,
) -> None:
    await finish_names(hass, await start(hass, AMC))
    result = await start(hass, cf.CUSTOM_DEVICE_OPTION)
    assert result["type"] is FlowResultType.ABORT


async def test_configure_menu_offers_login_only_when_needed(
    hass: HomeAssistant,
) -> None:
    amc = await add_entry(hass, title="One")
    rti = await add_entry(hass, RTI, title="Two", zones=2, sources=2)
    menus = []
    for entry in (amc, rti):
        result = await hass.config_entries.options.async_init(entry.entry_id)
        menus.append(result["menu_options"])
    assert menus == [
        ["zones", "inputs", "streamers"],
        ["zones", "inputs", "streamers", "login"],
    ]


async def test_one_zone_device_skips_the_room_picker(hass: HomeAssistant) -> None:
    entry = await add_entry(hass, NAD, zones=1, sources=6)
    result = await open_page(hass, entry, "streamers")
    assert result["step_id"] == "streamer"


async def test_changing_the_connection_reloads_once(
    hass: HomeAssistant, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Two reloads opened, closed and reopened the port."""
    entry = await add_entry(hass, title="One")
    reloads: list[str] = []
    original = hass.config_entries.async_reload

    async def spy(entry_id: str) -> bool:
        reloads.append(entry_id)
        return await original(entry_id)

    monkeypatch.setattr(hass.config_entries, "async_reload", spy)
    monkeypatch.setattr(cf, "_test_port", lambda _: None)
    FakeDevice(monkeypatch, lambda _: b"#ZN01,SRC01,GRP0,VOL-30\r")
    result = await entry.start_reconfigure_flow(hass)
    await submit(hass, result, {"port": "/dev/ttyUSB9"})
    await hass.async_block_till_done()
    assert reloads == [entry.entry_id]
    await hass.config_entries.async_unload(entry.entry_id)
