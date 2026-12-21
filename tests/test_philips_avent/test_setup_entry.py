"""Setting up an entry when the cloud refuses one of its monitors.

Loads __init__.py against the stand-in in ha_stand_in.py, with the coordinator,
the bridge config writer and the services replaced by fakes, and runs
async_setup_entry for an account with two monitors.
"""
from __future__ import annotations

import asyncio
import importlib.util
import json
import sys

import aiohttp
import pytest

from .ha_stand_in import PKG, PKG_DIR, RegistryEntry, _Names, home_assistant_installed, load

pytestmark = pytest.mark.skipif(home_assistant_installed(), reason="uses a stand-in for Home Assistant")

CAMERAS = [
    {"id": "cam1", "name": "Monitor A", "product_id": "pid1"},
    {"id": "cam2", "name": "Monitor B", "product_id": "pid2"},
]


class FakeConfig:
    def path(self, *parts):
        return "/".join(("/nonexistent", *parts))


class FakeConfigEntries:
    def __init__(self):
        self.forwarded = []
        self.reloaded = []

    def async_update_entry(self, entry, data=None, **_):
        entry.data = data

    async def async_reload(self, entry_id):
        self.reloaded.append(entry_id)

    async def async_forward_entry_setups(self, entry, platforms):
        self.forwarded.append(entry.entry_id)


class FakeBus:
    def __init__(self):
        self.listeners = []

    def async_listen(self, event_type, listener):
        self.listeners.append((event_type, listener))
        return lambda: None


class FakeHass:
    def __init__(self):
        self.config = FakeConfig()
        self.config_entries = FakeConfigEntries()
        self.data = {}
        self.bus = FakeBus()
        self.tasks = []

    async def async_add_executor_job(self, func, *args):
        return func(*args)


class FakeEntry:
    entry_id = "entry1"

    def __init__(self, cameras=CAMERAS):
        self.data = {"sid": "sid", "device_id": "dev", "cameras": cameras}
        self.options = {"lan_streaming": False}

    def async_on_unload(self, func):
        pass

    def add_update_listener(self, listener):
        return lambda: None

    def async_create_background_task(self, hass, coro, name):
        hass.tasks.append(name)
        coro.close()


@pytest.fixture
def setup(monkeypatch):
    load(monkeypatch, "coordinator")
    api = sys.modules[f"{PKG}.api"]
    exceptions = sys.modules["homeassistant.exceptions"]
    update_failed = sys.modules["homeassistant.helpers.update_coordinator"].UpdateFailed
    monkeypatch.setattr(sys.modules["homeassistant.const"], "Platform", _Names(), raising=False)
    services = type(sys)(f"{PKG}.services")

    async def _no_services(hass):
        return None

    services.async_setup_services = _no_services
    monkeypatch.setitem(sys.modules, f"{PKG}.services", services)
    # __init__.py runs as the stand-in package itself, so its relative imports
    # find the modules loaded above and the fake services.
    spec = importlib.util.spec_from_file_location(PKG, PKG_DIR / "__init__.py", submodule_search_locations=[str(PKG_DIR)])
    module = importlib.util.module_from_spec(spec)
    monkeypatch.setitem(sys.modules, PKG, module)
    spec.loader.exec_module(module)

    async def _no_write(hass, entry, api, cameras, lan):
        return None

    write_bridge_config = module._write_bridge_config
    monkeypatch.setattr(module, "_write_bridge_config", _no_write)

    def tuya(code, message):
        # As the coordinator's poll raises it: UpdateFailed from the TuyaAPIError.
        try:
            raise update_failed(f"Error fetching data: {code}: {message}") from api.TuyaAPIError(code, message)
        except update_failed as err:
            return err

    def run(failures, cameras=CAMERAS, options=None):
        """failures: monitor id -> the coordinator's failure in its first refresh."""

        class FakeCoordinator:
            started = []

            def __init__(self, hass, api, cam_id, cam_name, **_):
                self.camera_id = cam_id
                # What async_setup_entry sets from the bridge's paths.
                self.camera_name, self.display_name, self.rtsp_path = cam_name, cam_name, None
                # What the bridge config reads.
                self.device_info, self.local_key, self.lan_ip, self.lan_protocol = {}, None, None, None

            async def async_config_entry_first_refresh(self):
                cause = failures.get(self.camera_id)
                if isinstance(cause, exceptions.ConfigEntryAuthFailed):
                    raise cause
                if cause is not None:
                    # As Home Assistant 2026.11 raises it: the failure is the cause.
                    err = exceptions.ConfigEntryNotReady()
                    err.__cause__ = cause
                    raise err

            async def start_lan(self, *args):
                FakeCoordinator.started.append(self.camera_id)

            async def stop_lan(self):
                pass

        monkeypatch.setattr(module, "PhilipsAventCoordinator", FakeCoordinator)
        hass, entry = FakeHass(), FakeEntry(cameras)
        if options is not None:
            entry.options = options

        async def scenario():
            try:
                return await module.async_setup_entry(hass, entry)
            finally:
                # An unload would close it; without one the run can warn about an unclosed session.
                if data := hass.data.get("philips_avent", {}).get(entry.entry_id):
                    await data["session"].close()

        return asyncio.run(scenario()), hass, FakeCoordinator.started

    run.tuya = tuya
    run.module = module
    run.registry = sys.modules["homeassistant.helpers.entity_registry"].registry
    run.write_bridge_config = write_bridge_config
    run.exceptions = exceptions
    return run


def _warnings(caplog):
    return [r.getMessage() for r in caplog.records if r.levelname == "WARNING" and "did not start" in r.getMessage()]


def test_the_cloud_session_gives_up_after_30_s(setup):
    # aiohttp's default is five minutes, which held a command to a silent cloud that long.
    ok, hass, _ = setup({})
    assert ok is True
    assert hass.data["philips_avent"]["entry1"]["session"].timeout.total == 30


class TestMonitorWithoutAccess:
    def test_a_monitor_the_account_cannot_reach_is_skipped(self, setup, caplog):
        caplog.set_level("WARNING")
        ok, hass, started = setup({"cam2": setup.tuya("PERMISSION_DENIED", "No access")})
        assert ok is True
        assert started == ["cam1"]
        assert list(hass.data["philips_avent"]["entry1"]["coordinators"]) == ["cam1"]
        assert hass.config_entries.forwarded == ["entry1"]
        [warning] = _warnings(caplog)
        assert warning.startswith("Monitor B did not start")
        assert "PERMISSION_DENIED: No access" in warning
        assert "reloading the integration or restarting Home Assistant tries it again" in warning

    @pytest.mark.parametrize(
        "failure",
        [
            pytest.param(lambda s: s.tuya("DEVICE_NOT_EXIST", "No such device"), id="another-tuya-code"),
            pytest.param(lambda s: aiohttp.ClientConnectionError("connection reset"), id="network"),
            pytest.param(lambda s: TimeoutError(), id="timeout"),
        ],
    )
    def test_any_other_error_still_retries_the_entry(self, setup, caplog, failure):
        caplog.set_level("WARNING")
        cause = failure(setup)
        with pytest.raises(setup.exceptions.ConfigEntryNotReady) as raised:
            setup({"cam2": cause})
        assert raised.value.__cause__ is cause
        assert not _warnings(caplog)

    def test_every_monitor_without_access_still_retries_the_entry(self, setup, caplog):
        caplog.set_level("WARNING")
        first = setup.tuya("PERMISSION_DENIED", "No access")
        with pytest.raises(setup.exceptions.ConfigEntryNotReady) as raised:
            setup({"cam1": first, "cam2": setup.tuya("PERMISSION_DENIED", "No access")})
        # The first monitor's own error, as before.
        assert raised.value.__cause__ is first
        assert not _warnings(caplog)

    def test_a_skipped_monitor_keeps_its_path_for_a_same_named_one(self, setup):
        # The bridge assigns paths over every monitor in its config, the skipped one
        # too: it keeps the plain path and the running one is served under _<id prefix>.
        name = "Philips Avent Baby Monitor"
        cameras = [
            {"id": "a1b2c3d4e5", "name": name, "product_id": "pid1"},
            {"id": "f6e5d4c3b2", "name": name, "product_id": "pid1"},
        ]
        ok, hass, started = setup({"a1b2c3d4e5": setup.tuya("PERMISSION_DENIED", "No access")}, cameras)
        assert ok is True
        assert started == ["f6e5d4c3b2"]
        coordinator = hass.data["philips_avent"]["entry1"]["coordinators"]["f6e5d4c3b2"]
        assert coordinator.rtsp_path == "Philips_Avent_Baby_Monitor_f6e5d4"
        assert coordinator.display_name == "Philips Avent Baby Monitor f6e5d4"

    def test_a_refused_session_still_asks_for_a_new_login(self, setup):
        refused = setup.exceptions.ConfigEntryAuthFailed("Authentication failed: USER_SESSION_LOSS")
        with pytest.raises(setup.exceptions.ConfigEntryAuthFailed):
            setup({"cam2": refused})


class TestUpdateListener:
    """Home Assistant calls the update listener on every update of the entry, its data too."""

    @staticmethod
    def _updated(setup, options):
        ok, hass, _ = setup({})
        assert ok is True
        entry = type("Entry", (), {"entry_id": "entry1", "options": options})()
        asyncio.run(setup.module._async_options_updated(hass, entry))
        return hass.config_entries.reloaded

    def test_an_update_of_the_data_alone_does_not_reload(self, setup):
        # A reauth stores the new session and reloads the entry itself.
        assert self._updated(setup, {"lan_streaming": False}) == []

    def test_an_options_change_reloads(self, setup):
        assert self._updated(setup, {"lan_streaming": True}) == ["entry1"]

    def test_an_entry_that_is_not_loaded_reloads_as_before(self, setup):
        hass = FakeHass()
        entry = type("Entry", (), {"entry_id": "entry1", "options": {}})()
        asyncio.run(setup.module._async_options_updated(hass, entry))
        assert hass.config_entries.reloaded == ["entry1"]


class TestStatusPort:
    """The bridge serves /status only while a Stream path sensor of the entry is enabled."""

    @staticmethod
    def _written(setup, monkeypatch, tmp_path, *entries):
        registry = setup.registry
        for e in entries:
            registry.entities[e.entity_id] = e
        hass = FakeHass()
        monkeypatch.setattr(hass.config, "path", lambda *parts: str(tmp_path.joinpath(*parts)))
        monkeypatch.setattr(hass.config_entries, "async_entries", lambda domain: [FakeEntry()], raising=False)
        api = type("Api", (), {"device_id": "dev"})()
        asyncio.run(setup.write_bridge_config(hass, FakeEntry(), api, CAMERAS, {}))
        return json.loads((tmp_path / "philips_avent_bridge_entry1.json").read_text())

    def test_off_without_a_stream_path_sensor(self, setup, monkeypatch, tmp_path):
        config = self._written(setup, monkeypatch, tmp_path, RegistryEntry("sensor.a_temperature", "cam1_temperature", "entry1"))
        assert "status_port" not in config

    def test_off_while_the_sensor_is_disabled(self, setup, monkeypatch, tmp_path):
        config = self._written(
            setup, monkeypatch, tmp_path, RegistryEntry("sensor.a_stream_path", "cam1_stream_path", "entry1", "integration")
        )
        assert "status_port" not in config

    def test_off_for_another_entrys_sensor(self, setup, monkeypatch, tmp_path):
        config = self._written(setup, monkeypatch, tmp_path, RegistryEntry("sensor.b_stream_path", "cam9_stream_path", "entry2"))
        assert "status_port" not in config

    def test_on_the_port_after_rtsp_while_one_is_enabled(self, setup, monkeypatch, tmp_path):
        config = self._written(
            setup, monkeypatch, tmp_path,
            RegistryEntry("sensor.a_stream_path", "cam1_stream_path", "entry1", "integration"),
            RegistryEntry("sensor.b_stream_path", "cam2_stream_path", "entry1"),
        )
        assert config["bridge_port"] == 38554
        assert config["status_port"] == 38555

    @pytest.mark.parametrize(
        ("entity_id", "unique_id", "changes", "rewrites"),
        [
            pytest.param("sensor.a_stream_path", "cam1_stream_path", {"disabled_by": "integration"}, True, id="enabled"),
            pytest.param("sensor.a_stream_path", "cam1_stream_path", {"disabled_by": None}, True, id="disabled"),
            pytest.param("sensor.a_stream_path", "cam1_stream_path", {"name": None}, False, id="renamed"),
            pytest.param("sensor.a_temperature", "cam1_temperature", {"disabled_by": "integration"}, False, id="other-sensor"),
        ],
    )
    def test_enabling_or_disabling_the_sensor_rewrites_the_config(self, setup, entity_id, unique_id, changes, rewrites):
        ok, hass, _ = setup({})
        assert ok is True
        setup.registry.entities[entity_id] = RegistryEntry(entity_id, unique_id, "entry1")
        [(event_type, listener)] = hass.bus.listeners
        assert event_type == "entity_registry_updated"
        event = type("Event", (), {"data": {"action": "update", "entity_id": entity_id, "changes": changes}})()
        listener(event)
        assert hass.tasks == (["philips_avent_bridge_config"] if rewrites else [])


class TestRTSPPasswordCheck:
    """With the RTSP password on, setup starts the check whose answers raise or clear a repair issue."""

    @staticmethod
    def _check(setup, options):
        tasks = []

        class Entry(FakeEntry):
            def async_create_background_task(self, hass, coro, name):
                tasks.append(coro)

        entry = Entry()
        entry.options = options
        registry = sys.modules["homeassistant.helpers.issue_registry"].registry
        setup.module._check_rtsp_password(FakeHass(), entry)
        return tasks, registry.issues

    def test_off_clears_the_issue_and_checks_nothing(self, setup):
        registry = sys.modules["homeassistant.helpers.issue_registry"].registry
        registry.issues[("philips_avent", "rtsp_password_not_enforced_entry1")] = {}
        tasks, issues = self._check(setup, {"rtsp_auth": False, "bridge_rtsp_password": "pw"})
        assert tasks == [] and issues == {}

    def test_on_raises_the_issue_while_the_bridge_serves_without_it(self, setup, monkeypatch):
        options = {"rtsp_auth": True, "bridge_rtsp_password": "pw", "bridge_host": "", "bridge_port": 40000}
        probed = []

        async def fake_probe(host, port):
            probed.append((host, port))
            return answers.pop(0)

        answers = [False, True]
        monkeypatch.setattr(setup.module, "bridge_asks_for_password", fake_probe)
        tasks, issues = self._check(setup, options)
        [watch] = tasks
        seen = []

        async def run():
            # The watch waits a minute first and half an hour between checks: step it by hand.
            real_sleep = asyncio.sleep

            async def no_sleep(delay):
                seen.append(dict(issues))
                await real_sleep(0)

            monkeypatch.setattr(asyncio, "sleep", no_sleep)
            await watch

        asyncio.run(run())
        # An empty host is localhost, as in the camera's stream URL.
        assert probed == [("localhost", 40000), ("localhost", 40000)]
        # Before the first check no issue; after the 200-like answer one, with the bridge's address; after the 401 none.
        assert seen[0] == {}
        assert seen[1] == {("philips_avent", "rtsp_password_not_enforced_entry1"): {
            "is_fixable": False,
            "severity": "warning",
            "translation_key": "rtsp_password_not_enforced",
            "translation_placeholders": {"bridge": "localhost:40000", "version": "2026.12.0"},
        }}
        assert issues == {}

    def test_setup_starts_the_check_only_with_the_option_on(self, setup):
        _, hass, _ = setup({}, options={"lan_streaming": False, "rtsp_auth": True, "bridge_rtsp_password": "pw"})
        assert hass.tasks == ["philips_avent_rtsp_password_check"]
        _, hass, _ = setup({})
        assert hass.tasks == []

    def test_unloading_the_entry_clears_the_issue(self, setup):
        # A disabled entry runs no check that could clear it; setup raises it again if it still applies.
        ok, hass, _ = setup({})
        assert ok is True

        async def unload_platforms(entry, platforms):
            return True

        hass.config_entries.async_unload_platforms = unload_platforms
        registry = sys.modules["homeassistant.helpers.issue_registry"].registry
        registry.issues[("philips_avent", "rtsp_password_not_enforced_entry1")] = {}
        assert asyncio.run(setup.module.async_unload_entry(hass, FakeEntry())) is True
        assert registry.issues == {}

    def test_removing_the_entry_clears_the_issue(self, setup):
        registry = sys.modules["homeassistant.helpers.issue_registry"].registry
        registry.issues[("philips_avent", "rtsp_password_not_enforced_entry1")] = {}
        asyncio.run(setup.module.async_remove_entry(FakeHass(), FakeEntry()))
        assert registry.issues == {}
