"""Tests of the provider, loaded by a real server, with a receiver in this process."""

from __future__ import annotations

import asyncio
import importlib
from contextlib import asynccontextmanager
from copy import copy
from dataclasses import replace
from typing import TYPE_CHECKING, Any
from unittest.mock import AsyncMock, MagicMock

import pytest
from aiohttp import web
from aiohttp.test_utils import TestServer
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
    """The audio protocol of a device, which only pretends to play."""

    _attr_role = ProtocolRole.AUDIO

    def __init__(
        self,
        provider: Any,
        protocol_id: str = "fake_airplay",
        name: str = "Receiver",
        mac_address: str = MAC_ADDRESS,
    ) -> None:
        """
        Initialize the protocol.

        :param provider: A provider of the server, whose place it takes as the AirPlay provider.
        :param protocol_id: The id of the protocol.
        :param name: The name of the device.
        :param mac_address: The MAC address of the device.
        """
        airplay = copy(provider)
        airplay.manifest = replace(provider.manifest, domain="airplay")
        airplay.config = replace(provider.config, domain="airplay", instance_id="airplay")
        super().__init__(airplay, protocol_id)
        self._attr_name = name
        self._attr_available = True
        self._attr_playback_state = PlaybackState.IDLE
        self._attr_device_info = DeviceInfo()
        self._attr_device_info.mac_address = mac_address
        self._attr_supported_features = {PlayerFeature.PLAY_MEDIA, PlayerFeature.SET_MEMBERS}
        self._attr_can_group_with = {"fake_airplay", "fake_kitchen"}

    async def play_media(self, media: PlayerMedia) -> None:
        """Play media, on the members of its group too."""
        for protocol_id in {self.protocol_id, *self._attr_group_members}:
            self._now(protocol_id, PlaybackState.PLAYING)

    async def stop(self) -> None:
        """Stop, on the members of its group too."""
        for protocol_id in {self.protocol_id, *self._attr_group_members}:
            self._now(protocol_id, PlaybackState.IDLE)

    async def set_members(
        self,
        player_ids_to_add: list[str] | None = None,
        player_ids_to_remove: list[str] | None = None,
    ) -> None:
        """Change the members of its group."""
        for protocol_id in player_ids_to_add or []:
            self._attr_group_members = [self.protocol_id, protocol_id]
            self._now(protocol_id, self.playback_state)
        for protocol_id in player_ids_to_remove or []:
            self._attr_group_members = []
            self._now(protocol_id, PlaybackState.IDLE)
        self.update_state()

    def _now(self, protocol_id: str, playback_state: PlaybackState) -> None:
        protocol = self.mass.players.get_protocol(protocol_id)
        assert isinstance(protocol, FakeAirPlay)
        protocol._attr_playback_state = playback_state  # noqa: SLF001 - of the same class
        protocol.update_state()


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


async def test_hidden_input_is_only_shown_while_it_plays(
    mass: MusicAssistant, monkeypatch: pytest.MonkeyPatch
) -> None:
    """An input that the user hides is not offered, and keeps its name for when it is selected."""
    fake = FakeJbl()
    async with announced_receiver(mass, monkeypatch, fake) as protocol:
        player = protocol.player
        assert not any(source.passive for source in protocol.source_list)
        entry = next(
            entry
            for entry in await mass.config.get_player_config_entries(player.player_id)
            if entry.key.endswith("hidden_inputs")
        )
        assert "hdmi_1" in {option.value for option in entry.options}
        await mass.config.save_player_config(player.player_id, {entry.key: ["hdmi_1"]})
        await _wait_for(
            lambda: [source.id for source in player.source_list if source.passive] == ["hdmi_1"]
        )

        fake.change(0x05, 2)
        await _wait_for(lambda: player.active_source == "hdmi_1")
        assert player.playback_state == PlaybackState.PLAYING
        assert {source.id: source.name for source in player.source_list}["hdmi_1"] == "HDMI 1"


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


async def test_music_brings_the_receiver_back_to_the_network(
    mass: MusicAssistant, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Music that starts while another input is selected is heard, also from standby."""
    fake = FakeJbl()
    async with announced_receiver(mass, monkeypatch, fake) as protocol:
        player = protocol.player
        airplay = _airplay(mass)
        fake.change(0x05, 2)
        await _wait_for(lambda: player.active_source == "hdmi_1")
        await mass.players.play_media(player.player_id, PlayerMedia(uri="test", title="Test"))
        await _wait_for(lambda: fake.values[0x05] == 0x0E)
        assert airplay.playback_state == PlaybackState.PLAYING

        await mass.players.cmd_stop(player.player_id)
        fake.change(0x05, 2)
        fake.change(0x00, 0)
        await _wait_for(lambda: player.powered is False)
        await mass.players.play_media(player.player_id, PlayerMedia(uri="test", title="Test"))
        await _wait_for(lambda: fake.values[0x05] == 0x0E)
        assert player.powered
        assert airplay.playback_state == PlaybackState.PLAYING


async def test_music_of_a_group_brings_the_receiver_back_to_the_network(
    mass: MusicAssistant, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The receiver is heard in a group that another player leads."""
    fake = FakeJbl()
    async with announced_receiver(mass, monkeypatch, fake) as protocol:
        kitchen_protocol = FakeAirPlay(
            protocol.provider, "fake_kitchen", "Kitchen", "00:00:5E:00:53:02"
        )
        await mass.players.register(kitchen_protocol)
        kitchen = await _wait_for(lambda: kitchen_protocol.player)
        player = protocol.player
        await mass.players.cmd_set_members(kitchen.player_id, player_ids_to_add=[player.player_id])
        await _wait_for(lambda: player.synced_to == kitchen.player_id)
        fake.change(0x05, 1)
        await _wait_for(lambda: protocol.active_source == "tv")
        await mass.players.play_media(kitchen.player_id, PlayerMedia(uri="test", title="Test"))
        await _wait_for(lambda: fake.values[0x05] == 0x0E)
        assert player.synced_to == kitchen.player_id


async def test_another_input_takes_the_receiver_out_of_a_group_that_plays(
    mass: MusicAssistant, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The others of the group play on; a group that does not play keeps its members."""
    module = importlib.import_module(f"music_assistant.providers.{DOMAIN}.player")
    monkeypatch.setattr(module, "TAKEOVER_DELAY", 0.1)
    fake = FakeJbl()
    async with announced_receiver(mass, monkeypatch, fake) as protocol:
        kitchen_protocol = FakeAirPlay(
            protocol.provider, "fake_kitchen", "Kitchen", "00:00:5E:00:53:02"
        )
        await mass.players.register(kitchen_protocol)
        kitchen = await _wait_for(lambda: kitchen_protocol.player)
        player = protocol.player
        members = [kitchen.player_id, player.player_id]
        group = await mass.players.create_group_player("sync_group", "Downstairs", members)
        await _wait_for(lambda: set(group.group_members) == set(members))

        fake.change(0x05, 1)
        await _wait_for(lambda: player.active_source == "tv")
        await asyncio.sleep(0.5)
        assert set(group.group_members) == set(members)

        fake.change(0x05, 0x0E)
        await _wait_for(lambda: player.playback_state == PlaybackState.IDLE)
        await mass.players.play_media(group.player_id, PlayerMedia(uri="test", title="Test"))
        await _wait_for(lambda: _airplay(mass).playback_state == PlaybackState.PLAYING)
        fake.change(0x05, 1)
        await _wait_for(lambda: player.player_id not in group.group_members)
        assert _airplay(mass).playback_state == PlaybackState.IDLE
        assert kitchen_protocol.playback_state == PlaybackState.PLAYING
        assert player.active_source == "tv"


async def test_another_input_keeps_a_group_that_does_not_play(
    mass: MusicAssistant, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Players that were grouped by hand stay grouped when there is no music to end."""
    module = importlib.import_module(f"music_assistant.providers.{DOMAIN}.player")
    monkeypatch.setattr(module, "TAKEOVER_DELAY", 0.1)
    fake = FakeJbl()
    async with announced_receiver(mass, monkeypatch, fake) as protocol:
        kitchen_protocol = FakeAirPlay(
            protocol.provider, "fake_kitchen", "Kitchen", "00:00:5E:00:53:02"
        )
        await mass.players.register(kitchen_protocol)
        kitchen = await _wait_for(lambda: kitchen_protocol.player)
        player = protocol.player
        await mass.players.cmd_set_members(kitchen.player_id, player_ids_to_add=[player.player_id])
        await _wait_for(lambda: player.synced_to == kitchen.player_id)
        fake.change(0x05, 1)
        await _wait_for(lambda: protocol.active_source == "tv")
        await asyncio.sleep(0.5)
        assert player.synced_to == kitchen.player_id


async def test_player_keeps_its_name(mass: MusicAssistant, monkeypatch: pytest.MonkeyPatch) -> None:
    """A player goes by the name of the device, not by the model of the receiver."""
    async with announced_receiver(mass, monkeypatch, FakeJbl()) as protocol:
        assert protocol.player.name == "Receiver"


async def test_music_starts_while_the_receiver_takes_no_commands(
    mass: MusicAssistant, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Music can start without a connection, and is heard once there is one."""
    module = importlib.import_module(f"music_assistant.providers.{DOMAIN}.receiver")
    monkeypatch.setattr(module, "RECONNECT_DELAY", 0.1)
    fake = FakeJbl()
    async with announced_receiver(mass, monkeypatch, fake) as protocol:
        player = protocol.player
        fake.change(0x05, 2)
        fake.change(0x00, 0)
        await _wait_for(lambda: player.powered is False)
        assert PlayerFeature.POWER in player.supported_features
        await fake.close()
        await _wait_for(lambda: PlayerFeature.POWER not in player.supported_features)
        await mass.players.play_media(player.player_id, PlayerMedia(uri="test", title="Test"))
        assert _airplay(mass).playback_state == PlaybackState.PLAYING

        # the stream woke it up
        fake.values[0x00] = 1
        await fake.start()
        await _wait_for(lambda: fake.values[0x05] == 0x0E)
        assert _airplay(mass).playback_state == PlaybackState.PLAYING


async def test_connection_is_lost_while_music_starts(
    mass: MusicAssistant, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The receiver still goes to the network once it is connected again."""
    module = importlib.import_module(f"music_assistant.providers.{DOMAIN}.receiver")
    monkeypatch.setattr(module, "RECONNECT_DELAY", 0.1)
    fake = FakeJbl()
    async with announced_receiver(mass, monkeypatch, fake) as protocol:
        player = protocol.player
        fake.change(0x05, 2)
        await _wait_for(lambda: player.active_source == "hdmi_1")
        handle = fake.handle

        def lose_connection(packet: bytes) -> bytes:
            if packet[1] != 0x05:
                return handle(packet)
            monkeypatch.setattr(fake, "handle", handle)
            fake.drop_connections()
            return b""

        monkeypatch.setattr(fake, "handle", lose_connection)
        await mass.players.play_media(player.player_id, PlayerMedia(uri="test", title="Test"))
        await _wait_for(lambda: fake.values[0x05] == 0x0E)
        assert _airplay(mass).playback_state == PlaybackState.PLAYING


async def test_disabled_player_is_disconnected(
    mass: MusicAssistant, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The provider leaves the receiver alone while its player is disabled."""
    fake = FakeJbl()
    async with announced_receiver(mass, monkeypatch, fake) as protocol:
        assert fake.connections == 1
        await mass.config.save_player_config(protocol.player.player_id, {"enabled": False})
        await _wait_for(lambda: fake.connections == 0)


async def test_receiver_found_twice_is_one_receiver(
    mass: MusicAssistant, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A receiver found by its address is not set up again when it announces itself."""
    fake = FakeJbl()
    await fake.start()
    module = importlib.import_module(f"music_assistant.providers.{DOMAIN}.provider")
    monkeypatch.setattr(module, "PORT", fake.port)
    monkeypatch.setattr(module, "get_primary_ip_address_from_zeroconf", lambda _: "127.0.0.1")
    monkeypatch.setattr(module, "get_mac_address", AsyncMock(return_value=None))
    step = await mass.config.setup_provider(DOMAIN)
    assert step.result is not None
    instance_id = step.result["instance_id"]
    try:
        await mass.config.save_provider_config(
            DOMAIN, {"manual_discovery_ip_addresses": ["127.0.0.1"]}, instance_id
        )
        # saving the settings loads the provider again
        found: Any = await _wait_for(
            lambda: next(iter(mass.players.iter_protocols(instance_id)), None)
        )
        provider = found.provider
        await provider.on_mdns_service_state_change(
            "JBL._airplay._tcp.local.", ServiceStateChange.Added, _announcement()
        )
        assert [protocol.receiver.host for protocol in provider.protocols] == ["127.0.0.1"]
    finally:
        await fake.close()


@pytest.mark.parametrize("tells_mac_address", [True, False])
async def test_receiver_announces_itself_without_airplay(
    mass: MusicAssistant, monkeypatch: pytest.MonkeyPatch, *, tells_mac_address: bool
) -> None:
    """A receiver gets the same protocol from its own announcement as from AirPlay."""

    async def answer(request: web.Request) -> web.Response:
        assert request.query["path"] == "settings:/system/primaryMacAddress"
        if not tells_mac_address:
            raise web.HTTPNotFound
        return web.json_response([{"type": "string_", "string_": MAC_ADDRESS}])

    app = web.Application()
    app.router.add_get("/api/getData", answer)
    fake = FakeJbl()
    await fake.start()
    module = importlib.import_module(f"music_assistant.providers.{DOMAIN}.provider")
    monkeypatch.setattr(module, "PORT", fake.port)
    monkeypatch.setattr(module, "get_primary_ip_address_from_zeroconf", lambda _: "127.0.0.1")
    step = await mass.config.setup_provider(DOMAIN)
    assert step.result is not None
    provider: Any = mass.get_provider(step.result["instance_id"])
    own = _announcement(model="jbl_ma9100hp")
    del own.decoded_properties["deviceid"]
    try:
        async with TestServer(app, host="127.0.0.1") as server:
            monkeypatch.setattr(module, "WEB_PORT", server.port)
            await provider.on_mdns_service_state_change(
                "a113d._sues800device._tcp.local.", ServiceStateChange.Added, own
            )
            found = [protocol.protocol_id for protocol in provider.protocols]
            assert found == ([PROTOCOL_ID] if tells_mac_address else [])
            await provider.on_mdns_service_state_change(
                "JBL._airplay._tcp.local.", ServiceStateChange.Added, _announcement()
            )
            assert [protocol.protocol_id for protocol in provider.protocols] == [PROTOCOL_ID]
    finally:
        await fake.close()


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
