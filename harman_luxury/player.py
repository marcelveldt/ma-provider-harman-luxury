"""The control protocol of a receiver, on the player that its audio protocols play on."""

from __future__ import annotations

import asyncio
import contextlib
from typing import TYPE_CHECKING, cast

from music_assistant_models.config_entries import ConfigEntry, ConfigValueOption
from music_assistant_models.enums import (
    ConfigEntryType,
    EventType,
    IdentifierType,
    PlaybackState,
    PlayerFeature,
    ProtocolRole,
)
from music_assistant_models.errors import MusicAssistantError, PlayerCommandFailed
from music_assistant_models.player import (
    DeviceInfo,
    PlayerOption,
    PlayerOptionEntry,
    PlayerOptionType,
    PlayerSoundMode,
    PlayerSource,
)

from music_assistant.controllers.webserver.helpers.auth_middleware import system_auth_context
from music_assistant.models.player_protocol import PlayerProtocol

from .receiver import (
    INPUT,
    MUTE,
    POWER,
    SOUND_MODE,
    VOLUME,
    Choice,
    Control,
    Level,
    ReceiverError,
    ReceiverUnavailableError,
    Switch,
    Value,
)

if TYPE_CHECKING:
    from collections.abc import Callable

    from music_assistant_models.event import MassEvent
    from music_assistant_models.player import PlayerOptionValueType

    from music_assistant.models.player import Player

    from .provider import HarmanLuxuryProvider
    from .receiver import Receiver

CONF_HIDDEN_INPUTS = "hidden_inputs"
CONF_INPUT_NAME = "input_name_"
CATEGORY_INPUTS = "inputs"
# seconds another input must stay selected before the music ends: a receiver that wakes up
# can pass an input on its way to the one it stays on
TAKEOVER_DELAY = 2.0
MUSIC_STATES = (PlaybackState.PLAYING, PlaybackState.PAUSED)
# the controls that a player has a place of its own for
PLAYER_CONTROLS = {POWER, VOLUME, MUTE, INPUT, SOUND_MODE}


class HarmanLuxuryPlayer(PlayerProtocol):
    """
    Controls a receiver: power, volume, input, sound mode and sound settings.

    It plays no audio. Music Assistant plays to the receiver over AirPlay, Google Cast, DLNA or
    another protocol the receiver has, which the server puts on the same player.
    """

    _attr_role = ProtocolRole.CONTROL
    # only an input next to the network is reported as source, so that is never our own audio
    _attr_trusts_reported_source = True

    def __init__(
        self,
        provider: HarmanLuxuryProvider,
        protocol_id: str,
        receiver: Receiver,
        mac_address: str | None,
    ) -> None:
        """
        Initialize the protocol of a receiver.

        :param provider: The provider.
        :param protocol_id: The id of the protocol.
        :param receiver: The receiver, not connected yet.
        :param mac_address: The MAC address of the receiver, if known.
        """
        super().__init__(provider, protocol_id)
        self.receiver = receiver
        self._connection: asyncio.Task[None] | None = None
        self._unsubscribe: Callable[[], None] | None = None
        self._on_network = False
        self._has_music = False
        model = receiver.model
        self._attr_device_info = DeviceInfo(model=model.name, manufacturer=model.manufacturer)
        self._attr_device_info.ip_address = receiver.host
        self._attr_device_info.add_identifier(IdentifierType.MAC_ADDRESS, mac_address)
        self._attr_supported_features = {
            PlayerFeature.POWER,
            PlayerFeature.VOLUME_SET,
            PlayerFeature.VOLUME_MUTE,
            PlayerFeature.SELECT_SOURCE,
        }
        if isinstance(sound_mode := receiver.controls.get(SOUND_MODE), Choice):
            self._attr_supported_features.add(PlayerFeature.SELECT_SOUND_MODE)
            self._attr_sound_mode_list = [
                PlayerSoundMode(id=entry.key, name=entry.name) for entry in sound_mode.entries
            ]
        if receiver.controls.keys() - PLAYER_CONTROLS:
            self._attr_supported_features.add(PlayerFeature.OPTIONS)
        self._read_receiver()

    @property
    def available(self) -> bool:
        """Return whether the receiver is connected."""
        return self.receiver.available

    @property
    def supported_features(self) -> set[PlayerFeature]:
        """Return the supported features, without power while the receiver is not connected."""
        if self.receiver.available:
            return self._attr_supported_features
        # the server switches a player on before it plays, and would not play when that fails
        return self._attr_supported_features - {PlayerFeature.POWER}

    @property
    def default_output_protocol_domain(self) -> str | None:
        """Play over AirPlay unless the user chose another output."""
        return "airplay"

    async def get_config_entries(self) -> list[ConfigEntry]:
        """Return the inputs to hide and a name for each input."""
        return [
            ConfigEntry(
                key=CONF_HIDDEN_INPUTS,
                type=ConfigEntryType.STRING,
                multi_value=True,
                options=[
                    ConfigValueOption(entry.key, title=entry.name) for entry in self._inputs.entries
                ],
                default_value=[],
                required=False,
                category=CATEGORY_INPUTS,
            ),
            ConfigEntry(
                key="input_names",
                type=ConfigEntryType.LABEL,
                category=CATEGORY_INPUTS,
            ),
            *(
                ConfigEntry(
                    key=f"{CONF_INPUT_NAME}{entry.key}",
                    type=ConfigEntryType.STRING,
                    # what is printed on the receiver, the same in every language
                    label=entry.name,
                    required=False,
                    category=CATEGORY_INPUTS,
                )
                for entry in self._inputs.entries
            ),
        ]

    async def on_config_updated(self) -> None:
        """Offer the inputs that are not hidden, under the names the user gave them."""
        hidden = cast("list[str]", self.get_config_value(CONF_HIDDEN_INPUTS))
        self._attr_source_list = [
            PlayerSource(
                id=entry.key,
                name=str(self.get_config_value(f"{CONF_INPUT_NAME}{entry.key}") or entry.name),
                # stays in the list for its name: the receiver itself can still select it
                passive=entry.key in hidden,
                is_input=True,
            )
            for entry in self._inputs.entries
        ]
        if self.player is not None:
            self.update_state()

    async def on_attach(self, player: Player) -> None:
        """Connect to the receiver."""
        await super().on_attach(player)
        self.receiver.on_change = self._on_receiver_changed
        self._unsubscribe = self.mass.subscribe(
            self._on_player_updated, EventType.PLAYER_UPDATED, player.player_id
        )
        self._connect()

    async def on_detach(self) -> None:
        """Disconnect from the receiver."""
        await super().on_detach()
        if self._unsubscribe is not None:
            self._unsubscribe()
            self._unsubscribe = None
        self.mass.cancel_timer(self._takeover_task_id)
        await self._disconnect()

    async def move_to(self, host: str) -> None:
        """
        Connect to the receiver at another address.

        :param host: Its new IP address.
        """
        self.receiver.host = host
        self._attr_device_info.ip_address = host
        if self._connection is not None:
            await self._disconnect()
            self._connect()

    async def power(self, powered: bool) -> None:  # noqa: FBT001 - the signature of the base
        """Switch the receiver on or to standby."""
        await self._set(POWER, powered)

    async def volume_set(self, volume_level: int) -> None:
        """Set the volume, which the receiver counts from 0 to 99."""
        await self._set(VOLUME, volume_level)

    async def volume_mute(self, muted: bool) -> None:  # noqa: FBT001 - the signature of the base
        """Mute or unmute the receiver."""
        await self._set(MUTE, muted)

    async def select_source(self, source: str) -> None:
        """Select an input."""
        await self._set(INPUT, source)

    async def select_sound_mode(self, sound_mode: str) -> None:
        """Select a sound mode."""
        await self._set(SOUND_MODE, sound_mode)

    async def set_option(self, option_key: str, option_value: PlayerOptionValueType) -> None:
        """Change a setting of the receiver."""
        assert isinstance(option_value, bool | int | str)
        await self._set(option_key, option_value)

    async def stop(self) -> None:
        """Take the input that plays for stopped, until the receiver reports a change."""
        self._attr_playback_state = PlaybackState.IDLE
        self.update_state()

    @property
    def _inputs(self) -> Choice:
        """Return the inputs of the receiver."""
        inputs = self.receiver.controls[INPUT]
        assert isinstance(inputs, Choice)
        return inputs

    @property
    def _takeover_task_id(self) -> str:
        return f"{self.protocol_id}_takeover"

    def _connect(self) -> None:
        self._connection = self.mass.create_task(self.receiver.run())

    async def _disconnect(self) -> None:
        if (connection := self._connection) is None:
            return
        self._connection = None
        connection.cancel()
        with contextlib.suppress(asyncio.CancelledError):
            await connection

    async def _set(self, key: str, value: Value) -> None:
        """Set a control of the receiver."""
        try:
            await self.receiver.set(key, value)
        except ReceiverError as err:
            raise PlayerCommandFailed(str(err)) from err

    def _on_receiver_changed(self) -> None:
        """Publish what the receiver reports."""
        self._read_receiver()
        if self.player is None:
            return
        # the player still has the state of the music, the update makes it that of the input
        self._check_takeover(has_music=self.player.playback_state in MUSIC_STATES)
        self.update_state()

    def _on_player_updated(self, _event: MassEvent) -> None:
        """Switch the receiver to the network when music starts on the player or its group."""
        if (player := self.player) is None:
            return
        output = player.attached_protocols.get(player.active_output_protocol or "")
        if output is None or output.playback_state != PlaybackState.PLAYING:
            self._has_music = False
        # one that takes no commands yet is switched when it is connected
        elif not self._has_music and self.receiver.available:
            self._has_music = True
            # not every receiver does this itself, and MA would play on without being heard
            if self.receiver.values.get(INPUT) != self.receiver.model.network_input:
                self.mass.create_task(self._select_network())

    async def _select_network(self) -> None:
        """Select the input that the audio of Music Assistant comes in on."""
        try:
            await self.receiver.set(INPUT, self.receiver.model.network_input)
        except ReceiverError as err:
            self.logger.warning("Could not switch to the network for the music: %s", err)
            if isinstance(err, ReceiverUnavailableError):
                # the connection starts over, and then this is tried again
                self._has_music = False

    def _read_receiver(self) -> None:
        """Take over the state of the receiver."""
        values = self.receiver.values
        self._attr_powered = bool(values[POWER]) if POWER in values else None
        self._attr_volume_level = int(values[VOLUME]) if VOLUME in values else None
        self._attr_volume_muted = bool(values[MUTE]) if MUTE in values else None
        self._attr_active_sound_mode = str(values[SOUND_MODE]) if SOUND_MODE in values else None
        self._attr_options = [
            _option(control, values[key])
            for key, control in self.receiver.controls.items()
            if key in values and key not in PLAYER_CONTROLS
        ]
        source = str(values[INPUT]) if self._attr_powered and INPUT in values else None
        # the audio of Music Assistant arrives on the network input, and an audio protocol
        # reports what plays there
        plays_input = source is not None and source != self.receiver.model.network_input
        self._attr_active_source = source if plays_input else None
        self._attr_playback_state = PlaybackState.PLAYING if plays_input else PlaybackState.IDLE

    def _check_takeover(self, *, has_music: bool) -> None:
        """
        End the music once the receiver was switched from the network to another input.

        :param has_music: Whether music plays or is paused on the player or its group.
        """
        was_on_network = self._on_network
        self._on_network = bool(
            self._attr_powered
            and self.receiver.values.get(INPUT) == self.receiver.model.network_input
        )
        if self._on_network:
            self.mass.cancel_timer(self._takeover_task_id)
        elif was_on_network and has_music and self._attr_active_source is not None:
            self.mass.call_later(TAKEOVER_DELAY, self._end_music, task_id=self._takeover_task_id)

    async def _end_music(self) -> None:
        """Take the player out of its group and stop its music, which nobody hears anymore."""
        if (player := self.player) is None or self._attr_active_source is None:
            return
        self.logger.info(
            "%s was switched to %s, so its music ends", player.name, self._attr_active_source
        )
        try:
            # not on behalf of the user who started the music
            with system_auth_context():
                # outside a group that plays, this would change the members of a saved group
                if player.active_group or player.synced_to or player.group_members:
                    await self.mass.players.cmd_ungroup(player.player_id)
                if (
                    player.active_output_protocol is not None
                    and player.playback_state in MUSIC_STATES
                ):
                    await self.mass.players.cmd_stop(player.player_id)
        except MusicAssistantError as err:
            self.logger.warning("Could not end the music of %s: %s", player.name, err)


def _option(control: Control, value: Value) -> PlayerOption:
    """Return a setting of the receiver as a player option."""
    if isinstance(control, Choice):
        return PlayerOption(
            key=control.key,
            name=control.name,
            type=PlayerOptionType.STRING,
            value=value,
            options=[
                PlayerOptionEntry(
                    key=entry.key,
                    name=entry.name,
                    type=PlayerOptionType.STRING,
                    value=entry.key,
                )
                for entry in control.entries
            ],
        )
    if isinstance(control, Level):
        return PlayerOption(
            key=control.key,
            name=control.name,
            type=PlayerOptionType.INTEGER,
            value=value,
            min_value=control.minimum,
            max_value=control.maximum,
            step=1,
        )
    assert isinstance(control, Switch)
    return PlayerOption(
        key=control.key, name=control.name, type=PlayerOptionType.BOOLEAN, value=value
    )
