"""Data update coordinator for Philips Avent."""
from __future__ import annotations

import contextlib
import logging
import time
from collections.abc import Callable
from datetime import timedelta
from typing import Any

import aiohttp
from homeassistant.core import HomeAssistant, callback
from homeassistant.exceptions import ConfigEntryAuthFailed
from homeassistant.helpers.event import async_call_later
from homeassistant.helpers.update_coordinator import DataUpdateCoordinator, UpdateFailed
from homeassistant.util.dt import now as dt_now
from homeassistant.util.dt import utcnow

from . import audio, senseiq
from .api import PhilipsAventAPI, TuyaAPIError
from .const import (
    DPS_ALARM_RECORD,
    DPS_LULLABY_CONTROL,
    DPS_LULLABY_STATE,
    DPS_SENSEIQ_STATUS,
    LULLABY_BIZ_CODE,
    mirror_dps_to_cloud,
)
from .events import LULLABY_SETTLE_SECONDS, lullaby_state_settled, poll_should_stay_fast
from .lan import TuyaLANClient
from .lan_policy import exclusive_alert_detectors, keyed_protocol, parse_protocol_version
from .payload import dps_delta, truncated_dps

LULLABY_STATE_MAP = {"play": "playing", "pause": "stopping", "stop": "stopping"}

_LOGGER = logging.getLogger(__name__)

POLL_FAST = timedelta(seconds=30)
POLL_SLOW = timedelta(seconds=120)

# RSSI moves slowly and costs a second API call per poll, so it is refreshed on
# its own schedule rather than on every tick of a fast poll.
RSSI_INTERVAL = timedelta(minutes=5)

# The SenseIQ daily sleep summary is a cloud aggregate that changes slowly, so it
# is fetched on its own schedule rather than on every DPS poll.
SLEEP_DAY_INTERVAL = timedelta(minutes=15)

# The lullaby catalogue only changes when a recording is added or deleted. This
# integration refreshes it straight after its own uploads; the interval is for
# recordings made in the phone app.
CATALOGUE_INTERVAL = timedelta(minutes=30)


# What a cloud call can fail with, once Tuya errors are mapped to UpdateFailed or
# ConfigEntryAuthFailed. A load balancer's HTML error page is a JSON ValueError.
CLOUD_FAILURES = (UpdateFailed, ConfigEntryAuthFailed, aiohttp.ClientError, TimeoutError, ValueError)


def _session_rejected(err: TuyaAPIError) -> bool:
    """Whether the cloud refused the stored session, which only a reauth fixes."""
    return "SID_INVALID" in str(err) or "USER_SESSION_LOSS" in str(err)


class PhilipsAventCoordinator(DataUpdateCoordinator):
    """Polls camera DPS values, with optional LAN push for real-time updates."""

    def __init__(
        self,
        hass: HomeAssistant,
        api: PhilipsAventAPI,
        camera_id: str,
        camera_name: str,
        local_key: str | None = None,
    ):
        super().__init__(
            hass,
            _LOGGER,
            name=f"Philips Avent {camera_name}",
            update_interval=POLL_FAST,
        )
        self.api = api
        self.camera_id = camera_id
        self.camera_name = camera_name
        # Set by async_setup_entry once all cameras are known (const.rtsp_paths):
        # the bridge's path for this camera and the name the device shows, which
        # differ from camera_name only for cameras that share a path (their name
        # after sanitizing).
        self.rtsp_path: str | None = None
        self.display_name = camera_name
        self.device_info: dict = {}
        self.rssi: int | None = None
        self._local_key = local_key
        self._lan_client: TuyaLANClient | None = None
        # Rewrites the bridge config; the same callback the LAN client calls on a new address.
        self._rewrite_bridge_config: Callable[[str], None] | None = None
        self.last_lan_dps: dict[str, Any] = {}
        self.lan_update_sequence = 0
        self._pending_lullaby: str | None = None
        self._pending_lullaby_since: float | None = None
        self._lullaby_unsub = None
        # Monotonic time of the last DPS 3 (SenseIQ status) LAN push, and the
        # timer that re-evaluates entities once it would go stale.
        self._senseiq_pushed_at: float | None = None
        self._senseiq_stale_unsub = None
        # Wall-clock time SenseIQ started seeing the baby, without a break
        # since; None while it does not (see `baby_in_bed_since`).
        self._in_bed_since: float | None = None
        self._rssi_refreshed_at = None
        # SenseIQ nightly sleep summary (cloud aggregate), decoded in senseiq.py.
        self.sleep_day: dict | None = None
        self._sleep_day_refreshed_at = None
        # This camera's lullabies with their ids, from the cloud; see audio.py.
        # None until the first fetch succeeds, and the select falls back to
        # the built-in id blocks meanwhile.
        self.catalogue: list[audio.Track] | None = None
        self._catalogue_refreshed_at = None
        self._cloud_poll_paused = False
        # Set while a live LAN session stands in for a failing cloud poll.
        self._cloud_failing = False
        self._reauth_requested = False

    async def start_lan(
        self,
        on_address_change: Callable[[str], None] | None = None,
        last_ip: str | None = None,
        last_protocol: str = "",
    ) -> None:
        # Entries store no key, so it usually comes from the first refresh.
        if not self._local_key:
            self._local_key = self.device_info.get("localKey")
        if not self._local_key:
            return
        self._rewrite_bridge_config = on_address_change
        self._lan_client = TuyaLANClient(
            self.hass,
            self.camera_id,
            self._local_key,
            self._on_lan_dps_update,
            on_address_change,
            last_ip,
            last_protocol,
            on_session_up=self._mark_lan_live,
        )
        await self._lan_client.start()

    async def stop_lan(self) -> None:
        self._cancel_pending_lullaby()
        if self._senseiq_stale_unsub:
            self._senseiq_stale_unsub()
            self._senseiq_stale_unsub = None
        if self._lan_client:
            await self._lan_client.stop()
            self._lan_client = None

    @property
    def local_key(self) -> str | None:
        """The key the LAN session uses: the one it started with, or the one the cloud rotated to."""
        return self._local_key

    @property
    def lan_ip(self) -> str | None:
        return self._lan_client.ip if self._lan_client else None

    @property
    def lan_protocol(self) -> str:
        return self._lan_client.protocol if self._lan_client else ""

    @property
    def lan_connected(self) -> bool:
        return self._lan_client is not None and self._lan_client.connected

    @property
    def lan_live(self) -> bool:
        """Whether a LAN session is up and has proven its key (TuyaLANClient.proven).

        This, not a bare connect, is what keeps the entities available through a
        cloud failure.
        """
        return self._lan_client is not None and self._lan_client.proven

    @property
    def lan_serves_state(self) -> bool:
        """Whether the live LAN session negotiated 3.4 or up (see lan_policy.keyed_protocol).

        Such a session answers the baseline query and pushes alarms in DPS 212.
        On its own that does not take the cloud out of the loop:
        `cloud_poll_pausable` also needs DPS 212 in the monitor's state, and
        both the paused poll and the end of the cloud mirror follow it. On 3.3
        the cloud stays in the loop exactly as before.
        """
        return self._lan_client is not None and keyed_protocol(self._lan_client.session_version)

    @property
    def alert_detectors_exclusive(self) -> bool:
        """Whether turning one alert detector on has to turn the other off.

        Measured on a monitor speaking 3.5 (fork 04d6d28), while a 3.4 and a
        3.3 monitor run both detectors at once (issue #110), so it applies to a
        monitor whose LAN session confirmed 3.5 or up. That protocol is the one
        published to the bridge, which survives restarts and blips, so the
        switches behave the same whether or not the session is up right now. An
        older monitor or a cloud-only setup keeps them independent, as before.
        """
        return exclusive_alert_detectors(parse_protocol_version(self.lan_protocol))

    @property
    def senseiq_status_stale(self) -> bool:
        """Whether the SenseIQ live status has stopped arriving; see senseiq.status_is_stale."""
        return senseiq.status_is_stale(self.lan_connected, self._senseiq_pushed_at, time.monotonic())

    @property
    def baby_in_bed_since(self) -> float | None:
        """Since when SenseIQ has seen the baby without a break, in epoch seconds.

        None while it does not see the baby, or while its status is stale. It
        lets a sleep session outlast the quiet stretches between its DPS 4
        updates (`senseiq.is_session_active`).
        """
        if self.senseiq_status_stale:
            return None
        return self._in_bed_since

    @property
    def _senseiq_pushes_live(self) -> bool:
        """Whether the LAN session is pushing the SenseIQ status right now."""
        return (
            self.lan_connected
            and self._senseiq_pushed_at is not None
            and not self.senseiq_status_stale
        )

    @callback
    def _note_senseiq_status(self, raw: Any) -> None:
        """Follow the baby's presence through a SenseIQ status (DPS 3).

        A status that cannot be read leaves it as it was. Seeing the baby again
        after a gap starts a new stretch: the stretch tells a session that went
        quiet while the baby slept from one that ended before the baby was
        put back in bed.
        """
        present = senseiq.is_baby_present(raw)
        if present is False:
            self._in_bed_since = None
        elif present and self._in_bed_since is None:
            self._in_bed_since = time.time()

    @callback
    def _note_senseiq_push(self) -> None:
        """Record a DPS 3 push and re-check the entities once it would go stale.

        Without the timer nothing would re-evaluate Baby Detected after the
        pushes stop, until some unrelated update or the next poll arrived.
        """
        self._senseiq_pushed_at = time.monotonic()
        if self._senseiq_stale_unsub:
            self._senseiq_stale_unsub()
        self._senseiq_stale_unsub = async_call_later(
            self.hass, senseiq.STATUS_STALE_AFTER_SECONDS + 1, self._senseiq_went_stale
        )

    @callback
    def _senseiq_went_stale(self, _now=None) -> None:
        self._senseiq_stale_unsub = None
        # The pushes stop when the baby leaves, so the stretch ends here.
        self._in_bed_since = None
        _LOGGER.debug(
            "SenseIQ status for %s went stale after %ss without a push",
            self.camera_name, senseiq.STATUS_STALE_AFTER_SECONDS,
        )
        self.async_update_listeners()

    @callback
    def _on_lan_dps_update(self, dps: dict[str, Any], baseline: bool = False) -> None:
        """Merge DPS the LAN session reported into entity state.

        A baseline is the answer to the query a 3.4+ session sends when it comes
        up, so it is state and not news: counting it as a push would let a
        retained alert value fire the motion or sound sensor on every reconnect.
        A SenseIQ status in it still starts the staleness clock, so a retained
        "baby present" cannot stand forever if no live push follows.
        """
        if self.data is None:
            return
        if not baseline:
            self.last_lan_dps = dict(dps)
            self.lan_update_sequence += 1
        _LOGGER.debug(
            "LAN %s for %s: %s",
            "baseline" if baseline else "push", self.camera_name, truncated_dps(dps),
        )

        if DPS_SENSEIQ_STATUS in dps:
            self._note_senseiq_push()
            self._note_senseiq_status(dps[DPS_SENSEIQ_STATUS])
        dps = self._hold_lullaby_state(dps)
        self._show_lan_state({**self.data, **dps})

    @callback
    def _show_lan_state(self, data: dict[str, Any]) -> None:
        """Show state the LAN session reported, leaving the cloud poll where it is.

        `async_set_updated_data` also reschedules the next refresh a full
        interval out, so pushes arriving faster than the poll interval (a
        SenseIQ status every few seconds) postponed the poll indefinitely. On a
        3.3 session, where alarms arrive only through the poll, they stopped
        arriving. A push does end a failed poll's verdict, through
        `_mark_lan_live`: the session it came on keeps the entities available,
        and a poll does not fail while that session is up.
        """
        self.data = data
        self._mark_lan_live(notify=False)
        self.async_update_listeners()

    @callback
    def _mark_lan_live(self, notify: bool = True) -> None:
        """A LAN session is live, so the entities are available whatever the cloud says.

        Undoes a failed poll's verdict as soon as a session comes up or a push
        arrives, without waiting for the next tick. While the session stays up a
        failing poll no longer raises (`_cover_cloud_failure`), so this cannot
        flap. Only a session that proved its key counts, so neither a bare 3.3
        connect nor a lullaby state settling after the session dropped can do it.
        """
        if self.data is None or self.last_update_success or not self.lan_live:
            return
        self.last_update_success = True
        if notify:
            self.async_update_listeners()

    @callback
    def _hold_lullaby_state(self, dps: dict[str, Any]) -> dict[str, Any]:
        """Keep a lullaby state out of entity state until it stands still.

        The camera re-announces `stopping` and then `playing` within a third of a
        second when a viewing session ends, which reached the Lullaby Playing
        sensor as a flicker (issue #72). Holding the value lets such a pair
        cancel itself.
        """
        if DPS_LULLABY_STATE not in dps:
            return dps

        value = dps[DPS_LULLABY_STATE]
        rest = {k: v for k, v in dps.items() if k != DPS_LULLABY_STATE}

        if value == (self.data or {}).get(DPS_LULLABY_STATE):
            # Already the state on show; nothing to hold or cancel.
            self._cancel_pending_lullaby()
            return rest

        self._pending_lullaby = value
        self._pending_lullaby_since = time.monotonic()
        if self._lullaby_unsub:
            self._lullaby_unsub()
        self._lullaby_unsub = async_call_later(
            self.hass, LULLABY_SETTLE_SECONDS, self._commit_lullaby_state
        )
        _LOGGER.debug(
            "Holding lullaby state %r for %s until it settles",
            value, self.camera_name,
        )
        return rest

    @callback
    def _cancel_pending_lullaby(self) -> None:
        if self._lullaby_unsub:
            self._lullaby_unsub()
            self._lullaby_unsub = None
        self._pending_lullaby = None
        self._pending_lullaby_since = None

    @callback
    def _commit_lullaby_state(self, _now=None) -> None:
        """Apply a held lullaby state once it has stood still."""
        self._lullaby_unsub = None
        if not lullaby_state_settled(
            self._pending_lullaby, self._pending_lullaby_since, time.monotonic()
        ):
            return
        value = self._pending_lullaby
        self._pending_lullaby = None
        self._pending_lullaby_since = None
        if self.data is None or value is None:
            return
        _LOGGER.debug("Lullaby state settled at %r for %s", value, self.camera_name)
        self._show_lan_state({**self.data, DPS_LULLABY_STATE: value})

    @callback
    def _apply_optimistic(self, dps: dict, extra: dict | None = None) -> None:
        """Show a command's effect before the monitor confirms it.

        Always a new dict: entities never write into `data` themselves.
        """
        if self.data is None:
            return
        optimistic = {str(k): v for k, v in dps.items()}
        lullaby_cmd = optimistic.get(DPS_LULLABY_CONTROL)
        if lullaby_cmd in LULLABY_STATE_MAP:
            optimistic[DPS_LULLABY_STATE] = LULLABY_STATE_MAP[lullaby_cmd]
        if extra:
            optimistic.update(extra)
        # Not async_set_updated_data: that also plans the next poll a whole
        # interval out, so commands closer together than the poll interval
        # postponed the poll and the alerts only it brings (see _show_lan_state).
        self.data = {**self.data, **optimistic}
        self.async_update_listeners()

    async def set_dps(self, dps: dict, *, optimistic: dict | None = None) -> dict:
        """Send a DPS command, over the LAN when there is a session for it.

        While the cloud poll is paused behind a 3.4+ session
        (`cloud_poll_pausable`), a command the LAN delivered is done: the monitor
        reports the change on that same session, so repeating it through the
        cloud only sends the write over the internet again (fork a59b77f).
        Whenever the cloud is still polled, a LAN success is mirrored to it as
        before, except relative lullaby steps (`mirror_dps_to_cloud`), so a poll
        cannot hand back a cloud state that never heard of the change. A command
        the LAN could not deliver goes through the cloud on any protocol.

        `optimistic` carries values the monitor reports back under another key
        than the one written, such as the lullaby track in DPS 248.

        The mirror is skipped while the last cloud poll failed, and a mirror
        that fails cannot fail a command the LAN already delivered.
        """
        local_only = self.cloud_poll_pausable
        if self._lan_client and self._lan_client.connected:
            result = await self._lan_client.set_dps(
                dps, repeatable=mirror_dps_to_cloud(dps), confirm_keys=tuple(optimistic or ())
            )
            if result:
                _LOGGER.debug("DPS sent via LAN for %s: %s", self.camera_name, dps)
                self._apply_optimistic(dps, optimistic)
                if not local_only and mirror_dps_to_cloud(dps) and not self._cloud_failing:
                    with contextlib.suppress(TuyaAPIError, aiohttp.ClientError, TimeoutError, ValueError):
                        await self.api.set_dps(self.camera_id, dps)
                return result
        self._apply_optimistic(dps, optimistic)
        return await self.api.set_dps(self.camera_id, dps)

    async def _fetch_rssi(self) -> bool:
        """Refresh the WiFi signal if it is due; True when the cloud answered.

        At most once per RSSI_INTERVAL. Behind a paused poll this is the one
        regular cloud call left, so it is what tells the cloud is gone, back, or
        refusing the session. It raises for a transport failure (one of
        CLOUD_FAILURES) and for a refused session (ConfigEntryAuthFailed). Any
        other Tuya error is an answer, from a cloud that is up: logged at debug
        and counted as answered, so an endpoint a model does not serve cannot
        pass for an outage.
        """
        now = utcnow()
        if self._rssi_refreshed_at and now - self._rssi_refreshed_at < RSSI_INTERVAL:
            return False
        self._rssi_refreshed_at = now
        try:
            rssi_data = await self.api.get_rssi(self.camera_id)
        except TuyaAPIError as err:
            if _session_rejected(err):
                raise ConfigEntryAuthFailed(f"Authentication failed: {err}") from err
            _LOGGER.debug("WiFi signal refresh for %s refused by the cloud: %s", self.camera_name, err)
            return True
        if isinstance(rssi_data, dict):
            self.rssi = rssi_data.get("value")
        return True

    async def _refresh_rssi(self) -> None:
        """Refresh the WiFi signal alongside the DPS poll, which a failure must not fail."""
        try:
            await self._fetch_rssi()
        except ConfigEntryAuthFailed:
            raise
        except CLOUD_FAILURES as err:
            _LOGGER.debug("WiFi signal refresh failed for %s: %s", self.camera_name, err)

    async def _refresh_sleep_day(self) -> None:
        """Fetch and decode the SenseIQ nightly sleep summary, throttled.

        Self-contained: a failure here (e.g. a monitor without SenseIQ, or the
        cloud endpoint refusing the call) never disturbs the DPS poll.
        """
        now = utcnow()
        if (
            self._sleep_day_refreshed_at
            and now - self._sleep_day_refreshed_at < SLEEP_DAY_INTERVAL
        ):
            return
        # Stamped before the request, so a server that keeps refusing the call
        # is asked again after SLEEP_DAY_INTERVAL rather than on every poll.
        self._sleep_day_refreshed_at = now
        date = dt_now().strftime("%Y%m%d")
        try:
            result = await self.api.get_sleep_day(self.camera_id, date)
        except (TuyaAPIError, aiohttp.ClientError, TimeoutError, ValueError) as err:
            _LOGGER.warning(
                "SenseIQ sleep-day fetch failed for %s: %s", self.camera_name, err
            )
            return
        self.sleep_day = senseiq.decode_sleep_day(result, date)
        _LOGGER.debug(
            "SenseIQ sleep-day for %s (%s): %s",
            self.camera_name, date, self.sleep_day,
        )

    async def refresh_catalogue(self, force: bool = False) -> None:
        """Fetch the lullaby catalogue, at most once per CATALOGUE_INTERVAL.

        A failure keeps the last list, so the select never loses its options to
        one refused call.
        """
        now = utcnow()
        if (
            not force
            and self._catalogue_refreshed_at
            and now - self._catalogue_refreshed_at < CATALOGUE_INTERVAL
        ):
            return
        self._catalogue_refreshed_at = now
        try:
            result = await self.api.get_audio_catalogue(self.camera_id, LULLABY_BIZ_CODE)
        except (TuyaAPIError, aiohttp.ClientError, TimeoutError, ValueError) as err:
            # ValueError: an HTML error page instead of JSON, as _refresh_sleep_day sees it.
            _LOGGER.debug("Lullaby catalogue fetch failed for %s: %s", self.camera_name, err)
            return
        tracks = audio.parse_catalogue(result)
        if tracks:
            self.catalogue = tracks
        if force:
            self.async_update_listeners()

    @property
    def alerts_need_the_cloud(self) -> bool:
        """Whether alerts on this monitor are only visible on the cloud poll.

        Monitors reporting alarms in DPS 212 (the SCD951 and SCD953 on #42 and
        #61, and an SCD973/26 in the fork) depend on the negotiated protocol for
        it: 212 never arrived on 3.3, while from 3.4 up it pushes within a couple
        of seconds (#61 rc9, fork 619981b), which is why a 3.4+ session stops the
        cloud poll altogether (`cloud_poll_pausable`). DPS 212 is also a single slot
        holding the newest alarm rather than a queue, so a second alert
        overwrites the first and whatever the poll misses is gone. Below 3.4 the
        fast poll therefore stays for these monitors as the floor.
        """
        return DPS_ALARM_RECORD in (self.data or {})

    @property
    def cloud_poll_pausable(self) -> bool:
        """Whether the cloud poll can pause: a 3.4+ session carries state and this monitor's alarms.

        Alarms push over a 3.4+ session in DPS 212 (fork 619981b). A monitor that
        has never reported 212 may raise its alerts in 250 and 141 instead, as
        the SCD973 on 3.3 does, and nothing shows those pushing on 3.4+: it keeps
        polling until 212 turns up. A 212 monitor polls on the 30 s tick
        (`poll_should_stay_fast`), so a dropped session resumes the poll within
        30 s.
        """
        return self.data is not None and self.lan_serves_state and self.alerts_need_the_cloud

    @property
    def alerts_heard(self) -> bool:
        """Whether an alert raised now would reach the motion, sound and crying sensors.

        Below 3.4, and on a 3.4+ monitor that has not reported DPS 212, alerts
        arrive only through the cloud poll. While a LAN session covers a failing
        poll everything the session pushes stays usable, but those sensors would
        sit at "off" while deaf: a cry alert that looks healthy. They read
        unavailable instead until the cloud answers again. Behind a paused 3.4+
        poll alerts push over the LAN, so they stay available.
        """
        return not self._cloud_failing or self.cloud_poll_pausable

    @callback
    def _adopt_local_key(self, key: str | None) -> None:
        """Take a local key the cloud rotated, for the LAN session and the bridge.

        The key changes when the monitor is paired again. The LAN client kept the
        one it was started with for the whole run, so it could not reconnect,
        and the bridge config kept the old one too, until Home Assistant
        restarted. The bridge config reads the cloud's key, so a rewrite is
        enough there.
        """
        if not key or key == self._local_key:
            return
        self._local_key = key
        if self._lan_client is None:
            return
        _LOGGER.info("Local key for %s changed in the cloud, handing it to the LAN session", self.camera_name)
        self._lan_client.set_local_key(key)
        if self._rewrite_bridge_config:
            self._rewrite_bridge_config(self.lan_ip or "")

    @callback
    def _note_cloud_poll(self, paused: bool) -> None:
        """Log when the cloud poll stops or starts again behind a LAN session."""
        if paused == self._cloud_poll_paused:
            return
        self._cloud_poll_paused = paused
        if paused:
            _LOGGER.info(
                "Cloud poll for %s paused: its LAN session at protocol %s pushes state and alarms",
                self.camera_name, self._lan_client.session_version if self._lan_client else None,
            )
        else:
            _LOGGER.info("Cloud poll for %s resumed", self.camera_name)

    async def _async_update_data(self) -> dict:
        fast = poll_should_stay_fast(self.lan_connected, self.alerts_need_the_cloud)
        self.update_interval = POLL_FAST if fast else POLL_SLOW

        # A 3.4+ session pushes state and alarms as they happen, so polling the
        # cloud would fetch a copy (fork a59b77f, 619981b). The tick keeps its
        # 30 s interval, so the poll is back within 30 s of the session
        # dropping, and it still refreshes what only the cloud knows. The first
        # refresh always asks the cloud: it fills device_info and the local key.
        if self.cloud_poll_pausable:
            self._note_cloud_poll(paused=True)
            try:
                if await self._fetch_rssi():
                    self._note_cloud_recovered()
            except CLOUD_FAILURES as err:
                self._cover_cloud_failure(err)
            if DPS_SENSEIQ_STATUS in self.data:
                await self._refresh_sleep_day()
            return self.data
        self._note_cloud_poll(paused=False)

        try:
            data = await self._poll_cloud()
        except CLOUD_FAILURES as err:
            # Without a live LAN session availability follows the poll, and Home
            # Assistant logs the failure itself. The episode stays open, so a
            # session that comes back during it does not log a second warning.
            if self.data is None or not self.lan_live:
                self._cloud_failing = True
                raise
            self._cover_cloud_failure(err)
            return self.data
        self._note_cloud_recovered()
        return data

    @callback
    def _note_cloud_recovered(self) -> None:
        """Close a cloud failure episode with one INFO line.

        Skipped when the last refresh raised: Home Assistant then logs its own
        recovery as soon as this one succeeds.
        """
        if not self._cloud_failing:
            return
        self._cloud_failing = False
        self._reauth_requested = False
        if self.last_update_success:
            _LOGGER.info("Cloud for %s answers again", self.camera_name)

    @callback
    def _cover_cloud_failure(self, err: Exception) -> None:
        """Keep the entities on the LAN session's state through a cloud failure.

        The maintainer's rule is LAN whenever possible: temperature and the
        controls keep working during a cloud outage, and the failure is logged
        once when it starts rather than on every poll. A refused session still
        starts the reauth flow, once, as Home Assistant would, and says so in
        its own warning.
        """
        if isinstance(err, ConfigEntryAuthFailed) and not self._reauth_requested:
            self._reauth_requested = True
            if entry := getattr(self, "config_entry", None):
                entry.async_start_reauth(self.hass)
            self._cloud_failing = True
            _LOGGER.warning(
                "Tuya session for %s is no longer valid (%s); asking to log in again, "
                "its LAN session keeps it available meanwhile", self.camera_name, err,
            )
            return
        if self._cloud_failing:
            _LOGGER.debug("Cloud for %s still failing: %s", self.camera_name, err)
            return
        self._cloud_failing = True
        _LOGGER.warning(
            "Cloud for %s failed (%s); its LAN session keeps it available until the cloud answers again",
            self.camera_name, str(err) or type(err).__name__,
        )

    async def _poll_cloud(self) -> dict:
        """Fetch the monitor's state from the cloud and merge it."""
        try:
            device = await self.api.get_device(self.camera_id)
            self.device_info = device
            self._adopt_local_key(device.get("localKey"))
            await self._refresh_rssi()
            await self.refresh_catalogue()
            api_dps = device.get("dps", {})
            # Only a SenseIQ monitor has a sleep summary; asking every other
            # model would cost a cloud call per poll for nothing.
            if DPS_SENSEIQ_STATUS in api_dps or DPS_SENSEIQ_STATUS in (self.data or {}):
                await self._refresh_sleep_day()
            # While the LAN pushes the status every few seconds, the cloud's
            # copy lags it and would cut the stretch short (or start it late).
            if DPS_SENSEIQ_STATUS in api_dps and not self._senseiq_pushes_live:
                self._note_senseiq_status(api_dps[DPS_SENSEIQ_STATUS])
            changed = dps_delta(self.data, api_dps)
            if changed:
                _LOGGER.debug("Cloud poll changed DPS for %s: %s", self.camera_name, changed)
            if self.data:
                return {**self.data, **api_dps}
            return api_dps
        except TuyaAPIError as err:
            if _session_rejected(err):
                raise ConfigEntryAuthFailed(f"Authentication failed: {err}") from err
            raise UpdateFailed(f"Error fetching data: {err}") from err
