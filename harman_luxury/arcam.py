"""
The protocol of the Arcam, JBL Synthesis and Lexicon receivers and streaming amplifiers.

Arcam and JBL publish it per series: SH289E (AVR5 to AV41), SH274E (AVR390 to AV860),
SH306E (SA30), SH320E (JBL SA750) and SH309E (ST60).
"""

from __future__ import annotations

from dataclasses import replace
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

START = b"\x21"
END = 0x0D
MAIN_ZONE = 0x01
SEND_INFRARED = 0x08
# the system the infrared codes of the main zone belong to
INFRARED_SYSTEM = 0x10
NETWORK = "net"

MAIN_VOLUME = Level(key=VOLUME, command=0x0D)
# the receivers report these over the network, and take them as infrared codes only
RECEIVER_POWER = Switch(key=POWER, command=0x00, infrared_on=123, infrared_off=124)
RECEIVER_MUTE = Switch(key=MUTE, command=0x0E, on=0, off=1, infrared_on=26, infrared_off=120)
RECEIVER_INPUTS = (
    Entry("stb", 0x10, "STB", 100),
    Entry("game", 0x11, "Game", 97),
    Entry("av", 0x03, "AV", 94),
    Entry("sat", 0x04, "SAT", 27),
    Entry("bd", 0x02, "BD", 98),
    Entry("pvr", 0x05, "PVR", 96),
    Entry("cd", 0x01, "CD", 118),
    Entry("aux", 0x08, "AUX", 99),
    Entry("display", 0x09, "Display", 58),
    Entry("fm", 0x0B, "FM", 28),
    Entry("dab", 0x0C, "DAB", 72),
    Entry(NETWORK, 0x0E, "NET", 92),
)
# how they play stereo, which is what Music Assistant sends
RECEIVER_SOUND_MODES = (
    Entry("stereo", 0x01, "Stereo", 107),
    Entry("dolby_surround", 0x04, "Dolby Surround", 110),
    Entry("dts_neo_6_cinema", 0x07, "DTS Neo:6 Cinema", 111),
    Entry("dts_neo_6_music", 0x08, "DTS Neo:6 Music", 112),
    Entry("all_stereo", 0x09, "5/7 Ch Stereo", 69),
    Entry("dts_neural_x", 0x0A, "DTS Neural:X", 113),
)
RECEIVER_SETTINGS = (
    Level(key="bass", command=0x36, name="Bass", minimum=-12, maximum=12, sign_bit=True),
    Level(key="treble", command=0x35, name="Treble", minimum=-12, maximum=12, sign_bit=True),
    Choice(
        key="dimmer",
        command=0x01,
        name="Display brightness",
        entries=(
            Entry("full", 2, "100%", 35),
            Entry("half", 1, "50%", 34),
            Entry("off", 0, "Off", 31),
        ),
    ),
)
# AVR5, AVR10, AVR20, AVR30, AV40, AVR11, AVR21, AVR31, AV41, JBL SDR-35, SDR-38, SDP-55, SDP-58
RECEIVERS = (
    RECEIVER_POWER,
    Choice(
        key=INPUT,
        command=0x1D,
        entries=(
            *RECEIVER_INPUTS,
            Entry("uhd", 0x06, "UHD", 125),
            Entry("bluetooth", 0x12, "Bluetooth", 122),
        ),
    ),
    MAIN_VOLUME,
    RECEIVER_MUTE,
    Choice(
        key=SOUND_MODE,
        command=0x10,
        entries=(
            *RECEIVER_SOUND_MODES,
            Entry("dolby_virtual_height", 0x0D, "Dolby Virtual Height", 115),
            Entry("auro_native", 0x0E, "Auro Native", 103),
            Entry("auro_matic_3d", 0x0F, "Auro-Matic 3D", 71),
            Entry("auro_2d", 0x10, "Auro-2D", 104),
        ),
    ),
    *RECEIVER_SETTINGS,
    Choice(
        key="room_eq",
        command=0x37,
        name="Room EQ",
        entries=(
            Entry("off", 0, "Off"),
            Entry("eq_1", 1, "EQ 1"),
            Entry("eq_2", 2, "EQ 2"),
            Entry("eq_3", 3, "EQ 3"),
        ),
    ),
    Choice(
        key="dolby_audio",
        command=0x38,
        name="Dolby Audio",
        entries=(
            Entry("off", 0, "Off"),
            Entry("movie", 1, "Movie"),
            Entry("music", 2, "Music"),
            Entry("night", 3, "Night"),
        ),
    ),
)
OLDER_RECEIVERS = (
    RECEIVER_POWER,
    Choice(
        key=INPUT,
        command=0x1D,
        entries=(
            *RECEIVER_INPUTS,
            Entry("vcr", 0x06, "VCR", 119),
            Entry("usb", 0x0F, "USB", 93),
        ),
    ),
    MAIN_VOLUME,
    RECEIVER_MUTE,
    Choice(
        key=SOUND_MODE,
        command=0x10,
        entries=(*RECEIVER_SOUND_MODES, Entry("dts_virtual_x", 0x0C, "DTS Virtual:X", 115)),
    ),
    *RECEIVER_SETTINGS,
)
AMPLIFIER_POWER = Switch(key=POWER, command=0x00)
AMPLIFIER_MUTE = Switch(key=MUTE, command=0x0E, on=0, off=1)
AMPLIFIERS = (
    AMPLIFIER_POWER,
    Choice(
        key=INPUT,
        command=0x1D,
        entries=(
            Entry("phono", 0x01, "Phono"),
            Entry("aux", 0x02, "AUX"),
            Entry("pvr", 0x03, "PVR"),
            Entry("av", 0x04, "AV"),
            Entry("stb", 0x05, "STB"),
            Entry("cd", 0x06, "CD"),
            Entry("bd", 0x07, "BD"),
            Entry("sat", 0x08, "SAT"),
            Entry("game", 0x09, "Game"),
            Entry(NETWORK, 0x0B, "NET/USB"),
            Entry("arc", 0x0D, "ARC"),
        ),
        # the other bits tell whether the input has a fixed volume
        mask=0x0F,
    ),
    MAIN_VOLUME,
    AMPLIFIER_MUTE,
)
STREAMERS = (
    AMPLIFIER_POWER,
    Choice(
        key=INPUT,
        command=0x1D,
        entries=(
            Entry("digital_1", 0x01, "Digital 1"),
            Entry("digital_2", 0x02, "Digital 2"),
            Entry("digital_3", 0x03, "Digital 3"),
            Entry("digital_4", 0x04, "Digital 4"),
            Entry(NETWORK, 0x05, "NET/USB"),
        ),
    ),
    MAIN_VOLUME,
    AMPLIFIER_MUTE,
)
OTHER_SERIES = {
    **dict.fromkeys(
        ("AV860", "AVR850", "AVR550", "AVR390", "SR250", "RV-6", "RV-9", "MC-10"), OLDER_RECEIVERS
    ),
    **dict.fromkeys(("SA30", "SA750"), AMPLIFIERS),
    "ST60": STREAMERS,
}
# the values of a series that one model of it does not have
MISSING = {
    "AVR5": {"auro_native", "auro_matic_3d", "auro_2d"},
    "SA750": {"arc"},
}
NOT_SUPPORTED = {
    # they play no audio from the network
    *("SA10", "SA20", "PA240", "PA410", "PA720"),
    # they take other infrared codes
    *("AVR380", "AVR450", "AVR750"),
}


def model_of(manufacturer: str, name: str) -> Model | None:
    """
    Return a model, None for one that is not supported.

    :param manufacturer: The brand, as the device gives it.
    :param name: The name of the model, as the device gives it.
    """
    if name in NOT_SUPPORTED:
        return None
    # the devices write Arcam and Lexicon in capitals
    brand = manufacturer if manufacturer.startswith("JBL") else manufacturer.title()
    controls: tuple[Control, ...] = OTHER_SERIES.get(name, RECEIVERS)
    if missing := MISSING.get(name):
        controls = tuple(_without(control, missing) for control in controls)
    return Model(brand, name, controls, NETWORK)


class ArcamReceiver(Receiver):
    """A device that speaks the protocol of Arcam."""

    errors: ClassVar[dict[int, str]] = {
        0x82: "the receiver does not have this zone",
        0x83: "the receiver does not know this command",
        0x84: "the receiver does not have this value",
        0x85: "the receiver can not do this now",
        0x86: "the receiver expects other data",
    }

    def _frame(self, command: int, data: bytes) -> bytes:
        return bytes([*START, MAIN_ZONE, command, len(data), *data, END])

    async def _read_message(self, reader: asyncio.StreamReader) -> Message:
        while True:
            await reader.readuntil(START)
            zone, command, error, length = await reader.readexactly(4)
            data = await reader.readexactly(length + 1)
            if zone == MAIN_ZONE and data[-1] == END:
                return Message(command, error, data[:-1])

    async def _ping(self) -> None:
        # the heartbeat command would start the time to its auto standby again
        await self._request(0x00, REQUEST)

    async def _send_infrared(self, code: int) -> None:
        await self._request(SEND_INFRARED, INFRARED_SYSTEM, code)


def _without(control: Control, keys: set[str]) -> Control:
    """Return a control without some of its values."""
    if not isinstance(control, Choice):
        return control
    return replace(
        control, entries=tuple(entry for entry in control.entries if entry.key not in keys)
    )
