"""Find out which receiver is at an address."""

from __future__ import annotations

import asyncio
import contextlib
import re
from typing import TYPE_CHECKING

from . import arcam, jbl
from .receiver import REQUEST, ReceiverError, ReceiverUnavailableError

if TYPE_CHECKING:
    import logging

    from .receiver import Receiver

IDENTIFY_TIMEOUT = 10
# a question every device with the protocol of Arcam answers; a JBL MA receiver refuses it, or
# ignores it after a power cut, until it is asked something in its own protocol
AMX_QUESTION = b"AMX\r"
AMX_TIMEOUT = 2
AMX_ANSWER = re.compile(rb"AMXB(<[^\r]*>)\r")
AMX_FIELD = re.compile(r"<Device-(\w+)=([^>]*)>")
JBL_MODEL = re.compile(re.escape(jbl.ANSWER_START + b"\x50\x00\x01") + rb"(.)\r", re.DOTALL)


async def identify(host: str, port: int, logger: logging.Logger) -> Receiver:
    """
    Return the receiver at an address, not connected yet.

    :param host: Its IP address or host name.
    :param port: The TCP port to ask it on.
    :param logger: The logger of the provider.
    :raises ReceiverUnavailableError: When nothing there takes a connection or answers.
    :raises ReceiverError: When the device there is not supported.
    """
    try:
        async with asyncio.timeout(IDENTIFY_TIMEOUT):
            reader, writer = await asyncio.open_connection(host, port)
            try:
                return await _ask(host, port, reader, writer, logger)
            finally:
                writer.close()
    except (OSError, EOFError) as err:
        msg = f"no receiver answers at {host}: {str(err) or type(err).__name__}"
        raise ReceiverUnavailableError(msg) from err


async def _ask(
    host: str,
    port: int,
    reader: asyncio.StreamReader,
    writer: asyncio.StreamWriter,
    logger: logging.Logger,
) -> Receiver:
    """Ask the device what it is, in the protocol it turns out to speak."""
    writer.write(AMX_QUESTION)
    received = b""
    with contextlib.suppress(TimeoutError):
        async with asyncio.timeout(AMX_TIMEOUT):
            received = await reader.read(256)
    asked_jbl = False
    while True:
        if match := AMX_ANSWER.search(received):
            fields = dict(AMX_FIELD.findall(match[1].decode("ascii", "replace")))
            manufacturer, name = fields.get("Make", "Arcam"), fields.get("Model", "receiver")
            if (model := arcam.model_of(manufacturer, name)) is None:
                msg = f"the {manufacturer} {name} at {host} is not supported"
                raise ReceiverError(msg)
            return arcam.ArcamReceiver(host, port, model, logger)
        if match := JBL_MODEL.search(received):
            return jbl.JblReceiver(host, port, jbl.model_of(match[1][0]), logger)
        if not asked_jbl and (not received or jbl.ANSWER_START in received):
            asked_jbl = True
            writer.write(jbl.frame(jbl.IDENTIFY, bytes([REQUEST])))
        if not (chunk := await reader.read(256)):
            raise EOFError
        received += chunk
