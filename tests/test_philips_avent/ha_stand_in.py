"""Load integration modules that import Home Assistant, against a minimal stand-in.

The rest of the suite keeps Home Assistant out by testing pure helpers. A few
decisions live in the coordinator itself, where a wrong one changes what a
monitor on protocol 3.3 does, so those tests load the real module here. The
stand-in covers only the names the coordinator, the LAN client, the camera
entity and the entry setup import.

Never used where Home Assistant is installed: the stand-in must not shadow the
real package, so those tests are reported as skipped there, not run. tinytuya
is stubbed only when it is missing, as it is in CI.
"""
from __future__ import annotations

import asyncio
import importlib
import importlib.util
import sys
import types
from datetime import UTC, datetime
from pathlib import Path

PKG_DIR = Path(__file__).parent.parent.parent / "custom_components" / "philips_avent"
PKG = "philips_avent_stand_in"


def home_assistant_installed() -> bool:
    return importlib.util.find_spec("homeassistant") is not None


class DataUpdateCoordinator:
    """What the coordinator uses of Home Assistant's base class, scheduling included.

    `async_set_updated_data` behaves as in Home Assistant 2026.10
    (helpers/update_coordinator.py): it moves the next refresh a full interval
    out, marks the last update successful, then notifies the listeners.
    `scheduled_for` stands for the next refresh, on the `clock` tests set.
    """

    def __init__(self, hass, logger, name=None, update_interval=None):
        self.hass = hass
        self.logger = logger
        self.name = name
        self.update_interval = update_interval
        self.data = None
        self.last_update_success = True
        self.clock = lambda: 0.0
        self.scheduled_for = None
        self.listener_updates = 0

    def _schedule_refresh(self):
        self.scheduled_for = self.clock() + self.update_interval.total_seconds()

    def async_set_updated_data(self, data):
        self._schedule_refresh()
        self.data = data
        self.last_update_success = True
        self.async_update_listeners()

    def async_update_listeners(self):
        self.listener_updates += 1


class UpdateFailed(Exception):
    pass


class CoordinatorEntity:
    """Home Assistant's CoordinatorEntity: available while the last refresh succeeded."""

    def __init__(self, coordinator, context=None):
        self.coordinator = coordinator

    @property
    def available(self) -> bool:
        return self.coordinator.last_update_success

    async def async_added_to_hass(self) -> None:
        pass

    def _handle_coordinator_update(self) -> None:
        self.async_write_ha_state()


class _Names:
    """Stands in for HA's enums and constant groups: any attribute is its own name."""

    def __getattr__(self, name):
        return name.lower()


class RegistryEntry:
    """An entity registry entry: the fields the integration reads."""

    def __init__(self, entity_id, unique_id, config_entry_id, disabled_by=None):
        self.entity_id, self.unique_id, self.config_entry_id = entity_id, unique_id, config_entry_id
        self.domain = entity_id.split(".", 1)[0]
        self.disabled_by = disabled_by


class EntityRegistry:
    """Home Assistant's entity registry, as a dict of entries by entity id that tests fill."""

    def __init__(self):
        self.entities: dict[str, RegistryEntry] = {}

    def async_get(self, entity_id):
        return self.entities.get(entity_id)


class ConfigEntryAuthFailed(Exception):
    pass


class ConfigEntryNotReady(Exception):
    pass


class Camera:
    """Home Assistant's Camera: `stream` is None until a viewer opened one."""

    def __init__(self):
        self.hass = None
        self.stream = None


class Hass:
    """What the camera entity uses of HomeAssistant: a task for the grab through the bridge."""

    def async_create_background_task(self, target, name, eager_start=True):
        return asyncio.get_running_loop().create_task(target, name=name)


class IssueRegistry:
    """Home Assistant's repair issues, as a dict of issue id -> its arguments."""

    def __init__(self):
        self.issues = {}

    def async_create_issue(self, hass, domain, issue_id, **kwargs):
        self.issues[(domain, issue_id)] = kwargs

    def async_delete_issue(self, hass, domain, issue_id):
        self.issues.pop((domain, issue_id), None)


async def _no_ffmpeg(*args, **kwargs):
    raise AssertionError("tests replace ffmpeg's async_get_image")


def _stand_in_modules() -> dict[str, types.ModuleType]:
    def module(name, **attrs):
        mod = types.ModuleType(name)
        mod.__dict__.update(attrs)
        return mod

    registry = EntityRegistry()
    issues = IssueRegistry()
    modules = {
        "homeassistant": module("homeassistant"),
        "homeassistant.core": module("homeassistant.core", HomeAssistant=object, callback=lambda func: func),
        "homeassistant.exceptions": module(
            "homeassistant.exceptions",
            ConfigEntryAuthFailed=ConfigEntryAuthFailed,
            ConfigEntryNotReady=ConfigEntryNotReady,
        ),
        "homeassistant.helpers": module("homeassistant.helpers"),
        "homeassistant.helpers.event": module(
            "homeassistant.helpers.event",
            async_call_later=lambda hass, delay, action: lambda: None,
            async_track_time_interval=lambda hass, action, interval: lambda: None,
        ),
        "homeassistant.helpers.restore_state": module(
            "homeassistant.helpers.restore_state",
            ExtraStoredData=type("ExtraStoredData", (), {}),
            RestoreEntity=type("RestoreEntity", (), {}),
        ),
        "homeassistant.helpers.update_coordinator": module(
            "homeassistant.helpers.update_coordinator",
            DataUpdateCoordinator=DataUpdateCoordinator,
            UpdateFailed=UpdateFailed,
            CoordinatorEntity=CoordinatorEntity,
        ),
        "homeassistant.helpers.entity_platform": module("homeassistant.helpers.entity_platform", AddEntitiesCallback=object),
        "homeassistant.helpers.entity_registry": module(
            "homeassistant.helpers.entity_registry",
            EVENT_ENTITY_REGISTRY_UPDATED="entity_registry_updated",
            registry=registry,
            async_get=lambda hass: registry,
            async_entries_for_config_entry=lambda reg, entry_id: [
                e for e in reg.entities.values() if e.config_entry_id == entry_id
            ],
        ),
        "homeassistant.helpers.issue_registry": module(
            "homeassistant.helpers.issue_registry",
            async_create_issue=issues.async_create_issue,
            async_delete_issue=issues.async_delete_issue,
            IssueSeverity=_Names(),
            registry=issues,
        ),
        "homeassistant.config_entries": module("homeassistant.config_entries", ConfigEntry=object),
        "homeassistant.const": module(
            "homeassistant.const",
            SIGNAL_STRENGTH_DECIBELS_MILLIWATT="dBm",
            EntityCategory=_Names(),
            UnitOfTemperature=_Names(),
            UnitOfTime=_Names(),
        ),
        "homeassistant.components": module("homeassistant.components"),
        "homeassistant.components.camera": module(
            "homeassistant.components.camera",
            Camera=Camera,
            CameraEntityFeature=_Names(),
            CameraEntityCapabilities=dict,
        ),
        "homeassistant.components.ffmpeg": module(
            "homeassistant.components.ffmpeg", async_get_image=_no_ffmpeg
        ),
        "homeassistant.components.binary_sensor": module(
            "homeassistant.components.binary_sensor",
            BinarySensorDeviceClass=_Names(),
            BinarySensorEntity=type("BinarySensorEntity", (), {}),
        ),
        "homeassistant.components.select": module(
            "homeassistant.components.select",
            SelectEntity=type("SelectEntity", (), {}),
        ),
        "homeassistant.components.sensor": module(
            "homeassistant.components.sensor",
            SensorDeviceClass=_Names(),
            SensorEntity=type("SensorEntity", (), {}),
            SensorStateClass=_Names(),
        ),
        "homeassistant.util": module("homeassistant.util"),
        "homeassistant.util.dt": module(
            "homeassistant.util.dt", now=lambda: datetime.now(UTC), utcnow=lambda: datetime.now(UTC)
        ),
    }
    if importlib.util.find_spec("tinytuya") is None:
        modules["tinytuya"] = module("tinytuya", Device=object, deviceScan=lambda **_: {})
    package = module(PKG)
    package.__path__ = [str(PKG_DIR)]
    modules[PKG] = package
    return modules


def load(monkeypatch, name: str) -> types.ModuleType:
    """Import `<package>.<name>` with the stand-in in place, undone by `monkeypatch`.

    Every module of the package is registered with `monkeypatch` before the
    import, so the ones it pulls in are removed again afterwards too.
    """
    for key, mod in _stand_in_modules().items():
        monkeypatch.setitem(sys.modules, key, mod)
    for path in PKG_DIR.glob("*.py"):
        key = f"{PKG}.{path.stem}"
        monkeypatch.setitem(sys.modules, key, None)
        monkeypatch.delitem(sys.modules, key)
    return importlib.import_module(f"{PKG}.{name}")
