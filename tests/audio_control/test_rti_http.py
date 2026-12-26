"""Exercise the RTI HTTP transport against the real capture and a local amp stub."""

from __future__ import annotations

import asyncio
import json
import logging
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import timedelta
from pathlib import Path
from unittest.mock import patch

import pytest
from aiohttp import ClientConnectionError, web
from aiohttp.test_utils import TestServer
from homeassistant.config_entries import ConfigEntryState
from homeassistant.const import CONF_HOST, CONF_PORT
from homeassistant.core import HomeAssistant, State
from homeassistant.data_entry_flow import FlowResultType
from homeassistant.helpers import device_registry as dr
from homeassistant.helpers import entity_registry as er
from homeassistant.util import dt as dt_util
from pytest_aiohttp.plugin import AiohttpServer
from pytest_homeassistant.common import (
    MockConfigEntry,
    async_fire_time_changed,
)

from custom_components.audio_control.const import (
    CONF_DEVICE_PROFILE,
    CONF_NUM_ZONES,
    DOMAIN,
)
from custom_components.audio_control.diagnostics import (
    async_get_config_entry_diagnostics,
)

FIXTURES = Path(__file__).parent / "fixtures"
REAL_AD810 = "fixture_ad810_get_zones_vol26.json"
SYNTHETIC_AD46 = "fixture_ad46_get_zones_SYNTHETIC.json"
LOGGER = "custom_components.audio_control.rti_http"
RTI_HTTP_OPTION = "RTI AD-810-100 / AD-46-100 (HTTP read-only)"


@dataclass
class Amp:
    body: str
    status: int = 200
    headers: dict[str, str] = field(default_factory=dict)
    delayed: asyncio.Event | None = None
    requests: list[tuple[str, str]] = field(default_factory=list)

    async def reply(self, request: web.Request) -> web.StreamResponse:
        self.requests.append((request.method, request.path_qs))
        if self.delayed is not None:
            # Send 200 headers promptly but stall the body to test the total timeout.
            response = web.StreamResponse(headers={"Content-Type": "text/plain"})
            await response.prepare(request)
            await self.delayed.wait()
            return response
        return web.Response(
            status=self.status,
            content_type="text/plain",
            text=self.body,
            headers=self.headers,
        )


@pytest.fixture
def capture() -> Callable[[str], str]:
    """Load the primary capture, or the explicitly synthetic six-row variant."""

    def load(name: str = REAL_AD810) -> str:
        return (FIXTURES / name).read_text(encoding="utf-8")

    return load


@pytest.fixture
async def amp(
    aiohttp_server: AiohttpServer, capture: Callable[[str], str], socket_enabled: None
) -> tuple[Amp, TestServer]:
    device = Amp(capture(REAL_AD810))
    app = web.Application()
    app.router.add_route("*", "/{path:.*}", device.reply)
    return device, await aiohttp_server(app, host="127.0.0.1")


@pytest.fixture(autouse=True)
def _enable_custom_integrations(enable_custom_integrations: None) -> None:
    """Let HA load custom_components from the repository."""


def new_entry(server: TestServer) -> MockConfigEntry:
    return MockConfigEntry(
        domain=DOMAIN,
        version=3,
        title=RTI_HTTP_OPTION,
        data={
            CONF_DEVICE_PROFILE: RTI_HTTP_OPTION,
            CONF_HOST: server.host,
            CONF_PORT: server.port,
            CONF_NUM_ZONES: 2,  # The HTTP response is the authority.
        },
    )


async def setup(hass: HomeAssistant, server: TestServer) -> MockConfigEntry:
    entry = new_entry(server)
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    return entry


def output_entry(
    hass: HomeAssistant,
    entry: MockConfigEntry,
    index: int,
    *,
    channel: int | None = None,
) -> er.RegistryEntry:
    registry = er.async_get(hass)
    suffix = f"_channel_{channel}" if channel is not None else ""
    entity_id = registry.async_get_entity_id(
        "media_player", DOMAIN, f"ac_{entry.entry_id}_output_{index}{suffix}"
    )
    assert entity_id is not None
    output = registry.async_get(entity_id)
    assert output is not None
    return output


def output_state(
    hass: HomeAssistant,
    entry: MockConfigEntry,
    index: int,
    *,
    channel: int | None = None,
) -> State:
    state = hass.states.get(output_entry(hass, entry, index, channel=channel).entity_id)
    assert state is not None
    return state


def reading(
    hass: HomeAssistant, entry: MockConfigEntry, suffix: str, domain: str = "sensor"
) -> State:
    entity_id = er.async_get(hass).async_get_entity_id(
        domain, DOMAIN, f"ac_{entry.entry_id}_{suffix}"
    )
    assert entity_id is not None
    value = hass.states.get(entity_id)
    assert value is not None
    return value


async def poll(hass: HomeAssistant, seconds: int = 5) -> None:
    async_fire_time_changed(hass, dt_util.utcnow() + timedelta(seconds=seconds))
    await hass.async_block_till_done(wait_background_tasks=True)


@pytest.mark.parametrize(("fixture", "count"), [(REAL_AD810, 10), (SYNTHETIC_AD46, 6)])
async def test_text_plain_capture_and_zone_count(
    hass: HomeAssistant,
    amp: tuple[Amp, TestServer],
    capture: Callable[[str], str],
    fixture: str,
    count: int,
) -> None:
    device, server = amp
    device.body = capture(fixture)
    entry = await setup(hass, server)
    entries = er.async_entries_for_config_entry(er.async_get(hass), entry.entry_id)
    assert (
        len([entity for entity in entries if entity.domain == "media_player"]) == count
    )
    assert len({entity.device_id for entity in entries}) == 1
    assert reading(hass, entry, "connection", "binary_sensor").state == "on"
    assert output_state(hass, entry, count - 1).state == "on"
    first = output_state(hass, entry, 0)
    assert "Zone 1" in first.name
    assert first.attributes["source"] == "Source 1"
    assert first.attributes["volume_level"] == 0.26
    assert first.attributes["is_volume_muted"] is False
    assert first.attributes["supported_features"] == 0
    second = output_state(hass, entry, 1)
    assert second.attributes["volume_level"] == 0.10
    assert reading(hass, entry, "output_0_volume").state == "26"
    assert reading(hass, entry, "output_0_max_volume").state == "45"
    assert reading(hass, entry, "output_0_startup_volume").state == "20"
    assert reading(hass, entry, "output_0_dsp_preset").state == "Preset 1"
    assert output_state(hass, entry, count - 1).attributes["source"] == (
        "Zone 8 feed" if count == 10 else "Zone 4 feed"
    )
    assert device.requests == [("GET", "/get.zones")]

    await poll(hass)
    assert device.requests == [("GET", "/get.zones")] * 2
    assert await hass.config_entries.async_unload(entry.entry_id)
    await poll(hass)
    assert device.requests == [("GET", "/get.zones")] * 2


async def test_update_scalar_split_mono_and_reordered_names(
    hass: HomeAssistant, amp: tuple[Amp, TestServer]
) -> None:
    device, server = amp
    entry = await setup(hass, server)
    first = output_entry(hass, entry, 8)
    payload = json.loads(device.body)
    payload["zones"][8].update(
        mono_stereo=[1],
        name=["Left Studio", "Right Studio"],
        volume=[20, 5],
        max_volume=[40, 50],
        mute_state=[1, 0],
        primary_source_index=[1, 100],
    )
    payload["zones"][1].update(
        name="Zone 1",
        volume=11,
        max_volume=25,
        mute_state=1,
        primary_source_index=100,
    )
    payload["zones"][2].update(
        volume=11, max_volume=25, mute_state=1, primary_source_index=0
    )
    payload["zones"].reverse()
    # Insert raw controls even inside a JSON token and a quoted name.
    device.body = (
        ("\t\r\n\0" + json.dumps(payload))
        .replace("Left Studio", "Le\0ft Stu\ndio")
        .replace('"version"', '"ver\tsion"')
    )
    await poll(hass)

    updated = output_entry(hass, entry, 8)
    assert updated.entity_id == first.entity_id
    assert updated.device_id == first.device_id
    aggregate = output_state(hass, entry, 8)
    assert "Left Studio / Right Studio" in aggregate.name
    assert "volume_level" not in aggregate.attributes
    first_channel = output_state(hass, entry, 8, channel=0)
    assert "Left Studio" in first_channel.name
    assert first_channel.attributes["source"] == "Source 2"
    assert first_channel.attributes["volume_level"] == 0.20
    assert first_channel.attributes["is_volume_muted"] is True
    second_channel = output_state(hass, entry, 8, channel=1)
    assert "Right Studio" in second_channel.name
    assert second_channel.state == "off"
    assert reading(hass, entry, "output_8_channel_1_volume").state == "5"
    assert reading(hass, entry, "output_8_channel_1_max_volume").state == "50"

    off = output_state(hass, entry, 1)
    assert "Zone 1" in off.name
    assert off.state == "off"
    assert "source" not in off.attributes
    scalar = output_state(hass, entry, 2)
    assert scalar.attributes["source"] == "Source 1"
    assert scalar.attributes["is_volume_muted"] is True
    assert scalar.attributes["volume_level"] == 0.11
    assert device.requests == [("GET", "/get.zones")] * 2

    split_body = device.body
    device.body = (FIXTURES / REAL_AD810).read_text(encoding="utf-8")
    await poll(hass)
    assert output_state(hass, entry, 8, channel=0).state == "unavailable"
    assert output_state(hass, entry, 8, channel=1).state == "unavailable"
    assert output_state(hass, entry, 8).attributes["volume_level"] == 0.10

    device.body = split_body
    await poll(hass)
    assert output_state(hass, entry, 8, channel=0).entity_id == first_channel.entity_id
    assert output_state(hass, entry, 8, channel=1).entity_id == second_channel.entity_id
    assert device.requests == [("GET", "/get.zones")] * 4


@pytest.mark.parametrize(
    ("status", "fault", "log"),
    [
        (503, "SECRET_BODY", "returned HTTP 503"),
        (302, "SECRET_BODY", "returned HTTP 302"),
        (200, "", "Invalid /get.zones response"),
        (200, "SECRET_BODY invalid JSON", "Invalid /get.zones response"),
        (200, "wrong_zone_type", "Invalid /get.zones response"),
        (200, "unknown_version", "Unsupported /get.zones version"),
    ],
)
async def test_failures_log_once_and_recover(
    hass: HomeAssistant,
    amp: tuple[Amp, TestServer],
    caplog: pytest.LogCaptureFixture,
    *,
    status: int,
    fault: str,
    log: str,
) -> None:
    device, server = amp
    entry = await setup(hass, server)
    original = device.body
    if fault in {"wrong_zone_type", "unknown_version"}:
        payload = json.loads(original)
        if fault == "wrong_zone_type":
            payload["zones"][-1]["volume"] = True
        else:
            payload["version"] = "SECRET_BODY_2.0.0"
        fault = json.dumps(payload)

    device.status = status
    device.body = fault
    device.headers = {"Location": "/get.dashboard"} if status == 302 else {}
    caplog.set_level(logging.DEBUG, logger=LOGGER)
    for _ in range(2):
        await poll(hass)
        assert output_state(hass, entry, 0).state == "unavailable"
        assert output_state(hass, entry, 9).state == "unavailable"
        assert reading(hass, entry, "connection", "binary_sensor").state == "off"
        assert reading(hass, entry, "output_0_max_volume").state == "unavailable"

    assert (
        len(
            [
                record
                for record in caplog.records
                if log in record.getMessage() and record.levelno == logging.ERROR
            ]
        )
        == 1
    )
    assert "SECRET_BODY" not in caplog.text
    await poll(hass)
    assert device.requests == [("GET", "/get.zones")] * 3

    device.status = 200
    device.body = original
    await poll(hass, 10)
    assert output_state(hass, entry, 0).state == "on"
    assert output_state(hass, entry, 9).state == "on"
    assert device.requests == [("GET", "/get.zones")] * 4


async def test_five_second_body_timeout_then_recovery(
    hass: HomeAssistant,
    amp: tuple[Amp, TestServer],
    caplog: pytest.LogCaptureFixture,
) -> None:
    device, server = amp
    entry = await setup(hass, server)
    delayed = asyncio.Event()
    device.delayed = delayed
    # Use the real timeout context with a shorter deadline for this test.
    timeout = asyncio.timeout
    try:
        with patch(
            "custom_components.audio_control.rti_http.asyncio.timeout",
            side_effect=lambda seconds: timeout(0.05 if seconds == 5 else seconds),
        ) as timeout_mock:
            await poll(hass)
            assert any(call.args == (5,) for call in timeout_mock.call_args_list)
    finally:
        device.delayed = None
        delayed.set()
    assert output_state(hass, entry, 0).state == "unavailable"
    assert "/get.zones request timed out" in caplog.text
    await poll(hass)
    assert output_state(hass, entry, 0).state == "on"
    assert device.requests == [("GET", "/get.zones")] * 3


async def test_request_failure_at_startup_discovers_outputs_after_recovery(
    hass: HomeAssistant,
    amp: tuple[Amp, TestServer],
) -> None:
    device, server = amp
    with patch("aiohttp.ClientSession._request", side_effect=ClientConnectionError):
        entry = await setup(hass, server)
        assert entry.state is ConfigEntryState.LOADED
        assert reading(hass, entry, "connection", "binary_sensor").state == "off"
        assert all(
            entity.domain != "media_player"
            for entity in er.async_entries_for_config_entry(
                er.async_get(hass), entry.entry_id
            )
        )
    await poll(hass)
    assert output_state(hass, entry, 0).state == "on"
    assert device.requests == [("GET", "/get.zones")]

    diagnostics = await async_get_config_entry_diagnostics(hass, entry)
    assert diagnostics["config_entry"][CONF_HOST] == "**REDACTED**"
    assert len(diagnostics["zone_states"]) == 10
    assert diagnostics["zone_states"]["0"]["channels"][0]["max_volume"] == 45


async def test_http_config_flow(
    hass: HomeAssistant, amp: tuple[Amp, TestServer]
) -> None:
    device, server = amp
    with patch(
        "custom_components.audio_control.config_flow._test_port",
        side_effect=AssertionError("HTTP config must not probe the serial port"),
    ):
        result = await hass.config_entries.flow.async_init(
            DOMAIN,
            context={"source": "user"},
            data={CONF_DEVICE_PROFILE: RTI_HTTP_OPTION, CONF_PORT: "demo"},
        )
        assert result["step_id"] == "http_host"
        flow_id = result["flow_id"]
        assert result["data_schema"]({CONF_HOST: "rti.local"})[CONF_PORT] == 80
        result = await hass.config_entries.flow.async_configure(
            flow_id, {CONF_HOST: "http://rti.local/get.dashboard", CONF_PORT: 80}
        )
        assert result["errors"] == {CONF_HOST: "invalid_host"}
        result = await hass.config_entries.flow.async_configure(
            flow_id, {CONF_HOST: server.host, CONF_PORT: server.port}
        )
        assert result["type"] is FlowResultType.CREATE_ENTRY
        assert result["data"][CONF_HOST] == server.host
        assert result["data"][CONF_PORT] == server.port
        assert not result["result"].supports_options
        await hass.async_block_till_done()
    assert device.requests == [("GET", "/get.zones")]


async def test_configuration_updates_from_the_same_snapshot(
    hass: HomeAssistant, amp: tuple[Amp, TestServer]
) -> None:
    device, server = amp
    entry = await setup(hass, server)
    registry = er.async_get(hass)
    devices = dr.async_get(hass)
    first = output_entry(hass, entry, 0)
    registry.async_update_entity(first.entity_id, name="My Test Zone")
    assert first.device_id is not None
    devices.async_update_device(first.device_id, name_by_user="My Rack")
    payload = json.loads(device.body)
    payload["amp_name"] = "Factory Rack"
    payload["source_list"][0]["name"] = "Turntable"
    payload["preset_list"][1]["name"] = "Room EQ"
    payload["zones"][0].update(
        name="Listening Room", volume=[14], max_volume=[45], startup_volume=[30]
    )
    payload["zones"][7]["name"] = "Den"
    payload["zones"][0]["user"] = {"password": "PRIVATE_PAYLOAD"}
    payload["user"] = {"password": "PRIVATE_PAYLOAD"}
    device.body = json.dumps(payload)
    await poll(hass)
    assert reading(hass, entry, "output_0_volume").state == "14"
    assert reading(hass, entry, "output_0_max_volume").state == "45"
    assert reading(hass, entry, "output_0_startup_volume").state == "30"
    assert reading(hass, entry, "output_0_dsp_preset").state == "Room EQ"
    assert reading(hass, entry, "output_0_source").state == "Turntable"
    connection = reading(hass, entry, "connection", "binary_sensor")
    assert connection.attributes["sources"][0] == "Turntable"
    assert connection.attributes["presets"][1] == "Room EQ"
    assert output_state(hass, entry, 9).attributes["source"] == "Den feed"
    assert output_state(hass, entry, 0).attributes["volume_level"] == 0.14
    assert output_entry(hass, entry, 0).original_name == "Listening Room"
    assert "My Test Zone" in output_state(hass, entry, 0).name
    updated_device = devices.async_get(first.device_id)
    assert updated_device is not None
    assert updated_device.name == "Factory Rack"
    assert updated_device.name_by_user == "My Rack"
    assert "PRIVATE_PAYLOAD" not in repr(entry.runtime_data.data)

    payload["zones"][0]["max_volume"] = [65]
    payload["zones"].pop(1)
    device.body = json.dumps(payload)
    await poll(hass)
    assert reading(hass, entry, "output_0_max_volume").state == "65"
    assert output_state(hass, entry, 0).attributes["volume_level"] == 0.14
    assert output_state(hass, entry, 1).state == "unavailable"

    payload["zones"][0]["max_volume"] = [False]
    payload["zones"][0]["volume"] = [50]
    device.body = json.dumps(payload)
    await poll(hass)
    assert reading(hass, entry, "output_0_max_volume").state == "unavailable"
    assert reading(hass, entry, "output_0_volume").state == "50"
    assert device.requests == [("GET", "/get.zones")] * 4


async def test_migrate_output_device_and_keep_registry_overrides(
    hass: HomeAssistant, amp: tuple[Amp, TestServer]
) -> None:
    device, server = amp
    entry = new_entry(server)
    entry.add_to_hass(hass)
    devices = dr.async_get(hass)
    legacy = devices.async_get_or_create(
        config_entry_id=entry.entry_id,
        identifiers={(DOMAIN, f"{entry.entry_id}_output_0")},
        name="Old amp label",
    )
    devices.async_update_device(legacy.id, name_by_user="My Test Zone Output")
    registry = er.async_get(hass)
    original = registry.async_get_or_create(
        "media_player",
        DOMAIN,
        f"ac_{entry.entry_id}_output_0",
        config_entry=entry,
        device_id=legacy.id,
        suggested_object_id="old_rti_test_zone",
        has_entity_name=True,
    )
    registry.async_update_entity(
        original.entity_id, new_entity_id="media_player.custom_test_zone"
    )
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    migrated = output_entry(hass, entry, 0)
    assert migrated.entity_id == "media_player.custom_test_zone"
    assert migrated.unique_id == original.unique_id
    assert migrated.name == "My Test Zone Output"
    assert migrated.original_name == "Zone 1"
    assert migrated.device_id != legacy.id
    assert migrated.device_id == output_entry(hass, entry, 9).device_id
    assert devices.async_get(legacy.id) is not None
    assert device.requests == [("GET", "/get.zones")]


async def test_optional_entities_use_cache_and_default_to_disabled(
    hass: HomeAssistant, amp: tuple[Amp, TestServer]
) -> None:
    device, server = amp
    entry = await setup(hass, server)
    registry = er.async_get(hass)
    sensor_id = registry.async_get_entity_id(
        "sensor", DOMAIN, f"ac_{entry.entry_id}_output_0_delay_ms"
    )
    assert sensor_id is not None
    assert hass.states.get(sensor_id) is None
    registry.async_update_entity(sensor_id, disabled_by=None)
    assert await hass.config_entries.async_reload(entry.entry_id)
    await hass.async_block_till_done()
    assert reading(hass, entry, "output_0_delay_ms").state == "0.0"
    payload = json.loads(device.body)
    payload["zones"][0]["delay_ms"] = [4.75]
    device.body = json.dumps(payload)
    await poll(hass)
    assert reading(hass, entry, "output_0_delay_ms").state == "4.75"
    assert device.requests == [("GET", "/get.zones")] * 3
