"""Edge cases of the protocol library that no shipped profile exercises alone.

People write their own profiles, so a wrong one must fail safely: no crash, no
half-formed command on the wire.
"""

from __future__ import annotations

import asyncio
import copy
import json
from pathlib import Path
from typing import Any

import pytest
from rs232_protocol import connection as connection_module
from rs232_protocol import create_engine, profile_loader
from rs232_protocol.connection import AsyncSerialConnection
from rs232_protocol.json_engine import _UNRESOLVED, JsonProtocolEngine
from rs232_protocol.profile_loader import (
    get_profile_choices,
    load_builtin_profiles,
    load_custom_profiles,
)
from rs232_protocol.protocol_engine import ProtocolEngine

from .fake_device import FakeDevice, connection, settle
from .test_binary_engine import BINARY_PROFILE

AMC = "AMC X86 / X86i"
NAD = "NAD C 368 / C 388"
RTI = "RTI AD-810-100 / AD-46-100"


def text_engine(**changes: Any) -> ProtocolEngine:
    profile: dict[str, Any] = {
        "name": "T",
        "zones": 2,
        "commands": {"status": "S{zone}"},
        "response": {},
    }
    profile.update(changes)
    return ProtocolEngine(profile)


# ─── Text engine ─────────────────────────────────────────────────────────────


def mapped(raw: str, **mapping: Any) -> Any:
    engine = text_engine(
        response={
            "status_pattern": r"^(?P<v>.*)$",
            "mapping": {"key": {"field": "v", **mapping}},
        }
    )
    parsed = engine.parse_response(raw)
    assert parsed is not None
    return parsed.get("key", "absent")


@pytest.mark.parametrize(
    ("raw", "mapping", "expected"),
    [
        ("abc", {"type": "int"}, "absent"),
        ("inf", {"type": "signed_int"}, "absent"),
        ("-30.5", {"type": "signed_int"}, -30),
        ("505", {"type": "int", "digits": 2}, 50),
        ("x", {"type": "string"}, "x"),
        ("x", {"type": "nonsense"}, "absent"),
        ("OFF", {"type": "string", "skip_values": ["OFF"]}, "absent"),
        ("07", {"type": "int", "skip_values": [7]}, "absent"),
    ],
)
def test_reply_values_convert_or_are_left_out(
    raw: str, mapping: dict[str, Any], expected: Any
) -> None:
    assert mapped(raw, **mapping) == expected


def test_global_pattern_that_is_not_a_regex_matches_literally() -> None:
    engine = text_engine(response={"global_patterns": {"all_off": "*OFF("}})
    assert engine.parse_response("*OFF(") == {"global": "all_off"}
    assert engine.parse_response("other") is None


def test_tone_level_edge_cases() -> None:
    engine = text_engine(
        commands={"bass_set": "B{level}", "treble_set": "T{level}"},
        response={"mapping": {"treble": {"offset": -7, "max": 10}}},
    )
    # Nothing to encode: the template can't be filled in, so nothing is sent.
    assert engine.format_command("bass_set", zone=1) is None
    assert engine.format_command("bass_set", level="loud") == "Bloud\r"
    assert engine.format_command("treble_set", level=8) == "T10\r"


def test_plain_helpers() -> None:
    engine = text_engine(
        serial={"init_sequence": ["AB"], "response_prefix": "#", "data_bits": 7}
    )
    assert engine.init_sequence == [b"AB"]
    assert engine.frame_to_bytes(b"x") == b"x"
    assert engine.strip_prefix("#Z1") == "Z1"
    assert engine.strip_prefix("Z1") == "Z1"
    assert engine.data_bits == 7


# ─── JSON engine ─────────────────────────────────────────────────────────────


def json_engine(**commands: Any) -> JsonProtocolEngine:
    return JsonProtocolEngine({"name": "J", "zones": 2, "commands": commands})


def test_json_never_sends_an_unfilled_placeholder() -> None:
    engine = json_engine(
        deep={"type": "t", "value_template": [{"a": {"b": "{zone}"}}]},
        text={"type": "t", "value_template": "zone {zone} on"},
        literal={"type": "t", "value": None},
        constant={"type": "t", "value_template": 5},
        broken="not a mapping",
    )
    assert engine.format_command("deep") is None
    assert engine.format_command("broken") is None
    assert engine.format_command("missing") is None

    def value(name: str, **kwargs: Any) -> Any:
        sent = engine.format_command(name, **kwargs)
        assert sent is not None
        return json.loads(sent)["value"]

    assert value("deep", zone=2) == [{"a": {"b": 2}}]
    assert value("text", zone=2) == "zone 2 on"
    assert value("literal") is None
    assert value("constant") == 5
    assert repr(_UNRESOLVED) == "<unresolved>"


@pytest.mark.parametrize("line", ["", "   ", "{bad", "[1]", '"text"'])
def test_json_noise_is_ignored(line: str) -> None:
    assert json_engine().parse_response(line) is None


def test_json_values_of_the_wrong_type_are_ignored() -> None:
    engine = create_engine(load_builtin_profiles()[RTI])

    def volume(value: str) -> Any:
        parsed = engine.parse_response(
            f'{{"type":"set_outputvol","status":200,"value":{value}}}'
        )
        assert parsed is not None
        return parsed.get("volume", "absent")

    assert volume('[{"index":1,"value":true}]') == "absent"
    assert volume('[{"index":1,"value":"loud"}]') == "absent"
    assert volume('[{"index":"x","value":4}]') == 4
    assert volume('{"index":1,"value":30}') == 30


def test_json_helpers() -> None:
    engine = json_engine()
    assert engine.frame_to_bytes("é") == "é".encode()
    assert engine.frame_to_bytes(b"x") == b"x"
    assert engine._coerce("name", "x") == "x"
    assert engine.delimiter == "\n"
    assert (engine.num_zones, engine.num_sources) == (2, 1)
    engine.mark_logged_in()
    assert engine.logged_in
    engine.reset_session()
    assert not engine.logged_in


# ─── Binary engine ───────────────────────────────────────────────────────────


def binary_engine(**changes: Any) -> Any:
    profile = copy.deepcopy(BINARY_PROFILE)
    for key, value in changes.items():
        current = profile.get(key)
        profile[key] = {**current, **value} if isinstance(current, dict) else value
    return create_engine(profile)


def test_binary_profile_mistakes_fail_safely() -> None:
    engine = binary_engine(commands={"bad": "0x55"})
    assert engine.format_command("bad") is None
    assert engine.parse_response("") is None
    assert engine.parse_response(b"\x55") is None
    assert engine.parse_response("\x55") is None


@pytest.mark.parametrize("end_byte", [None, 0xF7])
def test_binary_two_byte_start_split_across_reads(end_byte: int | None) -> None:
    """A read can end between the two start bytes; the frame must survive."""
    engine = binary_engine(
        binary={
            "start_bytes": [0xF0, 0x01],
            "end_byte": end_byte,
            "length_includes_start": True,
            "length_includes_checksum": True,
        }
    )
    frame = engine.format_command("power_on", zone=3)
    assert frame is not None
    assert frame[:2] == b"\xf0\x01"
    frames, rest = engine.extract_frames(b"\x00" + frame + frame[:1])
    assert (frames, rest) == ([frame], frame[:1])
    assert engine.extract_frames(rest + frame[1:]) == ([frame], b"")


def test_binary_resyncs_after_a_bad_checksum() -> None:
    engine = binary_engine()
    good = engine.format_command("power_on", zone=1)
    assert good is not None
    bad = good[:-1] + bytes([good[-1] ^ 0xFF])
    frames, _ = engine.extract_frames(bad + good)
    assert good in frames
    assert bad not in frames


def test_binary_without_length_or_end_byte_extracts_nothing() -> None:
    engine = binary_engine(binary={"has_length_byte": False})
    assert engine.extract_frames(b"\x55\x01\x02") == ([], b"")


def test_binary_field_transforms() -> None:
    engine = binary_engine(
        response={
            "zone_status": {
                "opcode": 0x20,
                "fields": {
                    "zone": {"offset": 0, "transform": "add1"},
                    "bass": {"offset": 1, "transform": "signed"},
                    "treble": {"offset": 2, "transform": "unheard_of"},
                    "volume": {"offset": 90},
                    "broken": "x",
                },
            },
            "note": "not a mapping",
        }
    )
    parsed = engine.parse_response(b"\x55\x06\x20\x00\xfe\x09\x00")
    assert parsed is not None
    assert (parsed["zone"], parsed["bass"], parsed["treble"]) == (1, -2, 9)
    assert "volume" not in parsed
    assert "broken" not in parsed


# ─── Profile files ───────────────────────────────────────────────────────────


def test_a_broken_profile_file_does_not_hide_the_others(tmp_path: Path) -> None:
    (tmp_path / "bad.yaml").write_text("name: [unclosed")
    (tmp_path / "good.yaml").write_text("name: Mine\nzones: 2\n")
    assert list(load_custom_profiles(str(tmp_path))) == ["Mine (Custom)"]
    choices = get_profile_choices(str(tmp_path))
    assert "Mine (Custom)" in choices
    assert choices == sorted(choices)


# ─── Connection ──────────────────────────────────────────────────────────────


async def test_connect_without_the_serial_library_says_what_to_install(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(connection_module, "serial_asyncio", None)
    with pytest.raises(ImportError, match="pyserial-asyncio-fast"):
        await connection(NAD).connect()


async def test_wake_up_bytes_come_first(monkeypatch: pytest.MonkeyPatch) -> None:
    device = FakeDevice(monkeypatch, lambda _: b"Main.Power=On\r")
    conn = connection(NAD, init_sequence=["\r\r"])
    await conn.connect()
    assert device.sent[0] == b"\r\r"
    await conn.disconnect()


async def test_command_the_device_lacks_is_refused(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    device = FakeDevice(monkeypatch, lambda _: b"Main.Power=On\r")
    conn = connection(NAD)
    await conn.connect()
    sent = len(device.sent)
    assert await conn.send_command("no_such_command") is False
    assert len(device.sent) == sent
    await conn.disconnect()


async def test_late_replies_do_not_confirm_the_next_command(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    device = FakeDevice(monkeypatch, lambda _: b"Main.Power=On\r")
    conn = connection(NAD)
    await conn.connect()
    device.answer = lambda _: b""
    device.push(b"Main.Power=On\r")
    await settle()
    assert await conn.send_command("power_on") is False
    await conn.disconnect()


async def test_reply_about_another_setting_does_not_confirm(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    device = FakeDevice(monkeypatch, lambda _: b"Main.Power=On\r")
    conn = connection(NAD)
    await conn.connect()
    device.answer = lambda _: b"Main.Volume=-20\r"
    assert await conn.send_command("power_off", zone=1) is False
    # A setting we have no family for can't contradict anything.
    device.answer = lambda _: b"Main.Model=C368\r"
    assert await conn.send_command("power_off", zone=1) is True
    await conn.disconnect()


async def test_engine_crash_while_sending_reports_failure(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    FakeDevice(monkeypatch, lambda _: b"Main.Power=On\r")
    conn = connection(NAD)
    await conn.connect()

    def crash(_: Any) -> bytes:
        raise RuntimeError("bug in a profile")

    monkeypatch.setattr(conn.engine, "frame_to_bytes", crash)
    assert await conn.send_command("power_on") is False
    assert conn.connected
    await conn.disconnect()


async def test_read_error_goes_offline_and_reconnects(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(connection_module, "RECONNECT_DELAY_FAST", 0.01)
    device = FakeDevice(monkeypatch, lambda _: b"Main.Power=On\r")
    conn = connection(NAD)
    seen: list[bool] = []
    conn.add_listener(lambda _zone, _state: seen.append(conn.connected))
    await conn.connect()
    assert device.writer is not None
    device.writer.reader.set_exception(OSError("unplugged"))
    async with asyncio.timeout(2):
        while device.opens < 2 or not conn.connected:  # noqa: ASYNC110
            await asyncio.sleep(0.01)
    assert False in seen, "the entities were never told"
    await conn.disconnect()


async def test_silent_login_is_retried_not_reauthenticated(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Noise, then nothing: that is a device still starting up."""
    FakeDevice(monkeypatch, lambda _: b"booting\n")
    with pytest.raises(ConnectionError):
        await connection(RTI).connect()


async def test_notify_for_an_unknown_zone_is_harmless() -> None:
    conn = AsyncSerialConnection(
        port="demo", engine=create_engine(load_builtin_profiles()[AMC]), demo_mode=True
    )
    called: list[int] = []
    remove = conn.add_listener(lambda zone, _state: called.append(zone))
    conn.notify_zone(99)
    remove()
    remove()
    conn.notify_zone(1)
    assert called == []


async def test_json_device_without_a_login_connects(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    device = FakeDevice(monkeypatch, lambda _: b"")
    conn = AsyncSerialConnection(port="/dev/ttyUSB0", engine=json_engine())
    await conn.connect()
    assert conn.connected
    assert device.sent == []
    await conn.disconnect()


async def test_session_refused_in_the_middle_fails_the_command(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    device = FakeDevice(monkeypatch, lambda _: b'{"type":"login","status":200}\n')
    conn = connection(RTI)
    await conn.connect()
    device.answer = lambda _: b'{"type":"login","status":401}\n'
    assert await conn.send_command("power_on", zone=1) is False
    await conn.disconnect()


async def test_model_reply_answers_the_poll_of_a_one_zone_amp(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The AMC XIA has no status command; its probe gets a device-wide reply."""
    FakeDevice(monkeypatch, lambda _: b"Main.Power=On\r")
    conn = connection(NAD)
    await conn.connect()
    monkeypatch.setattr(conn.engine, "parse_response", lambda _: {"global": "model"})
    assert await conn.send_command("status", zone=1) is True
    assert await conn.send_command("volume_up", zone=1) is False
    await conn.disconnect()


async def test_polling_stops_when_the_link_drops_between_zones(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(connection_module, "STATE_REFRESH_INTERVAL", 0.01)
    FakeDevice(monkeypatch, lambda _: b"")
    conn = AsyncSerialConnection(port="/dev/ttyUSB0", engine=json_engine())
    await conn.connect()
    polled: list[int] = []

    async def poll(zone: int) -> None:
        polled.append(zone)
        conn._connected = False

    monkeypatch.setattr(conn, "_poll_zone", poll)
    await asyncio.sleep(0.05)
    assert polled == [1]
    await conn.disconnect()


def test_tone_cut_is_never_sent_as_a_boost() -> None:
    engine = text_engine(commands={"bass_set": "B{level:02d}"})
    assert engine.format_command("bass_set", level=3) == "B03\r"
    assert engine.format_command("bass_set", level=-3) == "B00\r"


def test_no_second_zone_prefix_to_try() -> None:
    assert text_engine().switch_to_fallback_prefix() is False


def test_defaults_for_engines_that_declare_nothing() -> None:
    for engine in (json_engine(), binary_engine()):
        assert engine.source_command_map == {}
        assert engine.volume_min == 0
    assert (
        binary_engine(features={"unsolicited_updates": False}).has_unsolicited_updates
        is False
    )


def test_binary_framing_edges() -> None:
    engine = binary_engine()
    assert engine.frame_to_bytes("AB") == b"AB"
    # Only the start byte has arrived: wait for the length.
    assert engine.extract_frames(b"\x55") == ([], b"\x55")
    two = binary_engine(binary={"start_bytes": [0xF0, 0x01]})
    assert two.parse_response(b"\xf0\x01\x05") is None


def test_binary_end_delimited_checksum_rules() -> None:
    checked = binary_engine(binary={"end_byte": 0xF7})
    assert checked.extract_frames(b"\x55\x01\xf7") == ([], b"")
    unchecked = binary_engine(binary={"end_byte": 0xF7, "checksum": "none"})
    assert unchecked.extract_frames(b"\x55\x01\xf7") == ([b"\x55\x01\xf7"], b"")


def test_binary_tone_without_a_bias_is_sent_as_is() -> None:
    engine = binary_engine(
        commands={"bass_set": {"opcode": 0x30, "data": ["{zone}", "{level}"]}},
        response={"note": "not a mapping", "list": {"opcode": 9, "fields": []}},
    )
    frame = engine.format_command("bass_set", zone=1, level=4)
    assert frame is not None
    assert frame[-2] == 4


def test_a_broken_shipped_profile_does_not_hide_the_others(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    (tmp_path / "bad.yaml").write_text("name: [unclosed")
    (tmp_path / "good.yaml").write_text("name: Good")
    monkeypatch.setattr(profile_loader, "BUILTIN_PROFILES_DIR", tmp_path)
    assert list(load_builtin_profiles()) == ["Good"]


async def test_command_while_offline_fails_and_starts_recovery(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(connection_module, "RECONNECT_DELAY_FAST", 0.01)
    device = FakeDevice(monkeypatch, lambda _: b"Main.Power=On\r")
    conn = connection(NAD)
    await conn.connect()
    conn._connected = False
    assert await conn.send_command("power_on", zone=1) is False
    async with asyncio.timeout(2):
        while device.opens < 2 or not conn.connected:  # noqa: ASYNC110
            await asyncio.sleep(0.01)
    await conn.disconnect()


async def test_any_reply_confirms_a_command_for_the_whole_device(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    device = FakeDevice(monkeypatch, lambda _: b"Main.Power=On\r")
    conn = connection(NAD)
    await conn.connect()
    device.answer = lambda _: b"Main.Volume=-20\r"
    assert await conn.send_command("power_off") is True
    await conn.disconnect()
