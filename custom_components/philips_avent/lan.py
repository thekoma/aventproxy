"""Tuya LAN protocol client for real-time DPS push updates."""
from __future__ import annotations

import asyncio
import contextlib
import logging
import threading
import time
from collections.abc import Callable
from typing import Any

import tinytuya
from homeassistant.core import HomeAssistant

from .lan_policy import (
    PROTOCOL_VERSION_DEFAULT,
    AddressPublisher,
    baseline_dps,
    confirmed_protocol,
    data_stale,
    heartbeat_due,
    heartbeat_outcome,
    keyed_protocol,
    lan_write_delivered,
    parse_protocol_version,
    reconnect_delay,
    seeded_session,
    session_candidates,
    should_reconnect,
)

_LOGGER = logging.getLogger(__name__)

SOCKET_TIMEOUT = 5
SCAN_MAXRETRY = 5
# How long a write on the held session waits for the monitor to report the data
# point back on it (an SCD973 reported a night light write within 40 ms). Without
# that report the command goes over a separate connection, then the cloud.
SESSION_WRITE_CONFIRM_SECONDS = 3.0
# The listener restarted after an unexpected error (see _run): of the failures
# in a row, the first LISTENER_WARNINGS are logged (the first with its
# traceback), the rest at debug. A run of LISTENER_STEADY seconds before a
# failure starts the count again.
LISTENER_WARNINGS = 3
LISTENER_STEADY = 600


@contextlib.contextmanager
def _sent_once(device: tinytuya.Device):
    """Let one request on the open session go out once, without tinytuya's re-sends.

    tinytuya's _send_receive answers a socket timeout by closing the socket,
    opening a new one and sending again, up to socketRetryLimit (5) times, and
    each opening makes up to that many connect attempts 5 s apart. A keep-alive
    the monitor left unanswered took 30.6 s to fail on an SCD923 (3.3), and one
    to a monitor gone from the network 50.1 s (SCD923 and SCD951, tinytuya
    1.20.0, 01-12-2026), and 5.0 s with this. At a limit of 0 it fails at
    the first socket timeout (902) and the listener reconnects through its own
    path. The same limit bounds the reads within the call, so it also
    returns at the first frame, the empty ack included, where it used to read on
    until the timeout; a frame that fails to parse in that window ends the
    socket (904) and the next receive() reopens it.

    The socket timeout, retry flag and limit of everything else stay tinytuya's
    defaults. With no socket open tinytuya would make no connect attempt at a
    limit of 0, so then the request keeps the limit and reopens as before.
    """
    if device.socket is None:
        yield
        return
    limit, device.socketRetryLimit = device.socketRetryLimit, 0
    try:
        yield
    finally:
        device.socketRetryLimit = limit


class TuyaLANClient:
    """Persistent LAN connection to a Tuya device for real-time DPS push."""

    def __init__(
        self,
        hass: HomeAssistant,
        device_id: str,
        local_key: str,
        on_dps_update: Callable[[dict[str, Any], bool], None],
        on_address_change: Callable[[str], None] | None = None,
        last_ip: str | None = None,
        last_protocol: str = "",
        *,
        on_session_up: Callable[[], None] | None = None,
    ) -> None:
        self._hass = hass
        self._device_id = device_id
        self._local_key = local_key
        self._on_dps_update = on_dps_update
        self._on_session_up = on_session_up
        self._device: tinytuya.Device | None = None
        self._address = AddressPublisher(on_address_change, last_ip, last_protocol)
        # A keyed pair from the last run is dialled before any scan; see seeded_session.
        self._ip, self._announced_version = seeded_session(last_ip, last_protocol)
        # Only a session that worked publishes its version, so a keyed seed had a
        # keyed session: it gets no 3.3 fallback either (see session_candidates).
        self._version: float | None = self._announced_version
        self._logged_version: float | None = None
        self._task: asyncio.Task | None = None
        self._stop_event = asyncio.Event()
        self._rekeyed = False
        # Set once the live session has decrypted a frame; see `proven`.
        self._exchanged = False
        self.connected: bool = False
        # Whether "not found on LAN" was logged since the camera was last
        # connected: once at warning, then at debug, not every round.
        self._missing_reported = False
        # Writes on the held session (`_write_on_session`): the lock keeps a
        # command and the listener's own sends off the socket at the same time,
        # the waiters hear the monitor report a written key, and the flag says
        # whether this session confirmed a write (True) or ignored one (False).
        self._write_lock = threading.Lock()
        self._push_waiters: list[tuple[frozenset[str], asyncio.Future]] = []
        self._session_writes: bool | None = None

    @property
    def ip(self) -> str | None:
        """The last published address, not the live one: `_ip` is cleared on every failed connect."""
        return self._address.last

    @property
    def protocol(self) -> str:
        """The protocol published with `ip`, such as "3.3"; "" when unknown."""
        return self._address.protocol

    @property
    def proven(self) -> bool:
        """Whether the live session has shown that it holds the right key.

        From 3.4 up the handshake proves it. Below, a connect is bare TCP, so it
        takes a frame that decrypted: until then a 3.5 monitor on an unconfirmed
        3.3 fallback, or a 3.3 monitor straight after a key rotation, would look
        live while delivering nothing.
        """
        return self.connected and (keyed_protocol(self._version) or self._exchanged)

    @property
    def session_version(self) -> float | None:
        """The protocol the live session negotiated, or None without a session.

        Unlike `protocol`, this follows the session: an unconfirmed 3.3 fallback
        on a monitor that announces 3.5 reads 3.3 here.
        """
        return self._version if self.connected else None

    def set_local_key(self, local_key: str) -> None:
        """Use a key the cloud rotated, for every connection from now on.

        A session that is up was opened with the old key, so the run loop drops
        it at its next turn and reconnects with this one. Called on the event
        loop, like the run loop itself, so nothing else is using the socket.
        """
        self._local_key = local_key
        self._rekeyed = True

    def _drop_session_if_rekeyed(self) -> None:
        """Close a session opened with a key that has since been replaced."""
        if not self._rekeyed:
            return
        self._rekeyed = False
        if self._device:
            _LOGGER.info("Local key for %s changed, reconnecting the LAN session", self._device_id)
            self._disconnect()

    async def start(self) -> None:
        self._stop_event.clear()
        self._task = self._hass.async_create_background_task(
            self._run(), "tuya_lan_listener"
        )

    async def stop(self) -> None:
        self._stop_event.set()
        if self._task and not self._task.done():
            self._task.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await self._task
        self._disconnect()

    def _disconnect(self) -> None:
        if self._device:
            try:
                self._device.close()
            except Exception as ex:  # noqa: BLE001 - teardown must not raise, whatever tinytuya throws
                _LOGGER.debug("Ignoring error while closing the LAN socket: %s", ex)
            self._device = None
        self.connected = False
        self._exchanged = False
        self._session_writes = None

    async def _discover_device(self) -> tuple[str | None, float | None]:
        """Find the monitor on the LAN, keeping the protocol version it announces."""
        def _scan():
            devices = tinytuya.deviceScan(maxretry=SCAN_MAXRETRY)
            for ip, info in devices.items():
                if info.get("gwId") == self._device_id:
                    return ip, parse_protocol_version(info.get("version"))
            return None, None

        return await self._hass.async_add_executor_job(_scan)

    def _try_direct_connect(self, ip: str, version: float) -> tinytuya.Device | None:
        """Try connecting directly to a known IP via TCP handshake only.

        Don't send updatedps() — it crashes this firmware. DP_QUERY goes out
        once the session is up, and only on 3.4 and up; see `_query_baseline`.

        `_get_socket` answers True or a tinytuya error code, and from 3.4 up that
        covers the session-key negotiation, so the caller learns whether this
        protocol version actually works on this firmware.
        """
        try:
            d = tinytuya.Device(self._device_id, ip, self._local_key, version=version)
            d.set_socketPersistent(True)
            d.set_socketTimeout(SOCKET_TIMEOUT)
            result = d._get_socket(False)
            if result is True:
                return d
            _LOGGER.debug(
                "LAN connection to %s at protocol %s refused: %s", ip, version, result
            )
            d.close()
        except Exception as ex:  # noqa: BLE001 - tinytuya raises socket, decode and key errors here
            _LOGGER.debug("Direct LAN connection to %s at protocol %s failed: %s", ip, version, ex)
        return None

    async def _connect_at_any_version(self, ip: str, *, scanned: bool) -> tinytuya.Device | None:
        """Connect to a known IP, trying the announced protocol then the default."""
        for version in session_candidates(self._announced_version, self._version, scanned=scanned):
            device = await self._hass.async_add_executor_job(
                self._try_direct_connect, ip, version
            )
            if device:
                if version != self._logged_version:
                    _LOGGER.info(
                        "LAN session with %s speaks protocol %s", self._device_id, version
                    )
                    self._logged_version = version
                self._version = version
                # On the event loop, like the rest of _connect. An unconfirmed fallback keeps the last pair.
                self._address.update(ip, confirmed_protocol(version, self._announced_version))
                return device
        return None

    async def _connect(self) -> bool:
        # Try the cached or seeded IP first (direct TCP, no broadcast needed)
        if self._ip:
            _LOGGER.debug("Trying direct LAN connection to %s at %s", self._device_id, self._ip)
            device = await self._connect_at_any_version(self._ip, scanned=False)
            if device:
                self._device = device
                self.connected = True
                self._missing_reported = False
                _LOGGER.info("LAN reconnected to %s at %s", self._device_id, self._ip)
                return True
            self._ip = None

        # Scan for device IP
        _LOGGER.debug("Scanning LAN for device %s", self._device_id)
        self._ip, announced = await self._discover_device()
        if announced is not None and announced != self._announced_version:
            _LOGGER.debug(
                "Device %s announces protocol %s", self._device_id, announced
            )
            self._announced_version = announced
        if not self._ip:
            if self._missing_reported:
                _LOGGER.debug("Device %s still not found on LAN", self._device_id)
            else:
                self._missing_reported = True
                _LOGGER.warning(
                    "Device %s not found on LAN; retrying at most a minute apart, logged at debug from here on",
                    self._device_id,
                )
            return False

        device = await self._connect_at_any_version(self._ip, scanned=True)
        if device:
            self._device = device
            self.connected = True
            self._missing_reported = False
            _LOGGER.info("LAN connected to %s at %s", self._device_id, self._ip)
            return True

        _LOGGER.debug("LAN connection failed for %s at %s", self._device_id, self._ip)
        self._ip = None
        return False

    def _query_baseline(self) -> dict[str, Any] | None:
        """Read the monitor's whole DPS set on the session that just came up.

        A read and only a read: DP_QUERY (command 10) carries no data points, so
        it cannot change a setting. Sent only on a keyed session, where the
        monitor answers it (`keyed_protocol`); a 3.3 session leaves it
        unanswered, which would cost a socket timeout on every connect.

        tinytuya's status() returns the first frame with a payload whatever its
        command, so a push landing between the query and its answer (a SenseIQ
        status comes every few seconds) is taken for the baseline, and the
        answer then arrives as an ordinary push. That swap is harmless because
        the answer carries the whole state: 250 and 141 are absent from it, as
        both the #51 capture and the fork's SCD973/26 show, and the sensors
        judge a DPS 212 record in a frame that size by its age, as on a poll
        (`events.FULL_STATE_MIN_KEYS`). So the answer arriving as a push fires
        only what a poll would. A DPS 212 alarm taken for the baseline still
        fires, since the sensors judge 212 by its own timestamp, but only while
        that stamp passes the age check: on a monitor whose clock is off it is
        dropped as a polled record would be. A 250 or 141 marker would be lost,
        and on 3.4+ those stayed empty. Telling the frames apart would mean
        reading tinytuya's raw messages for their command.
        """
        try:
            with self._write_lock:
                result = self._device.status()
        except Exception as ex:  # noqa: BLE001 - tinytuya raises socket and decode errors alike
            _LOGGER.debug("LAN baseline query failed: %s", ex)
            return None
        dps = baseline_dps(result)
        if dps is None:
            _LOGGER.debug(
                "LAN baseline query returned no state: %s",
                result.get("Error") if isinstance(result, dict) else result,
            )
        return dps

    async def _load_baseline(self) -> None:
        """Publish the full local state, so it need not wait for the cloud."""
        dps = await self._hass.async_add_executor_job(self._query_baseline)
        if dps:
            _LOGGER.debug("LAN baseline for %s carries %d keys", self._device_id, len(dps))
            self._publish(dps, baseline=True)

    def _announce_session(self) -> None:
        """Tell the coordinator a session is up, on the event loop."""
        if self._on_session_up is None:
            return
        try:
            self._on_session_up()
        except Exception:
            _LOGGER.exception("Error in LAN session callback")

    def _publish(self, dps: dict[str, Any], *, baseline: bool = False) -> None:
        """Hand state to the coordinator, on the event loop.

        A baseline is the answer to the query sent when the session came up:
        state, not news, so the coordinator does not treat it as an event.
        """
        try:
            self._on_dps_update(dps, baseline)
        except Exception:
            _LOGGER.exception("Error in DPS %s callback", "baseline" if baseline else "update")
        if not baseline:
            self._confirm_writes(dps)

    def _confirm_writes(self, dps: dict[str, Any]) -> None:
        """Wake the writes waiting for one of these keys, on the event loop.

        A baseline does not count: it carries every key whatever was written.
        """
        reported = set(dps)
        for keys, waiter in self._push_waiters:
            if not waiter.done() and keys & reported:
                waiter.set_result(True)

    def _send_heartbeat(self) -> tuple[bool, dict[str, Any] | None]:
        """Ping the device on the persistent socket.

        Returns whether the socket is still usable, and any state that came back
        in place of the ack (see `heartbeat_outcome`), for the caller to publish
        on the event loop.

        tinytuya does not keep persistent sockets alive by itself, so without
        this the monitor closes the connection after 30-45 seconds of silence
        (issue #62). Unlike status() and updatedps(), which this firmware either
        ignores or crashes on, a heartbeat is the plain keep-alive command.

        The call waits for the first frame (`nowait=False`), normally the ack,
        which is then consumed here. When a push arrives first, the heartbeat
        returns that push and the ack is left to the next receive(), which reads
        past it. A heartbeat the camera did not answer is a failure
        (`heartbeat_outcome`), found at the first socket timeout (`_sent_once`).
        """
        try:
            with self._write_lock, _sent_once(self._device):
                result = self._device.heartbeat(nowait=False)
        except Exception as ex:  # noqa: BLE001 - any failure here means the socket is unusable
            _LOGGER.debug("LAN heartbeat failed (%s)", ex)
            return False, None

        alive, pushed = heartbeat_outcome(result)
        if not alive:
            _LOGGER.debug("LAN heartbeat not answered: %s", result.get("Error", result.get("Err")))
        return alive, pushed

    async def _run(self) -> None:
        """The listener, restarted after anything unexpected instead of ending.

        An exception that escaped would end the monitor's LAN session for good.
        The first one is logged in full, the next two in one line each, later
        ones at debug, so an error that comes back every attempt does not fill
        the log. The pause before a restart grows as for failed connects (15,
        30, then 60 s); a listener that ran LISTENER_STEADY seconds before it
        failed starts that count again.
        """
        restarts = 0
        while not self._stop_event.is_set():
            started = time.monotonic()
            try:
                await self._listen()
                return
            except Exception as ex:  # not a cancel, which is a BaseException
                if time.monotonic() - started >= LISTENER_STEADY:
                    restarts = 0
                restarts += 1
                if restarts == 1:
                    _LOGGER.exception("LAN listener of %s failed; reconnecting", self._device_id)
                else:
                    _LOGGER.log(
                        logging.WARNING if restarts <= LISTENER_WARNINGS else logging.DEBUG,
                        "LAN listener of %s failed again (%s: %s); reconnecting",
                        self._device_id, type(ex).__name__, ex,
                    )
                self._disconnect()
                await self._interruptible_sleep(reconnect_delay(restarts + 1))

    async def _listen(self) -> None:
        last_data = time.monotonic()
        last_heartbeat = last_data
        failures = 0
        payload_errors = 0

        while not self._stop_event.is_set():
            self._drop_session_if_rekeyed()
            if not self._device:
                if not await self._connect():
                    failures += 1
                    await self._interruptible_sleep(reconnect_delay(failures))
                    continue
                self._announce_session()
                # Before the receive loop, so the query never shares the socket
                # with a keep-alive.
                if keyed_protocol(self._version):
                    await self._load_baseline()
                last_data = time.monotonic()
                last_heartbeat = last_data
                payload_errors = 0

            if data_stale(time.monotonic(), last_data):
                _LOGGER.debug("No LAN data within the timeout, reconnecting")
                self._disconnect()
                continue

            try:
                data = await self._hass.async_add_executor_job(self._device.receive)
            except Exception as ex:  # noqa: BLE001 - tinytuya raises socket and decode errors alike
                _LOGGER.debug("LAN receive error (%s), reconnecting", ex)
                self._disconnect()
                failures += 1
                await self._interruptible_sleep(reconnect_delay(failures))
                continue

            if data and isinstance(data, dict):
                last_data = time.monotonic()

                if "Error" in data or "Err" in data:
                    payload_errors += 1
                    err_code = data.get("Err")
                    if should_reconnect(err_code, payload_errors):
                        _LOGGER.debug(
                            "LAN device error: %s, reconnecting",
                            data.get("Error", err_code),
                        )
                        self._disconnect()
                        failures += 1
                        await self._interruptible_sleep(reconnect_delay(failures))
                        continue
                    _LOGGER.debug(
                        "Ignoring LAN frame we could not read (%s), connection still up",
                        data.get("Error", err_code),
                    )
                else:
                    # A real exchange: the connection is healthy, and on 3.3
                    # a frame that decrypted proves the key as well.
                    failures = 0
                    payload_errors = 0
                    self._exchanged = True

                    if data.get("dps"):
                        self._publish(data["dps"])

            # Keep-alive. Runs after the receive so the two never share the
            # socket at the same time.
            now = time.monotonic()
            if heartbeat_due(now, last_heartbeat):
                alive, pushed = await self._hass.async_add_executor_job(self._send_heartbeat)
                if not alive:
                    self._disconnect()
                    failures += 1
                    await self._interruptible_sleep(reconnect_delay(failures))
                    continue
                if pushed:
                    self._exchanged = True
                    self._publish(pushed)
                last_heartbeat = now
                last_data = now
                failures = 0

    async def set_dps(
        self, dps: dict, *, repeatable: bool = True, confirm_keys: tuple[str, ...] = ()
    ) -> dict | None:
        """Send DPS command over the LAN.

        From 3.4 up it goes over the listener's session first
        (`_write_on_session`); `confirm_keys` are keys the monitor may report
        the change under besides the ones written. Otherwise, and whenever that
        does not work, a separate short-lived socket carries it, so the
        persistent listener is never disrupted. Sends each value individually,
        in order — the device ignores batched commands for certain codes
        (e.g. 201 + 202).

        None when the command did not reach the monitor, so the caller can
        send it through the cloud instead; `repeatable` decides how an
        ambiguous error counts (see `lan_write_delivered`).

        A command that is not repeatable (a lullaby step) goes out without
        waiting for the reply: tinytuya sends the frame again whenever the reply
        is slower than the socket timeout, so a slow acknowledgement used to
        take Next twice or more (#91). A socket that never opened still comes
        back as an error and goes to the cloud.
        """
        if not self._ip:
            return None
        if await self._write_on_session(dps, repeatable=repeatable, confirm_keys=confirm_keys):
            return {"success": True}

        def _send() -> dict | None:
            d = tinytuya.Device(
                self._device_id,
                self._ip,
                self._local_key,
                version=self._version or PROTOCOL_VERSION_DEFAULT,
            )
            d.set_socketTimeout(SOCKET_TIMEOUT)
            try:
                for key, value in dps.items():
                    result = d.set_value(key, value, nowait=not repeatable)
                    if not lan_write_delivered(result, repeatable=repeatable):
                        return result
                return None
            finally:
                d.close()

        try:
            refused = await self._hass.async_add_executor_job(_send)
        except Exception as ex:  # noqa: BLE001 - a failed command falls back to the cloud path
            _LOGGER.warning("LAN set_dps failed: %s", ex)
            return None
        if refused is not None:
            _LOGGER.warning("LAN command did not reach the monitor: %s", refused.get("Error"))
            return None
        return {"success": True}

    async def _write_on_session(
        self, dps: dict, *, repeatable: bool, confirm_keys: tuple[str, ...]
    ) -> bool:
        """Send a command over the session the listener holds, from 3.4 up.

        A monitor can refuse a second keyed session while the listener holds
        one: every write over a short-lived socket then came back 914 and went
        through the cloud, which is gone in the very case the LAN is for (#189).
        A value counts as delivered once the monitor reports one of its keys
        back on the session; without that it goes the old way, which repeats it
        harmlessly, and the rest of this session's values go there directly.
        Each value waits for its report before the next is sent, so their order
        holds. A step is sent here only once the session has confirmed a write,
        and without waiting, since it must not go out twice (#91).
        """
        device = self._device
        if device is None or not self.proven or not keyed_protocol(self._version):
            return False
        if self._session_writes is False or (not repeatable and self._session_writes is not True):
            return False
        loop = asyncio.get_running_loop()
        for key, value in dps.items():
            entry = None
            if repeatable:
                entry = (frozenset({key, *confirm_keys}), loop.create_future())
                self._push_waiters.append(entry)
            try:
                if not await self._hass.async_add_executor_job(self._send_on_session, device, key, value):
                    return False
                if entry is None:
                    continue
                try:
                    await asyncio.wait_for(entry[1], SESSION_WRITE_CONFIRM_SECONDS)
                except TimeoutError:
                    if self._device is device:
                        self._session_writes = False
                    _LOGGER.debug(
                        "Monitor %s did not report DPS %s back on its LAN session; "
                        "sending this session's commands over a separate connection",
                        self._device_id, key,
                    )
                    return False
            finally:
                if entry is not None:
                    self._push_waiters.remove(entry)
                    entry[1].cancel()
        if repeatable and self._device is device:
            self._session_writes = True
        return True

    def _send_on_session(self, device: tinytuya.Device, key: str, value: Any) -> bool:
        """Write one data point on the held socket, without tinytuya's retries.

        tinytuya's own send reopens and renegotiates the socket after an error,
        which would replace the listener's session under it. Here a failure
        only reports False and leaves the session to the listener.
        """
        with self._write_lock:
            try:
                payload = device.generate_payload(tinytuya.CONTROL, {key: value})
                device.socket.sendall(device._encode_message(payload))
            except Exception as ex:  # noqa: BLE001 - a write that failed goes the old way
                _LOGGER.debug("Write on the LAN session failed: %s", ex)
                return False
        return True

    async def _interruptible_sleep(self, seconds: float) -> None:
        with contextlib.suppress(TimeoutError):
            await asyncio.wait_for(self._stop_event.wait(), timeout=seconds)
