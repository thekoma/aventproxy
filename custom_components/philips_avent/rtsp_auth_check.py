"""Does the bridge ask for the RTSP password the integration gave it?

A bridge older than RTSP_AUTH_BRIDGE_VERSION ignores ``rtsp_password`` and serves every
client. With "Password on the RTSP streams" on, the integration therefore
sends the bridge one RTSP ``OPTIONS`` without credentials, for the empty path:
a bridge that checks the password answers 401 before it looks at the path, an
older one 400 ("Invalid RTSP URL"). Neither looks up a camera or starts a
stream for it.
"""
from __future__ import annotations

import asyncio
import contextlib
from collections.abc import Awaitable, Callable

# The first bridge that enforces the password; the repair issue names it.
RTSP_AUTH_BRIDGE_VERSION = "2026.12.0"
# The bridge picks up a new config within about 10 s and then restarts, so a
# check right at setup could still reach the old process.
FIRST_CHECK_DELAY = 60
# While the bridge does not ask for the password, the check repeats, so the
# repair issue goes once the add-on is updated. An older bridge logs one
# "Invalid RTSP URL" line per check.
RECHECK_INTERVAL = 30 * 60
PROBE_TIMEOUT = 5


async def bridge_asks_for_password(host: str, port: int, *, timeout: float = PROBE_TIMEOUT) -> bool | None:
    """True when the bridge answers 401, False on another answer, None when it does not answer."""
    netloc = f"[{host}]:{port}" if ":" in host else f"{host}:{port}"
    request = f"OPTIONS rtsp://{netloc}/ RTSP/1.0\r\nCSeq: 1\r\n\r\n"
    try:
        async with asyncio.timeout(timeout):
            reader, writer = await asyncio.open_connection(host, port)
            try:
                writer.write(request.encode())
                await writer.drain()
                status = await reader.readline()
            finally:
                writer.close()
                with contextlib.suppress(OSError):
                    await writer.wait_closed()
    except (OSError, TimeoutError):
        return None
    parts = status.split()
    if len(parts) < 2 or not parts[0].startswith(b"RTSP/"):
        return None
    return parts[1] == b"401"


async def watch_rtsp_password(
    probe: Callable[[], Awaitable[bool | None]],
    report: Callable[[bool], None],
    *,
    first_delay: float = FIRST_CHECK_DELAY,
    interval: float = RECHECK_INTERVAL,
) -> None:
    """Probe until the bridge asks for the password, reporting each answer.

    ``report(False)`` raises the repair issue, ``report(True)`` clears it and
    ends the watch; a bridge that does not answer reports nothing.
    """
    await asyncio.sleep(first_delay)
    while True:
        asks = await probe()
        if asks is not None:
            report(asks)
        if asks:
            return
        await asyncio.sleep(interval)
