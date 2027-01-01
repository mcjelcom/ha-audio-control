"""A scripted device behind the real connection code.

Tests give it a function from "bytes we sent" to "bytes it answers", so the
shipped profiles run end to end: formatting, framing, parsing, correlation.
"""

from __future__ import annotations

import asyncio
import copy
from collections.abc import Callable
from typing import Any

import pytest
from rs232_protocol import connection as connection_module
from rs232_protocol import create_engine
from rs232_protocol.connection import AsyncSerialConnection
from rs232_protocol.profile_loader import load_builtin_profiles

from custom_components.audio_control.rs232_protocol import (
    connection as ha_connection_module,
)

Answer = Callable[[bytes], bytes]


class FakeWriter:
    """StreamWriter stand-in that feeds the scripted answer to the reader."""

    def __init__(self, reader: asyncio.StreamReader, device: FakeDevice) -> None:
        self.reader = reader
        self.device = device
        self.closed = False

    def write(self, data: bytes) -> None:
        self.device.sent.append(data)
        if reply := self.device.answer(data):
            self.reader.feed_data(reply)

    async def drain(self) -> None:
        return None

    def close(self) -> None:
        self.closed = True
        if self.device.close_error:
            raise self.device.close_error

    async def wait_closed(self) -> None:
        return None


class FakeDevice:
    """Installs itself as the serial layer; every open() gets a new link."""

    def __init__(self, monkeypatch: pytest.MonkeyPatch, answer: Answer) -> None:
        self.answer = answer
        self.sent: list[bytes] = []
        self.opens = 0
        self.open_error: Exception | None = None
        self.close_error: Exception | None = None
        self.writer: FakeWriter | None = None
        device = self

        class Serial:
            @staticmethod
            async def open_serial_connection(**_: Any) -> Any:
                device.opens += 1
                if device.open_error:
                    raise device.open_error
                reader = asyncio.StreamReader()
                device.writer = FakeWriter(reader, device)
                return reader, device.writer

        # The library is importable under two names; each has its own module.
        for module in (connection_module, ha_connection_module):
            monkeypatch.setattr(module, "serial_asyncio", Serial)

    def push(self, data: bytes) -> None:
        """Something the device says on its own."""
        assert self.writer is not None
        self.writer.reader.feed_data(data)

    def hang_up(self) -> None:
        assert self.writer is not None
        self.writer.reader.feed_eof()


def connection(profile_name: str, **serial: Any) -> AsyncSerialConnection:
    """A connection using a shipped profile, with its delays cut for tests."""
    profile = copy.deepcopy(load_builtin_profiles()[profile_name])
    profile["serial"].update(
        {"command_delay_ms": 1, "response_timeout_s": 0.05, "retry_count": 0} | serial
    )
    return AsyncSerialConnection(port="/dev/ttyUSB0", engine=create_engine(profile))


async def settle() -> None:
    """Let the read loop process what was fed."""
    for _ in range(10):
        await asyncio.sleep(0)
