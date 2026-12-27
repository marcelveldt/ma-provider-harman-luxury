"""Receivers in this process that speak the protocols of JBL and Arcam."""

from __future__ import annotations

import asyncio
from abc import ABC, abstractmethod

REQUEST = 0xF0
END = 0x0D
# what some infrared codes of an Arcam receiver set
INFRARED = {123: (0x00, 1), 124: (0x00, 0), 26: (0x0E, 0), 120: (0x0E, 1), 98: (0x1D, 2)}


class FakeReceiver(ABC):
    """A receiver with a value per command."""

    def __init__(self, values: dict[int, int]) -> None:
        """
        Initialize the receiver.

        :param values: The data byte of each command it knows.
        """
        self.values = values
        # commands it refuses, with the error code it answers
        self.refuses: dict[int, int] = {}
        # the commands it was sent, without the requests for a value
        self.commands: list[bytes] = []
        self.requests: list[int] = []
        self.port = 0
        self._server: asyncio.Server | None = None
        self._writers: set[asyncio.StreamWriter] = set()

    @property
    def connections(self) -> int:
        """Return how many connections it has now."""
        return len(self._writers)

    async def start(self) -> None:
        """Take connections on a free port, or on the port it had before."""
        self._server = await asyncio.start_server(self._serve, "127.0.0.1", self.port)
        self.port = self._server.sockets[0].getsockname()[1]

    async def close(self) -> None:
        """Drop the connections and take no new ones."""
        assert self._server is not None
        self._server.close()
        self.drop_connections()
        await self._server.wait_closed()

    def drop_connections(self) -> None:
        """Drop the connections."""
        for writer in list(self._writers):
            writer.close()

    def change(self, command: int, value: int) -> None:
        """Change a value as its remote control does, which it tells every connection."""
        self.values[command] = value
        for writer in self._writers:
            writer.write(self.answer(command, 0, bytes([value])))

    @abstractmethod
    def answer(self, command: int, error: int, data: bytes) -> bytes:
        """Return a message of the receiver."""

    @abstractmethod
    def handle(self, packet: bytes) -> bytes:
        """Return the answer to what a connection sent at once."""

    def value_answer(self, packet: bytes, command: int, value: int, unknown: int) -> bytes:
        """
        Return the answer to a request for a value or to a new value.

        :param packet: The packet that holds it.
        :param command: The command.
        :param value: Its data byte.
        :param unknown: The error code for a command it does not know.
        """
        if value == REQUEST:
            self.requests.append(command)
        else:
            self.commands.append(packet)
        if (error := self.refuses.get(command)) or command not in self.values:
            return self.answer(command, error or unknown, b"")
        if value != REQUEST:
            self.values[command] = value
        return self.answer(command, 0, bytes([self.values[command]]))

    async def _serve(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        self._writers.add(writer)
        try:
            while packet := await reader.read(1024):
                writer.write(self.handle(packet))
        except ConnectionError:
            pass
        finally:
            self._writers.discard(writer)
            writer.close()


class FakeJbl(FakeReceiver):
    """A JBL MA receiver, with the answers of a real MA9100HP."""

    def __init__(self, model: int = 4) -> None:
        """
        Initialize the receiver: on, playing from the network.

        :param model: The code of the model.
        """
        super().__init__(
            {
                0x00: 1,
                0x01: 2,
                0x05: 0x0E,
                0x06: 14,
                0x07: 0,
                0x08: 5,
                0x09: 0,
                0x0A: 50,
                0x0B: 0xFE,
                0x0C: 6,
                0x0D: 1,
                0x0E: 0,
                0x0F: 0,
                0x10: 0,
                0x50: model,
            }
        )
        # after a power cut it ignores everything before the first command of its own protocol
        self.had_power_cut = False

    def answer(self, command: int, error: int, data: bytes) -> bytes:
        """Return a message of the receiver."""
        return bytes([0x02, 0x23, command, error, len(data), *data, END])

    def handle(self, packet: bytes) -> bytes:
        """Return the answer to one command; it refuses anything else, also two at once."""
        if self.had_power_cut and packet[0] != 0x23:
            return b""
        self.had_power_cut = False
        if len(packet) != 5 or packet[0] != 0x23 or packet[2] != 1 or packet[-1] != END:
            return self.answer(packet[1], 0xC4, b"")
        return self.value_answer(packet, packet[1], packet[3], 0xC1)


class FakeArcam(FakeReceiver):
    """An Arcam receiver that takes power, mute and input as infrared codes only."""

    def __init__(self, model: str = "AVR30") -> None:
        """
        Initialize the receiver: on, playing from the network.

        :param model: The model it calls itself.
        """
        super().__init__(
            {
                0x00: 1,
                0x01: 2,
                0x0D: 30,
                0x0E: 1,
                0x10: 1,
                0x1D: 0x0E,
                0x35: 0x82,
                0x36: 3,
                0x37: 4,
                0x38: 0,
            }
        )
        self.model = model

    def answer(self, command: int, error: int, data: bytes) -> bytes:
        """Return a message of the receiver."""
        return bytes([0x21, 0x01, command, error, len(data), *data, END])

    def handle(self, packet: bytes) -> bytes:
        """Return the answer to one command."""
        if packet == b"AMX\r":
            return (
                "AMXB<Device-SDKClass=Receiver><Device-Make=ARCAM>"
                f"<Device-Model={self.model}><Device-Revision=1.0.0>\r"
            ).encode()
        assert packet[:2] == b"\x21\x01"
        if packet[2] == 0x08:
            self.commands.append(packet)
            command, value = INFRARED[packet[5]]
            self.values[command] = value
            return self.answer(0x08, 0, packet[4:6])
        return self.value_answer(packet, packet[2], packet[4], 0x83)
