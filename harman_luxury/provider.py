"""The provider: finds the receivers in the network and registers a control protocol for each."""

from __future__ import annotations

import asyncio
from typing import TYPE_CHECKING, NamedTuple, cast

from music_assistant.constants import CONF_ENTRY_MANUAL_DISCOVERY_IPS
from music_assistant.helpers.util import (
    get_mac_address,
    get_primary_ip_address_from_zeroconf,
    is_valid_mac_address,
)
from music_assistant.models.player_provider import PlayerProvider

from .identify import identify
from .player import HarmanLuxuryPlayer
from .receiver import PORT, ReceiverError, ReceiverUnavailableError

if TYPE_CHECKING:
    from music_assistant_models.config_entries import ConfigEntry
    from zeroconf import ServiceStateChange
    from zeroconf.asyncio import AsyncServiceInfo

# in the manufacturer or model a device announces with AirPlay
BRANDS = ("harman luxury", "arcam", "jbl", "lexicon")
# seconds between two attempts to reach a receiver that was off or away
RETRY_INTERVAL = 300


class Address(NamedTuple):
    """Where a receiver should be."""

    host: str
    mac_address: str | None = None


class HarmanLuxuryProvider(PlayerProvider):
    """Controls the receivers of Harman Luxury Audio."""

    async def get_config_entries(self) -> tuple[ConfigEntry, ...]:
        """Return the settings of the provider."""
        return (CONF_ENTRY_MANUAL_DISCOVERY_IPS,)

    async def handle_async_init(self) -> None:
        """Set up the state of the provider."""
        # the receivers that were announced in the network, by the name of their service
        self._announced: dict[str, Address] = {}
        self._setup_lock = asyncio.Lock()

    async def loaded_in_mass(self) -> None:
        """Keep looking for receivers that do not answer yet."""
        self._schedule_retry()

    async def unload(self, is_removed: bool = False) -> None:  # noqa: FBT001, FBT002 - the signature of the base
        """Stop looking for receivers."""
        self.mass.cancel_timer(self._retry_task_id)

    async def on_mdns_service_state_change(
        self, name: str, state_change: ServiceStateChange, info: AsyncServiceInfo | None
    ) -> None:
        """Set up a receiver that announces itself."""
        if info is None or (host := get_primary_ip_address_from_zeroconf(info)) is None:
            return
        properties = info.decoded_properties
        device = f"{properties.get('manufacturer')} {properties.get('model')}".casefold()
        if not any(brand in device for brand in BRANDS):
            return
        address = Address(host, properties.get("deviceid"))
        self._announced[name.casefold()] = address
        await self._setup_receiver(address)

    async def discover_players(self) -> None:
        """Set up every known receiver that has no protocol yet."""
        manual = cast("list[str]", self.config.get_value(CONF_ENTRY_MANUAL_DISCOVERY_IPS.key))
        addresses = list(self._announced.values())
        announced = {address.host for address in addresses}
        addresses += [Address(host) for host in manual if host not in announced]
        for address in addresses:
            await self._setup_receiver(address)

    @property
    def _retry_task_id(self) -> str:
        return f"{self.instance_id}_retry"

    def _protocol_at(self, host: str) -> HarmanLuxuryPlayer | None:
        """
        Return the protocol of the receiver at an address, None without one.

        A receiver can be known without its MAC address, or with that of its other network port.
        """
        for protocol in self.protocols:
            if isinstance(protocol, HarmanLuxuryPlayer) and protocol.receiver.host == host:
                return protocol
        return None

    def _schedule_retry(self) -> None:
        self.mass.call_later(RETRY_INTERVAL, self._retry, task_id=self._retry_task_id)

    async def _retry(self) -> None:
        """Try the receivers that did not answer before."""
        try:
            await self.discover_players()
        finally:
            if not self.unloading:
                self._schedule_retry()

    async def _setup_receiver(self, address: Address) -> None:
        """Register the protocol of a receiver, unless it has one."""
        host, mac_address = address
        async with self._setup_lock:
            if not is_valid_mac_address(mac_address):
                mac_address = await get_mac_address(host)
            if not is_valid_mac_address(mac_address):
                mac_address = None
            unique_id = (mac_address or host).lower().replace(":", "").replace(".", "_")
            protocol_id = f"{self.domain}_{unique_id}"
            protocol = self.get_protocol(protocol_id) or self._protocol_at(host)
            if isinstance(protocol, HarmanLuxuryPlayer):
                if protocol.receiver.host != host and not protocol.available:
                    await protocol.move_to(host)
                if protocol.player is None:
                    await self.mass.players.register(protocol)
                return
            if not self.mass.players.wants_protocol(protocol_id):
                return
            try:
                receiver = await identify(host, PORT, self.logger)
            except ReceiverUnavailableError as err:
                self.logger.debug("%s", err)
                return
            except ReceiverError as err:
                self.logger.warning("%s", err)
                return
            self.logger.info("Found the %s", receiver)
            await self.mass.players.register(
                HarmanLuxuryPlayer(self, protocol_id, receiver, mac_address)
            )
