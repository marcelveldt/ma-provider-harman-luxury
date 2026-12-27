"""Tests of the connection to a receiver, against receivers in this process."""

import asyncio
import logging
from collections.abc import AsyncGenerator, Callable, Sequence
from contextlib import asynccontextmanager

import pytest

from harman_luxury import arcam, jbl, receiver
from harman_luxury.identify import identify
from harman_luxury.receiver import Choice, Receiver, ReceiverError, ReceiverUnavailableError
from tests.fake_receiver import FakeArcam, FakeJbl, FakeReceiver

LOGGER = logging.getLogger(__name__)


@asynccontextmanager
async def connected(fake: FakeReceiver) -> AsyncGenerator[Receiver]:
    """Give the receiver at the address of a fake one, connected."""
    await fake.start()
    found = await identify("127.0.0.1", fake.port, LOGGER)
    connection = asyncio.create_task(found.run())
    try:
        await wait_for(lambda: found.available)
        yield found
    finally:
        connection.cancel()
        await asyncio.gather(connection, return_exceptions=True)
        await fake.close()


async def wait_for(check: Callable[[], bool]) -> None:
    """Wait until a check is true."""
    async with asyncio.timeout(5):
        while not check():  # noqa: ASYNC110 - polls state that has no event
            await asyncio.sleep(0.01)


async def test_jbl_reports_its_state() -> None:
    """A JBL receiver is recognized and gives the value of everything it has."""
    async with connected(FakeJbl()) as found:
        assert str(found) == "JBL MA9100HP at 127.0.0.1"
        assert found.values == {
            "power": True,
            "input": "network",
            "volume": 14,
            "mute": False,
            "sound_mode": "all_stereo",
            "bass": 6,
            "treble": -2,
            "dialog_enhancer": False,
            "room_eq": "ez_set_eq",
            "dolby_audio": "off",
            "dimmer": "quarter",
            "dynamic_range_compression": False,
            "party_mode": False,
            "party_volume": 50,
        }


async def test_jbl_takes_commands() -> None:
    """The commands to a JBL receiver are the ones its document gives."""
    fake = FakeJbl()
    async with connected(fake) as found:
        await found.set("power", value=False)
        await found.set("input", "coax")
        await found.set("volume", 40)
        await found.set("volume", 100)
        await found.set("mute", value=True)
        await found.set("bass", -12)
        assert fake.commands == [
            bytes.fromhex("23 00 01 00 0D"),
            bytes.fromhex("23 05 01 08 0D"),
            bytes.fromhex("23 06 01 28 0D"),
            bytes.fromhex("23 06 01 63 0D"),
            bytes.fromhex("23 07 01 01 0D"),
            bytes.fromhex("23 0C 01 F4 0D"),
        ]
        assert found.values["volume"] == 99
        assert found.values["bass"] == -12


async def test_commands_wait_for_each_other() -> None:
    """Commands that are given at the same time reach the receiver one by one."""
    fake = FakeJbl()
    async with connected(fake) as found:
        await asyncio.gather(*(found.set("volume", level) for level in range(10)))
        assert [command[3] for command in fake.commands] == list(range(10))


async def test_arcam_reports_its_state() -> None:
    """An Arcam receiver is recognized; what it does not give has no value."""
    fake = FakeArcam()
    fake.refuses[0x38] = 0x85
    async with connected(fake) as found:
        assert str(found) == "Arcam AVR30 at 127.0.0.1"
        assert found.values == {
            "power": True,
            "input": "net",
            "volume": 30,
            "mute": False,
            "sound_mode": "stereo",
            "bass": 3,
            "treble": -2,
            "dimmer": "full",
        }


async def test_arcam_takes_commands() -> None:
    """An Arcam receiver gets infrared codes for what it takes no direct command for."""
    fake = FakeArcam()
    async with connected(fake) as found:
        await found.set("volume", 45)
        await found.set("treble", -2)
        await found.set("mute", value=True)
        await found.set("input", "bd")
        await found.set("power", value=False)
        assert fake.commands == [
            bytes.fromhex("21 01 0D 01 2D 0D"),
            bytes.fromhex("21 01 35 01 82 0D"),
            bytes.fromhex("21 01 08 02 10 1A 0D"),
            bytes.fromhex("21 01 08 02 10 62 0D"),
            bytes.fromhex("21 01 08 02 10 7C 0D"),
        ]
        assert found.values["mute"] is True
        assert found.values["input"] == "bd"
        assert found.values["power"] is False


async def test_change_on_the_receiver_is_reported() -> None:
    """A change with the remote control arrives without asking for it."""
    fake = FakeJbl()
    async with connected(fake) as found:
        changes: list[int] = []
        found.on_change = lambda: changes.append(int(found.values["volume"]))
        fake.change(0x06, 20)
        await wait_for(lambda: found.values["volume"] == 20)
        assert changes == [20]


async def test_state_is_read_again_after_power_on() -> None:
    """What a receiver does not give in standby is read once it is on."""
    fake = FakeJbl()
    fake.values[0x00] = 0
    fake.refuses[0x0D] = 0xC3
    async with connected(fake) as found:
        assert "room_eq" not in found.values
        del fake.refuses[0x0D]
        fake.change(0x00, 1)
        await wait_for(lambda: found.values.get("room_eq") == "ez_set_eq")


async def test_refused_command_raises() -> None:
    """A command that the receiver refuses is an error with the reason."""
    fake = FakeJbl()
    async with connected(fake) as found:
        fake.refuses[0x0D] = 0xC3
        with pytest.raises(ReceiverError, match="can not do this now"):
            await found.set("room_eq", "dirac_live")
        assert found.values["room_eq"] == "ez_set_eq"


async def test_silent_receiver_is_reconnected(monkeypatch: pytest.MonkeyPatch) -> None:
    """A receiver that stops answering is unavailable until it is back."""
    monkeypatch.setattr(receiver, "RECONNECT_DELAY", 0.05)
    monkeypatch.setattr(receiver, "PING_INTERVAL", 0.05)
    monkeypatch.setattr(receiver, "ANSWER_TIMEOUT", 0.2)
    fake = FakeJbl()
    async with connected(fake) as found:
        handle = fake.handle
        monkeypatch.setattr(fake, "handle", lambda _packet: b"")
        await wait_for(lambda: not found.available)
        with pytest.raises(ReceiverUnavailableError):
            await found.set("volume", 10)
        monkeypatch.setattr(fake, "handle", handle)
        await wait_for(lambda: found.available)


async def test_command_without_an_answer_starts_a_new_connection(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A receiver that does not answer a command is unavailable until it is connected again."""
    monkeypatch.setattr(receiver, "RECONNECT_DELAY", 0.05)
    fake = FakeJbl()
    async with connected(fake) as found:
        monkeypatch.setattr(receiver, "ANSWER_TIMEOUT", 0.1)
        handle = fake.handle
        monkeypatch.setattr(fake, "handle", lambda _packet: b"")
        with pytest.raises(ReceiverUnavailableError, match="does not answer"):
            await found.set("volume", 10)
        await wait_for(lambda: not found.available)
        monkeypatch.setattr(fake, "handle", handle)
        await wait_for(lambda: found.available)
        await found.set("volume", 12)
        assert found.values["volume"] == 12


async def test_lost_connection_ends_a_command(monkeypatch: pytest.MonkeyPatch) -> None:
    """A command that waits for its answer fails when the connection is lost."""
    fake = FakeJbl()
    async with connected(fake) as found:
        monkeypatch.setattr(fake, "handle", lambda _packet: b"")
        command = asyncio.create_task(found.set("volume", 10))
        await asyncio.sleep(0.05)
        await fake.close()
        with pytest.raises(ReceiverUnavailableError, match="closed the connection"):
            await command
        await fake.start()


async def test_identify_jbl_after_a_power_cut(monkeypatch: pytest.MonkeyPatch) -> None:
    """A JBL that ignores the question for an Arcam is asked in its own protocol."""
    monkeypatch.setattr("harman_luxury.identify.AMX_TIMEOUT", 0.05)
    fake = FakeJbl()
    fake.had_power_cut = True
    await fake.start()
    found = await identify("127.0.0.1", fake.port, LOGGER)
    assert found.model.name == "MA9100HP"
    await fake.close()


async def test_identify_refuses_other_devices() -> None:
    """An amplifier without network audio is not supported, and a closed port has nothing."""
    fake = FakeArcam("SA20")
    await fake.start()
    with pytest.raises(ReceiverError, match="SA20 at 127"):
        await identify("127.0.0.1", fake.port, LOGGER)
    await fake.close()
    with pytest.raises(ReceiverUnavailableError):
        await identify("127.0.0.1", fake.port, LOGGER)


def test_smallest_jbl_has_fewer_controls() -> None:
    """The MA510 is not offered what only the larger models have."""
    small, large = (
        {control.key: control for control in jbl.model_of(code).controls} for code in (1, 4)
    )
    assert large.keys() - small.keys() == {
        "dynamic_range_compression",
        "party_mode",
        "party_volume",
    }
    inputs, sound_modes = small["input"], small["sound_mode"]
    assert isinstance(inputs, Choice)
    assert isinstance(sound_modes, Choice)
    assert not {"hdmi_5", "hdmi_6", "phono"} & {entry.key for entry in inputs.entries}
    assert "dolby_pro_logic_2" in {entry.key for entry in sound_modes.entries}


def test_amplifier_input_with_a_fixed_volume() -> None:
    """An SA30 also reports an input that is set to a fixed volume, with another code."""
    model = arcam.model_of("ARCAM", "SA30")
    assert model is not None
    inputs = next(control for control in model.controls if control.key == "input")
    assert inputs.decode(0x03) == inputs.decode(0x13) == "pvr"


@pytest.mark.parametrize(
    ("model", "sibling", "key", "missing"),
    [
        ("AVR5", "AVR10", "sound_mode", {"auro_native", "auro_matic_3d", "auro_2d"}),
        ("SA750", "SA30", "input", {"arc"}),
    ],
)
def test_model_with_less_than_its_series(
    model: str, sibling: str, key: str, missing: set[str]
) -> None:
    """A model is not offered what only the others of its series have."""
    offered = []
    for name in (sibling, model):
        found = arcam.model_of("ARCAM", name)
        assert found is not None
        choice = next(control for control in found.controls if control.key == key)
        assert isinstance(choice, Choice)
        offered.append({entry.key for entry in choice.entries})
    assert offered[0] - offered[1] == missing


@pytest.mark.parametrize(
    "model",
    [
        jbl.model_of(1),
        jbl.model_of(4),
        arcam.model_of("ARCAM", "AVR30"),
        arcam.model_of("ARCAM", "AVR390"),
        arcam.model_of("JBL", "SA750"),
        arcam.model_of("ARCAM", "ST60"),
    ],
)
def test_keys_and_codes_are_unique(model: receiver.Model) -> None:
    """No two controls of a model share a key or command, and no two entries a key or code."""
    choices = [control for control in model.controls if isinstance(control, Choice)]
    _assert_unique([control.key for control in model.controls])
    _assert_unique([control.command for control in model.controls])
    for choice in choices:
        _assert_unique([entry.key for entry in choice.entries])
        _assert_unique([entry.code for entry in choice.entries])
    inputs = next(choice for choice in choices if choice.key == receiver.INPUT)
    assert model.network_input in {entry.key for entry in inputs.entries}


def _assert_unique(values: Sequence[int | str]) -> None:
    assert len(values) == len(set(values))
