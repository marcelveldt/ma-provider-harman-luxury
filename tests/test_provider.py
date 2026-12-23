"""Tests of the provider, loaded by a real server, with a receiver in this process."""

from __future__ import annotations

import asyncio
import importlib
from contextlib import asynccontextmanager
from copy import copy
from dataclasses import replace
from typing import TYPE_CHECKING, Any
from unittest.mock import MagicMock

import pytest
from music_assistant_models.enums import (
    PlaybackState,
    PlayerFeature,
    ProtocolRole,
    ProviderTier,
)
from music_assistant_models.errors import PlayerCommandFailed
from music_assistant_models.player import DeviceInfo, PlayerMedia
from zeroconf import ServiceStateChange

from music_assistant.models.player_protocol import PlayerProtocol
from tests import DOMAIN
from tests.fake_receiver import FakeJbl

if TYPE_CHECKING:
    from collections.abc import AsyncGenerator, Callable

    from music_assistant.mass import MusicAssistant

MAC_ADDRESS = "02:00:00:00:00:01"
PROTOCOL_ID = f"{DOMAIN}_020000000001"


class FakeAirPlay(PlayerProtocol):
    """The audio protocol of the receiver, which only pretends to play."""

    _attr_role = ProtocolRole.AUDIO

    def __init__(self, provider: Any) -> None:
        """
        Initialize the protocol.

        :param provider: A provider of the server, whose place it takes as the AirPlay provider.
        """
        airplay = copy(provider)
        airplay.manifest = replace(provider.manifest, domain="airplay")
        airplay.config = replace(provider.config, domain="airplay", instance_id="airplay")
        super().__init__(airplay, "fake_airplay")
        self._attr_name = "Receiver"
        self._attr_available = True
        self._attr_playback_state = PlaybackState.IDLE
        self._attr_device_info = DeviceInfo()
        self._attr_device_info.mac_address = MAC_ADDRESS
        self._attr_supported_features = {PlayerFeature.PLAY_MEDIA}

    async def play_media(self, media: PlayerMedia) -> None:
        """Play media."""
        self._attr_playback_state = PlaybackState.PLAYING
        self.update_state()

    async def stop(self) -> None:
        """Stop."""
        self._attr_playback_state = PlaybackState.IDLE
        self.update_state()


@asynccontextmanager
async def announced_receiver(
    mass: MusicAssistant, monkeypatch: pytest.MonkeyPatch, fake: FakeJbl
) -> AsyncGenerator[Any]:
    """Give the protocol of a receiver that announced itself in the network."""
    await fake.start()
    # the module the server loads the provider as
    module = importlib.import_module(f"music_assistant.providers.{DOMAIN}.provider")
    monkeypatch.setattr(module, "PORT", fake.port)
    # the helper of the server leaves out loopback addresses
    monkeypatch.setattr(module, "get_primary_ip_address_from_zeroconf", lambda _: "127.0.0.1")
    step = await mass.config.setup_provider(DOMAIN)
    assert step.result is not None
    provider = mass.get_provider(step.result["instance_id"])
    assert provider is not None
    try:
        await provider.on_mdns_service_state_change(
            "JBL._airplay._tcp.local.", ServiceStateChange.Added, _announcement()
        )
        protocol = await _wait_for(lambda: mass.players.get_protocol(PROTOCOL_ID))
        await mass.players.register(FakeAirPlay(provider))
        await _wait_for(lambda: protocol.available and protocol.player)
        yield protocol
    finally:
        await fake.close()


async def test_provider_loads(mass: MusicAssistant) -> None:
    """The server knows the provider from this repository as a community provider."""
    assert mass.get_provider_manifest(DOMAIN).tier == ProviderTier.COMMUNITY


async def test_receiver_controls_the_player(
    mass: MusicAssistant, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The player of a receiver takes its commands and shows its state."""
    fake = FakeJbl()
    async with announced_receiver(mass, monkeypatch, fake) as protocol:
        player = protocol.player
        assert _airplay(mass).player is player
        await _wait_for(lambda: player.available)
        assert (player.powered, player.volume_level) == (True, 14)
        # its own audio arrives on the network input, so that is no other source
        assert player.playback_state == PlaybackState.IDLE

        await mass.players.cmd_volume_set(player.player_id, 20)
        await mass.players.select_source(player.player_id, "hdmi_1")
        await mass.players.select_sound_mode(player.player_id, "native")
        await mass.players.set_option(player.player_id, "bass", -3)
        await mass.players.set_option(player.player_id, "party_mode", option_value=True)
        assert [fake.values[command] for command in (6, 5, 8, 0x0C, 9)] == [20, 2, 6, 0xFD, 1]
        await _wait_for(lambda: player.playback_state == PlaybackState.PLAYING)
        assert player.active_source == "hdmi_1"

        await mass.players.cmd_power(player.player_id, powered=False)
        assert fake.values[0] == 0
        assert (player.powered, player.playback_state) == (False, PlaybackState.IDLE)

        fake.refuses[0x0D] = 0xC3
        with pytest.raises(PlayerCommandFailed, match="can not do this now"):
            await mass.players.set_option(player.player_id, "room_eq", "off")


async def test_input_gets_the_name_of_the_user(
    mass: MusicAssistant, monkeypatch: pytest.MonkeyPatch
) -> None:
    """An input shows under the name the user gave it, and keeps its id."""
    async with announced_receiver(mass, monkeypatch, FakeJbl()) as protocol:
        names = {source.id: source.name for source in protocol.source_list}
        assert names["hdmi_1"] == "HDMI 1"
        key = next(
            entry.key
            for entry in await mass.config.get_player_config_entries(protocol.player.player_id)
            if entry.key.endswith("input_name_hdmi_1")
        )
        await mass.config.save_player_config(protocol.player.player_id, {key: "Apple TV"})
        await _wait_for(
            lambda: "Apple TV" in {source.name for source in protocol.player.source_list}
        )
        names = {source.id: source.name for source in protocol.source_list}
        assert names["hdmi_1"] == "Apple TV"
        assert names["hdmi_2"] == "HDMI 2"


async def test_music_ends_when_another_input_takes_over(
    mass: MusicAssistant, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Music stops once the receiver stays on another input, not when it only passes one."""
    module = importlib.import_module(f"music_assistant.providers.{DOMAIN}.player")
    monkeypatch.setattr(module, "TAKEOVER_DELAY", 0.3)
    fake = FakeJbl()
    async with announced_receiver(mass, monkeypatch, fake) as protocol:
        player = protocol.player
        airplay = _airplay(mass)
        await _wait_for(lambda: player.available)
        await mass.players.play_media(player.player_id, PlayerMedia(uri="test", title="Test"))
        await _wait_for(lambda: player.active_output_protocol == "fake_airplay")

        fake.change(0x05, 2)
        await asyncio.sleep(0.1)
        fake.change(0x05, 0x0E)
        await asyncio.sleep(0.5)
        assert airplay.playback_state == PlaybackState.PLAYING

        fake.change(0x05, 2)
        await _wait_for(lambda: airplay.playback_state == PlaybackState.IDLE)
        await _wait_for(lambda: player.active_source == "hdmi_1")
        assert player.playback_state == PlaybackState.PLAYING


async def test_other_devices_are_left_alone(
    mass: MusicAssistant, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A device of another brand is not asked anything."""
    module = importlib.import_module(f"music_assistant.providers.{DOMAIN}.provider")
    identify = MagicMock()
    monkeypatch.setattr(module, "identify", identify)
    step = await mass.config.setup_provider(DOMAIN)
    assert step.result is not None
    monkeypatch.setattr(module, "get_primary_ip_address_from_zeroconf", lambda _: "127.0.0.1")
    provider = mass.get_provider(step.result["instance_id"])
    assert provider is not None
    await provider.on_mdns_service_state_change(
        "Other._airplay._tcp.local.",
        ServiceStateChange.Added,
        _announcement(manufacturer="Acme", model="Speaker"),
    )
    identify.assert_not_called()


def _airplay(mass: MusicAssistant) -> Any:
    """Return the audio protocol of the receiver."""
    return mass.players.get_protocol("fake_airplay")


def _announcement(**properties: str) -> MagicMock:
    """Return what a receiver announces for AirPlay."""
    info = MagicMock()
    info.decoded_properties = {
        "deviceid": MAC_ADDRESS,
        "manufacturer": "Harman Luxury Audio",
        "model": "JBL MA9100HP",
        **properties,
    }
    return info


async def _wait_for(check: Callable[[], Any]) -> Any:
    """Return the first truthy result of a check."""
    async with asyncio.timeout(5):
        while not (result := check()):  # noqa: ASYNC110 - polls state that has no event
            await asyncio.sleep(0.02)
    return result
