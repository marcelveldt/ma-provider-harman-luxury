"""What a receiver can do and the connection to it, apart from the protocol it speaks."""

from __future__ import annotations

import asyncio
import contextlib
from abc import ABC, abstractmethod
from dataclasses import dataclass
from typing import TYPE_CHECKING, ClassVar, NamedTuple

if TYPE_CHECKING:
    import logging
    from collections.abc import Callable

type Value = bool | int | str

PORT = 50000

# the controls every receiver has, by key; every other control is a setting
POWER = "power"
VOLUME = "volume"
MUTE = "mute"
INPUT = "input"
SOUND_MODE = "sound_mode"

# the data byte that asks for a value instead of setting it
REQUEST = 0xF0

CONNECT_TIMEOUT = 10
# a receiver that just woke up can take five seconds to answer to another input
ANSWER_TIMEOUT = 10
# seconds without news after which the receiver is asked whether it is still there
PING_INTERVAL = 60
RECONNECT_DELAY = 5
RECONNECT_DELAY_MAX = 30


class ReceiverError(Exception):
    """The receiver refused a command."""


class ReceiverUnavailableError(ReceiverError):
    """The receiver is not connected or does not answer."""


class Message(NamedTuple):
    """A message of a receiver: the answer to a command, or news of a change."""

    command: int
    # zero for a value, else the reason why the command was refused
    error: int
    data: bytes


class Entry(NamedTuple):
    """A value of a choice."""

    key: str
    code: int
    name: str
    # the infrared code that selects it, on a receiver that takes no direct command for it
    infrared: int | None = None


@dataclass(frozen=True, kw_only=True)
class Control(ABC):
    """Something of a receiver that has a value which can be read and set."""

    key: str
    command: int
    name: str = ""

    @abstractmethod
    def decode(self, code: int) -> Value | None:
        """Return the value of a data byte, None for one that is not known."""

    @abstractmethod
    def encode(self, value: Value) -> int:
        """Return the data byte that sets a value."""

    def infrared(self, value: Value) -> int | None:
        """Return the infrared code that sets a value, None to set it with the command."""
        return None


@dataclass(frozen=True, kw_only=True)
class Switch(Control):
    """A control that is on or off."""

    on: int = 1
    off: int = 0
    infrared_on: int | None = None
    infrared_off: int | None = None

    def decode(self, code: int) -> bool | None:
        """Return whether it is on."""
        return {self.on: True, self.off: False}.get(code)

    def encode(self, value: Value) -> int:
        """Return the data byte for on or off."""
        return self.on if value else self.off

    def infrared(self, value: Value) -> int | None:
        """Return the infrared code for on or off."""
        return self.infrared_on if value else self.infrared_off


@dataclass(frozen=True, kw_only=True)
class Level(Control):
    """A control with a whole number within a range."""

    minimum: int = 0
    maximum: int = 99
    # how -1 is sent: as 0x81 with a sign bit, or as 0xFF
    sign_bit: bool = False

    def decode(self, code: int) -> int | None:
        """Return the number."""
        value = code
        if code > 0x7F:
            value = 0x80 - code if self.sign_bit else code - 0x100
        return value if self.minimum <= value <= self.maximum else None

    def encode(self, value: Value) -> int:
        """Return the data byte for a number, moved into the range."""
        number = max(self.minimum, min(self.maximum, int(value)))
        if number >= 0:
            return number
        return 0x80 - number if self.sign_bit else 0x100 + number


@dataclass(frozen=True, kw_only=True)
class Choice(Control):
    """A control with one of a few named values."""

    entries: tuple[Entry, ...]
    # the bits of the data byte that hold the choice
    mask: int = 0xFF

    def decode(self, code: int) -> str | None:
        """Return the key of the entry."""
        return next((entry.key for entry in self.entries if entry.code == code & self.mask), None)

    def encode(self, value: Value) -> int:
        """Return the data byte for the key of an entry."""
        return self._entry(value).code

    def infrared(self, value: Value) -> int | None:
        """Return the infrared code for the key of an entry."""
        return self._entry(value).infrared

    def _entry(self, value: Value) -> Entry:
        for entry in self.entries:
            if entry.key == value:
                return entry
        msg = f"{self.key} has no {value}"
        raise ReceiverError(msg)


class Model(NamedTuple):
    """What a receiver is and what it has to control."""

    manufacturer: str
    name: str
    # in the order to read them in
    controls: tuple[Control, ...]
    # the key of the input the audio from the network comes in on
    network_input: str


class Receiver(ABC):
    """
    A receiver on the network.

    `run` keeps it connected; `values` then follows the receiver, also when it is operated
    with its remote control, and `on_change` is called after each change.
    """

    errors: ClassVar[dict[int, str]] = {}

    def __init__(self, host: str, port: int, model: Model, logger: logging.Logger) -> None:
        """
        Initialize the receiver, without connecting to it.

        :param host: Its IP address or host name.
        :param port: The TCP port it takes commands on.
        :param model: Its model.
        :param logger: The logger of the provider.
        """
        self.host = host
        self.port = port
        self.model = model
        self.controls = {control.key: control for control in model.controls}
        self.available = False
        self.values: dict[str, Value] = {}
        self.on_change: Callable[[], None] = lambda: None
        self._logger = logger
        self._by_command = {control.command: control for control in self.controls.values()}
        self._writer: asyncio.StreamWriter | None = None
        # the receiver takes one command at a time
        self._command_lock = asyncio.Lock()
        self._asked: tuple[int, asyncio.Future[None]] | None = None
        self._switched_on = asyncio.Event()
        self._reconnect_delay = RECONNECT_DELAY

    def __str__(self) -> str:
        """Return what the receiver is and where."""
        return f"{self.model.manufacturer} {self.model.name} at {self.host}"

    async def run(self) -> None:
        """Keep the receiver connected, until cancelled."""
        while True:
            try:
                await self._connection()
            except* (OSError, EOFError, ReceiverError) as errors:
                self._logger.debug("%s: %r", self, errors.exceptions)
            await asyncio.sleep(self._reconnect_delay)
            self._reconnect_delay = min(self._reconnect_delay * 2, RECONNECT_DELAY_MAX)

    async def set(self, key: str, value: Value) -> None:
        """
        Set a control.

        :param key: The key of the control.
        :param value: The new value.
        :raises ReceiverError: When the receiver refuses it or can not be reached.
        """
        control = self.controls[key]
        if (code := control.infrared(value)) is None:
            await self._request(control.command, control.encode(value))
            return
        await self._send_infrared(code)
        # that only says that the code was taken, so ask for the value; a receiver that went to
        # standby may close the connection instead
        with contextlib.suppress(ReceiverError):
            await self._request(control.command, REQUEST)

    @abstractmethod
    def _frame(self, command: int, data: bytes) -> bytes:
        """Return the bytes of a command."""

    @abstractmethod
    async def _read_message(self, reader: asyncio.StreamReader) -> Message:
        """Return the next message of the receiver."""

    @abstractmethod
    async def _ping(self) -> None:
        """Ask the receiver whether it is there, without keeping it from its auto standby."""

    async def _send_infrared(self, code: int) -> None:
        """Send what a button of the remote control sends."""
        raise NotImplementedError

    async def _request(self, command: int, *data: int) -> None:
        """Send a command and wait until the receiver has answered it."""
        async with self._command_lock:
            if (writer := self._writer) is None:
                msg = f"{self} is not connected"
                raise ReceiverUnavailableError(msg)
            answer: asyncio.Future[None] = asyncio.get_running_loop().create_future()
            self._asked = (command, answer)
            try:
                writer.write(self._frame(command, bytes(data)))
                async with asyncio.timeout(ANSWER_TIMEOUT):
                    await answer
            except TimeoutError as err:
                # start over, as a late answer would pass for that to the next command
                writer.transport.abort()
                msg = f"{self} does not answer"
                raise ReceiverUnavailableError(msg) from err
            finally:
                self._asked = None

    async def _connection(self) -> None:
        """Connect and follow the receiver until the connection is lost."""
        async with asyncio.timeout(CONNECT_TIMEOUT):
            reader, self._writer = await asyncio.open_connection(self.host, self.port)
        try:
            async with asyncio.TaskGroup() as tasks:
                tasks.create_task(self._listen(reader))
                tasks.create_task(self._follow())
        finally:
            writer, self._writer = self._writer, None
            writer.close()
            if self._asked is not None and not self._asked[1].done():
                msg = f"{self} closed the connection"
                self._asked[1].set_exception(ReceiverUnavailableError(msg))
            if self.available:
                self.available = False
                self.on_change()

    async def _follow(self) -> None:
        """Read the state of the receiver, now and each time it was switched on."""
        await self._ping()
        await self._read_values()
        self._reconnect_delay = RECONNECT_DELAY
        self.available = True
        self.on_change()
        while True:
            try:
                async with asyncio.timeout(PING_INTERVAL):
                    await self._switched_on.wait()
            except TimeoutError:
                await self._ping()
            else:
                await self._read_values()

    async def _read_values(self) -> None:
        """Read the value of every control; one the receiver does not give has none."""
        self._switched_on.clear()
        for control in self.controls.values():
            try:
                await self._request(control.command, REQUEST)
            except ReceiverUnavailableError:
                raise
            except ReceiverError as err:
                self._logger.debug("No value of %s: %s", control.key, err)
                self._store(control, None)

    async def _listen(self, reader: asyncio.StreamReader) -> None:
        """Handle the messages of the receiver."""
        while True:
            message = await self._read_message(reader)
            if not message.error and message.data and message.command in self._by_command:
                control = self._by_command[message.command]
                self._store(control, control.decode(message.data[0]))
            if self._asked is None or self._asked[0] != message.command:
                continue
            answer = self._asked[1]
            # done when the wait for it was cancelled or just timed out
            with contextlib.suppress(asyncio.InvalidStateError):
                if message.error:
                    reason = self.errors.get(message.error, f"error {message.error:#x}")
                    answer.set_exception(ReceiverError(f"{self}: {reason}"))
                else:
                    answer.set_result(None)

    def _store(self, control: Control, value: Value | None) -> None:
        """Keep the value a control has now."""
        before = self.values.get(control.key)
        if value == before:
            return
        if value is None:
            del self.values[control.key]
        else:
            self.values[control.key] = value
        if control.key == POWER and value and before is False:
            self._switched_on.set()
        if self.available:
            self.on_change()
