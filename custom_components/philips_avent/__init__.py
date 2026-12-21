"""Philips Avent Baby Monitor integration for Home Assistant."""
from __future__ import annotations

import asyncio
import logging
from pathlib import Path

import aiohttp
from homeassistant.config_entries import ConfigEntry
from homeassistant.const import Platform
from homeassistant.core import HomeAssistant, callback
from homeassistant.exceptions import ConfigEntryNotReady
from homeassistant.helpers import entity_registry as er
from homeassistant.helpers import issue_registry as ir

from .api import PhilipsAventAPI, TuyaAPIError
from .bridge_status import STREAM_PATH_UNIQUE_ID_SUFFIX, status_port
from .const import (
    CONF_API_HOST,
    CONF_BRIDGE_HOST,
    CONF_BRIDGE_PORT,
    CONF_CLOUD_FALLBACK,
    CONF_COUNTRY_CODE,
    CONF_DEVICE_ID,
    CONF_ECODE,
    CONF_LAN_STREAMING,
    CONF_LAN_TALK,
    CONF_PARTNER,
    CONF_SID,
    CONF_UID,
    DEFAULT_BRIDGE_HOST,
    DEFAULT_BRIDGE_PORT,
    DEFAULT_CLOUD_FALLBACK,
    DEFAULT_LAN_STREAMING,
    DEFAULT_LAN_TALK,
    DOMAIN,
    TUYA_APP_KEY,
    TUYA_DEFAULT_COUNTRY_CODE,
    TUYA_PACKAGE_NAME,
    TUYA_SIGNING_KEY,
    active_rtsp_password,
    active_status_token,
    rtsp_paths,
    talkback_enabled,
    unique_camera_name,
)
from .coordinator import PhilipsAventCoordinator
from .lan_credentials import fetch_missing_passwords, fetch_p2p_passwords, lan_credentials
from .payload import (
    BRIDGE_CONFIG_PREFIX,
    bridge_config_filename,
    build_bridge_config,
    build_cameras_payload,
    orphan_bridge_configs,
    previous_lan_values,
    strip_stored_password,
    write_bridge_config_file,
)
from .region import DEFAULT_DATA_CENTER, api_host, api_url_for_host
from .rtsp_auth_check import RTSP_AUTH_BRIDGE_VERSION, bridge_asks_for_password, watch_rtsp_password
from .services import async_setup_services

_LOGGER = logging.getLogger(__name__)

PLATFORMS = [Platform.CAMERA, Platform.SENSOR, Platform.SWITCH, Platform.NUMBER, Platform.BUTTON, Platform.SELECT, Platform.BINARY_SENSOR]

# aiohttp's default total timeout is five minutes: on a pooled connection, a
# cloud that stops answering held a command that long before it failed.
CLOUD_TIMEOUT = 30


def _entry_api_host(entry: ConfigEntry) -> str:
    """API host for this account, falling back to Central Europe.

    Entries created before data-center routing existed have no host stored; EU
    is the right fallback for them because that was the only host the
    integration ever used (issues #44, #58).
    """
    return entry.data.get(CONF_API_HOST) or api_host(DEFAULT_DATA_CENTER)


async def _write_bridge_config(
    hass: HomeAssistant, entry: ConfigEntry, api: PhilipsAventAPI, cameras: list, lan: dict
) -> None:
    """Write bridge config JSON for the add-on."""
    bridge_port = entry.options.get(CONF_BRIDGE_PORT, DEFAULT_BRIDGE_PORT)
    # The bridge serves /status only while a Stream path sensor is enabled;
    # _on_entity_change writes this again when one is enabled or disabled.
    enabled_sensors = [
        e.unique_id
        for e in er.async_entries_for_config_entry(er.async_get(hass), entry.entry_id)
        if e.domain == "sensor" and e.disabled_by is None
    ]
    bridge_config = build_bridge_config(
        signing_key=TUYA_SIGNING_KEY,
        sid=entry.data[CONF_SID],
        ecode=entry.data.get(CONF_ECODE, ""),
        partner=entry.data.get(CONF_PARTNER, ""),
        app_key=TUYA_APP_KEY,
        device_id=api.device_id,
        package_name=TUYA_PACKAGE_NAME,
        api_host=_entry_api_host(entry),
        talkback=talkback_enabled(entry.options),
        uid=entry.data.get(CONF_UID, ""),
        lan_streaming=entry.options.get(CONF_LAN_STREAMING, DEFAULT_LAN_STREAMING),
        lan_talk=entry.options.get(CONF_LAN_TALK, DEFAULT_LAN_TALK),
        lan=lan,
        cloud_fallback=entry.options.get(CONF_CLOUD_FALLBACK, DEFAULT_CLOUD_FALLBACK),
        rtsp_password=active_rtsp_password(entry.options),
        status_token=active_status_token(entry.options),
        bridge_port=bridge_port,
        cameras=cameras,
        status_port=status_port(bridge_port, enabled_sensors),
    )
    bridge_path = Path(hass.config.path(bridge_config_filename(entry.entry_id)))
    # Owner-only: the file carries a live Tuya session and /config is mounted
    # by the Samba, File Editor and Terminal add-ons, and copied by backups.
    await hass.async_add_executor_job(
        write_bridge_config_file, bridge_path, bridge_config
    )
    _LOGGER.info(
        "Bridge config written to %s (port: %d, api host: %s)",
        bridge_path, bridge_port, bridge_config["api_host"],
    )

    legacy_path = Path(hass.config.path("philips_avent_bridge.json"))
    if await hass.async_add_executor_job(legacy_path.exists):
        await hass.async_add_executor_job(legacy_path.unlink)
        _LOGGER.info("Removed legacy bridge config %s", legacy_path)

    await _remove_orphan_bridge_configs(hass)


async def _remove_orphan_bridge_configs(hass: HomeAssistant) -> None:
    """Delete bridge config files belonging to entries that no longer exist.

    Re-adding the integration mints a new entry id, so the previous file stayed
    behind and the add-on could keep reading it: old session, old camera id, and
    a Tuya "No access" on every stream attempt (issue #52). Reinstalling made it
    worse, since each attempt left one more file.
    """
    config_dir = Path(hass.config.path())
    valid = {entry.entry_id for entry in hass.config_entries.async_entries(DOMAIN)}

    def _prune() -> list[str]:
        names = [p.name for p in config_dir.glob(f"{BRIDGE_CONFIG_PREFIX}*.json")]
        removed = []
        for name in orphan_bridge_configs(names, valid):
            try:
                (config_dir / name).unlink()
            except OSError as err:
                _LOGGER.warning("Could not remove stale bridge config %s: %s", name, err)
            else:
                removed.append(name)
        return removed

    removed = await hass.async_add_executor_job(_prune)
    for name in removed:
        _LOGGER.info(
            "Removed stale bridge config %s, it belonged to a config entry that no longer exists",
            name,
        )


async def _async_options_updated(hass: HomeAssistant, entry: ConfigEntry) -> None:
    """Reload integration when options change.

    Home Assistant calls this on every update of the entry, its data too. A
    reauth stores the new session and reloads the entry itself, so it was
    reloaded twice. An update that leaves the options as setup saw them no
    longer reloads here.
    """
    loaded = hass.data.get(DOMAIN, {}).get(entry.entry_id)
    if loaded is not None and loaded.get("options") == dict(entry.options):
        return
    await hass.config_entries.async_reload(entry.entry_id)


def _rtsp_password_issue_id(entry: ConfigEntry) -> str:
    return f"rtsp_password_not_enforced_{entry.entry_id}"


def _check_rtsp_password(hass: HomeAssistant, entry: ConfigEntry) -> None:
    """With the RTSP password on, raise a repair issue while the bridge does not ask for it.

    A bridge older than RTSP_AUTH_BRIDGE_VERSION ignores the password and
    serves every client, while the option says the streams are protected.
    """
    issue_id = _rtsp_password_issue_id(entry)
    if not active_rtsp_password(entry.options):
        ir.async_delete_issue(hass, DOMAIN, issue_id)
        return
    host = entry.options.get(CONF_BRIDGE_HOST, DEFAULT_BRIDGE_HOST) or DEFAULT_BRIDGE_HOST
    port = entry.options.get(CONF_BRIDGE_PORT, DEFAULT_BRIDGE_PORT)

    def _report(asks: bool) -> None:
        if asks:
            ir.async_delete_issue(hass, DOMAIN, issue_id)
            return
        ir.async_create_issue(
            hass,
            DOMAIN,
            issue_id,
            is_fixable=False,
            severity=ir.IssueSeverity.WARNING,
            translation_key="rtsp_password_not_enforced",
            translation_placeholders={"bridge": f"{host}:{port}", "version": RTSP_AUTH_BRIDGE_VERSION},
        )

    entry.async_create_background_task(
        hass,
        watch_rtsp_password(lambda: bridge_asks_for_password(host, port), _report),
        "philips_avent_rtsp_password_check",
    )


def _purge_stored_password(hass: HomeAssistant, entry: ConfigEntry) -> None:
    """Remove a password persisted by an older version of the config flow.

    Nothing ever read it back — reauth prompts for it again — so it was
    plaintext in .storage/core.config_entries and in every backup for no
    benefit. New entries no longer store it; this clears the ones that do.
    """
    cleaned = strip_stored_password(entry.data)
    if cleaned is None:
        return
    hass.config_entries.async_update_entry(entry, data=cleaned)
    _LOGGER.info("Removed the stored account password from the config entry; it was never used")


def _no_access(err: BaseException) -> TuyaAPIError | None:
    """The cloud's refusal when it says this account has no access to the monitor.

    Home Assistant raises ConfigEntryNotReady with the coordinator's
    UpdateFailed as its cause, which has the TuyaAPIError as its own.
    `tuya.m.device.get` answers PERMISSION_DENIED ("No access") for a device
    the account cannot reach.
    """
    while err is not None:
        if isinstance(err, TuyaAPIError):
            return err if err.code == "PERMISSION_DENIED" else None
        err = err.__cause__
    return None


async def async_setup_entry(hass: HomeAssistant, entry: ConfigEntry) -> bool:
    """Set up Philips Avent from a config entry."""
    _purge_stored_password(hass, entry)

    session = aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=CLOUD_TIMEOUT))
    api = PhilipsAventAPI(
        session,
        sid=entry.data[CONF_SID],
        api_url=api_url_for_host(_entry_api_host(entry)),
        country_code=entry.data.get(CONF_COUNTRY_CODE) or TUYA_DEFAULT_COUNTRY_CODE,
        device_id=entry.data.get(CONF_DEVICE_ID),
    )
    if not entry.data.get(CONF_DEVICE_ID):
        # Entries created before the id was persisted: keep the one just
        # generated, so the bridge config stops changing on every restart
        # (issue #73).
        hass.config_entries.async_update_entry(
            entry, data={**entry.data, CONF_DEVICE_ID: api.device_id}
        )
        _LOGGER.info("Stored a stable device id for this account")

    # Use cameras stored in config entry (discovered during config flow)
    cameras = []
    stored_cameras = entry.data.get("cameras", [])
    if stored_cameras:
        cameras.extend(
            {
                "deviceId": cam["id"],
                "deviceName": cam["name"],
                "productId": cam.get("product_id", ""),
            }
            for cam in stored_cameras
        )
        _LOGGER.info("Using %d cameras from config entry", len(cameras))

        # Backfill productId for entries created before this field was tracked.
        # Guard on key presence in the stored entry, NOT on the in-memory value,
        # so post-fix entries with a genuinely empty productId (e.g. a device
        # that does not expose one) don't trigger a cloud call on every restart.
        if any("product_id" not in cam for cam in stored_cameras):
            patched = 0
            try:
                discovered = await api.discover_cameras()
                by_id = {(d.get("devId") or d.get("deviceId")): d for d in discovered}
                for cam in cameras:
                    if not cam.get("productId"):
                        disc = by_id.get(cam.get("deviceId"))
                        if disc:
                            new_id = disc.get("productId") or disc.get("productKey") or ""
                            if new_id:
                                cam["productId"] = new_id
                                patched += 1
                if patched:
                    updated_stored_cameras = [
                        {**stored_cam, "product_id": cam.get("productId", "")}
                        for stored_cam, cam in zip(stored_cameras, cameras)
                    ]
                    hass.config_entries.async_update_entry(
                        entry,
                        data={**entry.data, "cameras": updated_stored_cameras},
                    )
                    _LOGGER.info("Backfilled productId for %d camera(s) and persisted to config entry", patched)
                else:
                    _LOGGER.info("Backfill ran but no productId was recovered from Tuya discovery")
            except Exception:  # noqa: BLE001 - setup continues even if the backfill fails
                _LOGGER.warning(
                    "Could not backfill productId from Tuya API; SCD951 cameras may fail "
                    "to stream until Home Assistant restarts or the integration is reloaded"
                )
    else:
        # Fallback: re-discover via API
        try:
            cameras = await api.discover_cameras()
        except (aiohttp.ClientError, TimeoutError, ValueError) as err:
            # A network or HTTP-level failure is retried: returning False
            # leaves the entry unloaded until a restart or reload. Home
            # Assistant shows the reason on the entry and retries with backoff,
            # logging it only below the default warning level; a traceback of
            # our own on every retry would repeat for as long as it fails.
            _LOGGER.debug("Camera discovery failed", exc_info=True)
            await session.close()
            raise ConfigEntryNotReady(f"camera discovery failed: {err!r}") from err
        except Exception:
            _LOGGER.exception("Camera discovery failed")
            cameras = []

    if not cameras:
        # The integration has no reconfigure step: a reload runs the discovery
        # above again, since the entry stores no cameras.
        _LOGGER.error(
            "No cameras found in this account. Reload the integration to search again; "
            "with debug logging on, the log shows what each discovery step returned."
        )
        await session.close()
        return False

    bridge_path = Path(hass.config.path(bridge_config_filename(entry.entry_id)))

    def _read_previous() -> str:
        # Unreadable or undecodable both mean no seed. Raising here would fail
        # setup before the try below, leaking the aiohttp session.
        try:
            return bridge_path.read_text()
        except (OSError, ValueError):
            return ""

    previous = previous_lan_values(await hass.async_add_executor_job(_read_previous))

    coordinators: dict = {}
    passwords: dict[str, str] = {}
    write_lock = asyncio.Lock()
    data: dict = {
        "api": api,
        "session": session,
        "coordinators": coordinators,
        "config": entry.data,
        "options": dict(entry.options),
    }
    ready = False

    def _live() -> bool:
        # False once setup failed or the entry unloaded: hass.data no longer holds this setup's data.
        return ready and hass.data.get(DOMAIN, {}).get(entry.entry_id) is data

    async def _rewrite_bridge_config(*, refetch: bool = True) -> None:
        # One writer at a time. Its only cloud call, for a P2P password the setup
        # could not fetch, is bounded, so a rewrite during an outage still writes.
        if refetch and _live() and entry.options.get(CONF_LAN_STREAMING, DEFAULT_LAN_STREAMING):
            passwords.update(await fetch_missing_passwords(api, list(coordinators), passwords))
        async with write_lock:
            # A rewrite queued during the setup write can get the lock only after
            # that setup failed, and must not write for an entry that is gone.
            if not _live():
                return
            lan = lan_credentials(coordinators, passwords)
            await _write_bridge_config(hass, entry, api, cameras, lan)

    def _on_address_change(_ip: str) -> None:
        # On the event loop. Before `ready` it is dropped: the setup write reads every address.
        # After an unload the entry data is gone, and unload cancels a task already queued.
        if _live():
            entry.async_create_background_task(hass, _rewrite_bridge_config(), "philips_avent_bridge_config")

    skipped: list[tuple[str, TuyaAPIError, ConfigEntryNotReady]] = []
    try:
        for cam in cameras:
            cam_id = cam.get("deviceId") or cam.get("devId")
            cam_name = cam.get("deviceName") or cam.get("name", cam_id)
            local_key = cam.get("localKey")

            coordinator = PhilipsAventCoordinator(hass, api, cam_id, cam_name, local_key=local_key)
            try:
                await coordinator.async_config_entry_first_refresh()
            except ConfigEntryNotReady as err:
                # The entry stores its monitors, so one the account cannot reach
                # would keep the others in setup-retry. Any other error retries the entry.
                if (denied := _no_access(err)) is None:
                    raise
                skipped.append((cam_name, denied, err))
                continue

            coordinators[cam_id] = coordinator
            seed = previous.get(cam_id, {})
            await coordinator.start_lan(_on_address_change, seed.get("lan_ip") or None, seed.get("lan_protocol", ""))
        if not coordinators:
            raise skipped[0][2]

        # The bridge serves same-named cameras under suffixed paths (assignPaths in
        # the bridge), over every camera in the bridge config, including one skipped above.
        paths = rtsp_paths([(c["camera_id"], c["camera_name"]) for c in build_cameras_payload(cameras)])
        for cam_id, coordinator in coordinators.items():
            coordinator.rtsp_path = paths.get(cam_id)
            if coordinator.rtsp_path:
                coordinator.display_name = unique_camera_name(coordinator.camera_name, cam_id, coordinator.rtsp_path)

        # With LAN streaming off the bridge file carries no P2P password, so there is nothing to fetch.
        if entry.options.get(CONF_LAN_STREAMING, DEFAULT_LAN_STREAMING):
            passwords.update(
                await fetch_p2p_passwords(
                    api, list(coordinators), {k: v["p2p_password"] for k, v in previous.items()}
                )
            )
        hass.data.setdefault(DOMAIN, {})[entry.entry_id] = data
        ready = True
        # The passwords were fetched just above; asking again here would only repeat a failure.
        await _rewrite_bridge_config(refetch=False)
    except BaseException:
        ready = False
        hass.data.get(DOMAIN, {}).pop(entry.entry_id, None)
        for coordinator in coordinators.values():
            await coordinator.stop_lan()
        await session.close()
        raise

    for cam_name, denied, _ in skipped:
        _LOGGER.warning(
            "%s did not start: the cloud gives this account no access to it (%s). "
            "The other monitors run; reloading the integration or restarting Home Assistant tries it again",
            cam_name, denied,
        )

    await hass.config_entries.async_forward_entry_setups(entry, PLATFORMS)
    await async_setup_services(hass)
    _check_rtsp_password(hass, entry)

    entry.async_on_unload(entry.add_update_listener(_async_options_updated))

    @callback
    def _on_entity_change(event) -> None:
        # Enabling a Stream path sensor reloads the entry after 30 s, disabling one
        # does not: rewrite the bridge config on either, so /status follows the sensor.
        if event.data.get("action") != "update" or "disabled_by" not in event.data.get("changes", {}):
            return
        changed = er.async_get(hass).async_get(event.data["entity_id"])
        if (
            changed is not None
            and changed.config_entry_id == entry.entry_id
            and changed.unique_id.endswith(STREAM_PATH_UNIQUE_ID_SUFFIX)
            and _live()
        ):
            entry.async_create_background_task(
                hass, _rewrite_bridge_config(refetch=False), "philips_avent_bridge_config"
            )

    entry.async_on_unload(hass.bus.async_listen(er.EVENT_ENTITY_REGISTRY_UPDATED, _on_entity_change))

    return True


async def async_unload_entry(hass: HomeAssistant, entry: ConfigEntry) -> bool:
    """Unload a config entry."""
    unload_ok = await hass.config_entries.async_unload_platforms(entry, PLATFORMS)

    if unload_ok:
        # No check runs while the entry is unloaded (disabled, say); setup raises the issue again if it still applies.
        ir.async_delete_issue(hass, DOMAIN, _rtsp_password_issue_id(entry))
        data = hass.data[DOMAIN].pop(entry.entry_id)
        for coordinator in data["coordinators"].values():
            await coordinator.stop_lan()
        await data["session"].close()

    return unload_ok


async def async_remove_entry(hass: HomeAssistant, entry: ConfigEntry) -> None:
    """Delete this entry's bridge config when the integration is removed.

    Without this the file survived the removal, and the add-on could pick it
    over the file of whatever entry the user created next (issue #52).
    """
    ir.async_delete_issue(hass, DOMAIN, _rtsp_password_issue_id(entry))
    bridge_path = Path(hass.config.path(bridge_config_filename(entry.entry_id)))

    def _unlink() -> bool:
        try:
            bridge_path.unlink()
        except FileNotFoundError:
            return False
        except OSError as err:
            _LOGGER.warning("Could not remove bridge config %s: %s", bridge_path, err)
            return False
        return True

    if await hass.async_add_executor_job(_unlink):
        _LOGGER.info("Removed bridge config %s", bridge_path)
