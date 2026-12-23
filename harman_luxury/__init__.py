"""
Harman Luxury Audio player provider for Music Assistant.

Controls the network receivers of JBL, Arcam and Lexicon: power, volume, input, sound mode and
sound settings. It plays no audio itself; see the README for how it works with the audio
protocols of a receiver.
"""

from __future__ import annotations

from typing import TYPE_CHECKING

from .provider import HarmanLuxuryProvider

if TYPE_CHECKING:
    from music_assistant_models.config_entries import ProviderConfig
    from music_assistant_models.enums import ProviderFeature
    from music_assistant_models.provider import ProviderManifest

    from music_assistant.mass import MusicAssistant
    from music_assistant.models import ProviderInstanceType

SUPPORTED_FEATURES: set[ProviderFeature] = set()


async def setup(
    mass: MusicAssistant, manifest: ProviderManifest, config: ProviderConfig
) -> ProviderInstanceType:
    """Initialize the provider."""
    return HarmanLuxuryProvider(mass, manifest, config, SUPPORTED_FEATURES)
