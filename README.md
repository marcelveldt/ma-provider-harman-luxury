# Harman Luxury Audio for Music Assistant

A [Music Assistant](https://music-assistant.io) player provider that controls the network
receivers of JBL, Arcam and Lexicon. It is not made or supported by Harman.

## What it does

The provider plays no audio itself. Music Assistant keeps playing to the receiver over AirPlay,
Google Cast, DLNA or another output the receiver has, and this provider adds the receiver's own
controls to that same player:

- power, volume and mute, also when you use the remote control of the receiver;
- the inputs, which you can give the name of what is connected to them, or hide;
- the sound mode and the sound settings that the model has, such as bass, treble, room EQ, dialog
  enhancer, Dolby Audio, display brightness and party mode.

The player shows an input such as the TV as what is playing. When music starts, the receiver goes
to its network input. When you switch it from music to another input, the music ends. In a group
the player leaves and the others play on, unless the members of the group are fixed: then the music
of the whole group ends.

## Receivers

| Models | Tested |
|---|---|
| JBL MA510, MA710, MA7100HP, MA9100HP | on an MA9100HP |
| Arcam AVR5, AVR10, AVR11, AVR20, AVR21, AVR30, AVR31, AV40, AV41 | not yet |
| Arcam AVR390, AVR550, AVR850, AV860, SR250, Lexicon RV-6, RV-9, MC-10 | not yet |
| Arcam SA30, ST60, JBL SA750 | not yet |
| JBL Synthesis SDR-35, SDR-38, SDP-55, SDP-58 | not yet |

What is not tested is built from the protocol documents of the manufacturer. Do you have one of
these? Please tell in an [issue](https://github.com/marcelveldt/ma-provider-harman-luxury/issues)
whether it works.

## Install

Install it from the Marketplace of your Music Assistant server (Settings > Providers). It finds
receivers that announce themselves in the network. For one it does not find, enter the IP address in
the settings of the provider.

The receiver must take commands over the network:

- **JBL MA series**: do not use the Green standby mode, which switches network control off.
- **Arcam, Lexicon and JBL Synthesis receivers**: turn on Control for IP in the General Setup menu.
  Models that have the setting HDMI Bypass & IP need it on HDMI & IP On, or they can not be
  switched on over the network.
- **Arcam SA30 and ST60, JBL SA750**: nothing to turn on, as far as their documents tell.

To name or hide the inputs, open the settings of the player.

## Known limits

- Only the main zone is controlled. Party mode of a JBL receiver is a player option.
- The volume of the receiver goes from 0 to 99, so 99 and 100 are the same.
- An Arcam receiver shows the sound mode it uses for stereo.

## Development

`uv sync`, then `uv run pytest`, `uv run ruff check .`, `uv run ruff format .`, `uv run mypy` and
`uv run codespell`. `scripts/run.sh` starts a Music Assistant server with this provider. The tests
run against fake receivers on the local machine and need no device.

JBL and Arcam receivers take commands on the same port with a different protocol. `receiver.py`
holds the connection and everything the two share, `jbl.py` and `arcam.py` the protocols and the
tables with what each model has.

## Licence

Apache-2.0.
