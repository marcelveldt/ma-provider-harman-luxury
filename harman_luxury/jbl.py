"""
The protocol of the JBL MA receivers.

It is in the document "IP control interface and commands for JBL
MA510/MA710/MA7100HP/MA9100HP" of Harman, version 1.7.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, ClassVar

from .receiver import (
    INPUT,
    MUTE,
    POWER,
    REQUEST,
    SOUND_MODE,
    VOLUME,
    Choice,
    Control,
    Entry,
    Level,
    Message,
    Model,
    Receiver,
    Switch,
)

if TYPE_CHECKING:
    import asyncio

# what every message of the receiver starts with
ANSWER_START = b"\x02\x23"
END = 0x0D
# asks for the model; its answer is the code of the model
IDENTIFY = 0x50

MA510 = "MA510"
MODELS = {1: MA510, 2: "MA710", 3: "MA7100HP", 4: "MA9100HP"}
WITH_DIRAC = {"MA7100HP", "MA9100HP"}
NETWORK = "network"


def frame(command: int, data: bytes) -> bytes:
    """
    Return the bytes of a command.

    :param command: The code of the command.
    :param data: Its data.
    """
    return bytes([0x23, command, len(data), *data, END])


def model_of(code: int) -> Model:
    """
    Return a model of the MA series.

    :param code: The code it gives itself; one that is not known has everything.
    """
    name = MODELS.get(code, "MA series")
    basic = name == MA510
    inputs = [
        Entry("tv", 0x01, "TV (ARC)"),
        *(Entry(f"hdmi_{n}", 0x01 + n, f"HDMI {n}") for n in range(1, 5 if basic else 7)),
        Entry("coax", 0x08, "Coax"),
        Entry("optical", 0x09, "Optical"),
        Entry("analog_1", 0x0A, "Analog 1"),
        Entry("analog_2", 0x0B, "Analog 2"),
        *([] if basic else [Entry("phono", 0x0C, "Phono")]),
        Entry("bluetooth", 0x0D, "Bluetooth"),
        Entry(NETWORK, 0x0E, "Network"),
    ]
    sound_modes = [
        Entry("stereo_2_0", 0x03, "Stereo 2.0"),
        Entry("stereo_2_1", 0x04, "Stereo 2.1"),
        Entry("all_stereo", 0x05, "All Stereo"),
        Entry("native", 0x06, "Native"),
    ]
    room_eq = [Entry("off", 0, "Off"), Entry("ez_set_eq", 1, "EZ Set EQ")]
    dolby_audio = [Entry("music", 1, "Music"), Entry("movie", 2, "Movie")]
    if basic:
        sound_modes.append(Entry("dolby_pro_logic_2", 0x07, "Dolby Pro Logic II"))
    else:
        sound_modes += [
            Entry("dolby_surround", 0x01, "Dolby Surround"),
            Entry("dts_neural_x", 0x02, "DTS Neural:X"),
        ]
        dolby_audio = [Entry("off", 0, "Off"), *dolby_audio, Entry("night", 3, "Night")]
    if name in WITH_DIRAC:
        room_eq.append(Entry("dirac_live", 2, "Dirac Live"))
    controls: list[Control] = [
        Switch(key=POWER, command=0x00),
        Choice(key=INPUT, command=0x05, entries=tuple(inputs)),
        Level(key=VOLUME, command=0x06),
        Switch(key=MUTE, command=0x07),
        Choice(key=SOUND_MODE, command=0x08, entries=tuple(sound_modes)),
        Level(key="bass", command=0x0C, name="Bass", minimum=-12, maximum=12),
        Level(key="treble", command=0x0B, name="Treble", minimum=-12, maximum=12),
        Switch(key="dialog_enhancer", command=0x0E, name="Dialog enhancer"),
        Choice(key="room_eq", command=0x0D, name="Room EQ", entries=tuple(room_eq)),
        Choice(key="dolby_audio", command=0x0F, name="Dolby Audio", entries=tuple(dolby_audio)),
        Choice(
            key="dimmer",
            command=0x01,
            name="Display brightness",
            entries=(
                Entry("full", 0, "100%"),
                Entry("half", 1, "50%"),
                Entry("quarter", 2, "25%"),
                Entry("off", 3, "Off"),
            ),
        ),
    ]
    if not basic:
        controls += [
            Switch(key="dynamic_range_compression", command=0x10, name="Dynamic range compression"),
            Switch(key="party_mode", command=0x09, name="Party mode"),
            Level(key="party_volume", command=0x0A, name="Party mode volume"),
        ]
    return Model("JBL", name, tuple(controls), NETWORK)


class JblReceiver(Receiver):
    """A JBL MA receiver."""

    errors: ClassVar[dict[int, str]] = {
        0xC1: "the receiver does not know this command",
        0xC2: "the receiver does not have this value",
        0xC3: "the receiver can not do this now",
        0xC4: "the receiver expects other data",
    }

    def _frame(self, command: int, data: bytes) -> bytes:
        return frame(command, data)

    async def _read_message(self, reader: asyncio.StreamReader) -> Message:
        while True:
            await reader.readuntil(ANSWER_START)
            command, error, length = await reader.readexactly(3)
            data = await reader.readexactly(length + 1)
            if data[-1] == END:
                return Message(command, error, data[:-1])

    async def _ping(self) -> None:
        # the heartbeat command would start the time to its auto standby again
        await self._request(IDENTIFY, REQUEST)
