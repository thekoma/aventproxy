"""How the coordinator uses the cloud around a LAN session (fork a59b77f, 619981b).

A session that negotiated 3.4 or up pushes state and alarms on its own, so the
cloud poll pauses and a delivered command is not mirrored. Below 3.4 everything
stays as it was: the maintainer's SCD973 on firmware 1.4.0 speaks 3.3.
"""
from __future__ import annotations

import asyncio

import aiohttp
import pytest

from .ha_stand_in import home_assistant_installed, load

pytestmark = pytest.mark.skipif(home_assistant_installed(), reason="uses a stand-in for Home Assistant")

# DPS 212 has reported an alarm before, so a 3.4+ session can pause the poll.
STATE = {"138": False, "207": 2345, "212": "eyJjbWQiOiJpcGNfbW90aW9uIn0="}


class FakeEntry:
    def __init__(self):
        self.reauths = 0

    def async_start_reauth(self, hass):
        self.reauths += 1


class FakeLan:
    def __init__(self, version: float | None, delivered: bool = True, protocol: str = ""):
        self.connected = version is not None
        # A connected fake has proven its key unless a test says otherwise.
        self.proven = self.connected
        self.session_version = version
        self.protocol = protocol
        self.delivered = delivered
        self.sent: list[dict] = []
        self.repeatable: list[bool] = []
        self.confirm_keys: list[tuple] = []
        self.keys: list[str] = []
        self.ip = "10.0.0.7"

    def set_local_key(self, key):
        self.keys.append(key)

    async def set_dps(self, dps, *, repeatable=True, confirm_keys=()):
        self.confirm_keys.append(tuple(confirm_keys))
        self.sent.append(dps)
        self.repeatable.append(repeatable)
        return {"success": True} if self.delivered else None

    async def stop(self):
        pass


class FakeApi:
    def __init__(
        self, rssi_error: Exception | None = None, local_key: str | None = None, device_error: Exception | None = None
    ):
        self.local_key = local_key
        self.device_error = device_error
        self.published: list[dict] = []
        self.device_calls = 0
        self.rssi_calls = 0
        self.rssi_error = rssi_error

    async def set_dps(self, dev_id, dps):
        self.published.append(dps)
        return {}

    async def get_device(self, dev_id):
        self.device_calls += 1
        if self.device_error:
            raise self.device_error
        device = {"dps": {**STATE, "207": 2400}}
        if self.local_key:
            device["localKey"] = self.local_key
        return device

    async def get_rssi(self, dev_id):
        self.rssi_calls += 1
        if self.rssi_error:
            raise self.rssi_error
        return {"value": -61}

    async def get_sleep_day(self, dev_id, date):
        return []

    async def get_audio_catalogue(self, dev_id, code):
        return {"audioInfoVOList": []}


@pytest.fixture
def make(monkeypatch):
    module = load(monkeypatch, "coordinator")

    def _make(version: float | None, *, delivered: bool = True, data: dict | None = STATE, api=None):
        coordinator = module.PhilipsAventCoordinator(object(), api or FakeApi(), "cam", "Nursery")
        coordinator.data = dict(data) if data is not None else None
        coordinator._lan_client = FakeLan(version, delivered) if version is not None else None
        return coordinator

    return _make


class TestCommands:
    def test_a_3_3_session_still_mirrors_to_the_cloud(self, make):
        coordinator = make(3.3)
        asyncio.run(coordinator.set_dps({"138": True}))
        assert coordinator._lan_client.sent == [{"138": True}]
        assert coordinator.api.published == [{"138": True}]

    def test_a_3_3_session_still_keeps_lullaby_steps_off_the_cloud(self, make):
        coordinator = make(3.3)
        asyncio.run(coordinator.set_dps({"201": "next"}))
        assert coordinator.api.published == []
        # And tells the LAN client a step must not be sent twice.
        assert coordinator._lan_client.repeatable == [False]

    def test_the_key_a_value_is_reported_under_confirms_its_lan_write(self, make):
        # The monitor answers a track pick in DPS 248, not in the 202 written.
        coordinator = make(3.5)
        asyncio.run(coordinator.set_dps({"202": "pick"}, optimistic={"248": "track"}))
        assert coordinator._lan_client.confirm_keys == [("248",)]

    def test_absolute_values_may_be_sent_again(self, make):
        coordinator = make(3.3)
        asyncio.run(coordinator.set_dps({"138": True}))
        assert coordinator._lan_client.repeatable == [True]

    def test_a_3_5_session_keeps_a_delivered_command_local(self, make):
        coordinator = make(3.5)
        asyncio.run(coordinator.set_dps({"138": True}))
        assert coordinator._lan_client.sent == [{"138": True}]
        assert coordinator.api.published == []
        assert coordinator.data["138"] is True

    def test_a_3_5_session_still_polled_keeps_the_mirror(self, make):
        # No DPS 212 yet, so the cloud is still polled: without the mirror the
        # next poll could hand back a cloud state that never heard of the command.
        coordinator = make(3.5, data={"138": False, "207": 2345})
        asyncio.run(coordinator.set_dps({"138": True}))
        assert coordinator._lan_client.sent == [{"138": True}]
        assert coordinator.api.published == [{"138": True}]
        asyncio.run(coordinator.set_dps({"201": "next"}))
        assert coordinator.api.published == [{"138": True}]

    def test_a_command_the_lan_could_not_deliver_goes_through_the_cloud(self, make):
        for version in (3.3, 3.5):
            coordinator = make(version, delivered=False)
            asyncio.run(coordinator.set_dps({"201": "next"}))
            assert coordinator.api.published == [{"201": "next"}]

    def test_without_a_session_the_cloud_carries_the_command(self, make):
        coordinator = make(None)
        asyncio.run(coordinator.set_dps({"138": True}))
        assert coordinator.api.published == [{"138": True}]


class TestPoll:
    def test_a_3_3_session_keeps_polling(self, make):
        coordinator = make(3.3)
        data = asyncio.run(coordinator._async_update_data())
        assert coordinator.api.device_calls == 1
        assert data["207"] == 2400

    def test_a_3_5_session_pauses_the_poll_and_keeps_the_state(self, make):
        coordinator = make(3.5)
        data = asyncio.run(coordinator._async_update_data())
        assert coordinator.api.device_calls == 0
        assert data == STATE

    def test_a_paused_poll_ticks_fast_so_it_resumes_quickly(self, make):
        coordinator = make(3.5)
        asyncio.run(coordinator._async_update_data())
        assert coordinator.update_interval.total_seconds() == 30

    def test_a_monitor_that_never_reported_dps_212_keeps_polling(self, make):
        # Its alerts may come in 250 and 141, which nothing shows pushing on 3.4+.
        coordinator = make(3.5, data={"138": False, "207": 2345})
        asyncio.run(coordinator._async_update_data())
        assert coordinator.api.device_calls == 1

    def test_the_first_refresh_always_asks_the_cloud(self, make):
        coordinator = make(3.5, data=None)
        asyncio.run(coordinator._async_update_data())
        assert coordinator.api.device_calls == 1

    def test_the_poll_resumes_once_the_session_is_gone(self, make):
        coordinator = make(3.5)
        asyncio.run(coordinator._async_update_data())
        coordinator._lan_client.connected = False
        coordinator._lan_client.session_version = None
        asyncio.run(coordinator._async_update_data())
        assert coordinator.api.device_calls == 1

    def test_a_paused_poll_still_refreshes_the_wifi_signal(self, make):
        coordinator = make(3.5)
        asyncio.run(coordinator._async_update_data())
        assert coordinator.api.rssi_calls == 1
        assert coordinator.rssi == -61

    def test_a_failed_signal_reading_keeps_the_entities_available(self, make):
        # An exception out of the update would mark every entity unavailable.
        coordinator = make(3.5, api=FakeApi(rssi_error=aiohttp.ClientError("down")))
        assert asyncio.run(coordinator._async_update_data()) == STATE

    def test_an_html_error_page_keeps_the_entities_available(self, make):
        import json

        error = json.JSONDecodeError("Expecting value", "<html>502 Bad Gateway</html>", 0)
        coordinator = make(3.5, api=FakeApi(rssi_error=error))
        assert asyncio.run(coordinator._async_update_data()) == STATE

    def test_an_empty_signal_answer_keeps_the_last_reading(self, make):
        coordinator = make(3.5)
        coordinator.rssi = -70

        async def null_answer(dev_id):
            return None

        coordinator.api.get_rssi = null_answer
        assert asyncio.run(coordinator._async_update_data()) == STATE
        assert coordinator.rssi == -70

    def test_a_refused_session_still_reaches_reauth_behind_a_paused_poll(self, make):
        import sys

        coordinator = make(3.5)
        coordinator.config_entry = FakeEntry()
        module = sys.modules[type(coordinator).__module__]
        coordinator.api.rssi_error = module.TuyaAPIError("SID_INVALID", "session invalid")
        # The live session keeps the entities available; the reauth flow still starts.
        assert asyncio.run(coordinator._async_update_data()) == STATE
        assert coordinator.config_entry.reauths == 1


class TestBaseline:
    def test_a_baseline_updates_state_without_counting_as_a_push(self, make):
        coordinator = make(3.5)
        coordinator._on_lan_dps_update({"250": "motion_detection", "207": 2500}, True)
        assert coordinator.data["207"] == 2500
        assert coordinator.lan_update_sequence == 0
        assert coordinator.last_lan_dps == {}

    def test_a_push_counts(self, make):
        coordinator = make(3.5)
        coordinator._on_lan_dps_update({"250": "motion_detection"})
        assert coordinator.lan_update_sequence == 1
        assert coordinator.last_lan_dps == {"250": "motion_detection"}


class TestAlertDetectors:
    """Pairing the alert switches follows the protocol the monitor confirmed, not the live session."""

    def test_a_3_5_monitor_runs_one_detector(self, make):
        coordinator = make(None)
        coordinator._lan_client = FakeLan(None, protocol="3.5")
        assert coordinator.alert_detectors_exclusive

    def test_a_3_4_monitor_keeps_its_switches_independent(self, make):
        # Issue #110: an SCD951 on 3.4 ran both detectors at once for days.
        coordinator = make(None)
        coordinator._lan_client = FakeLan(None, protocol="3.4")
        assert not coordinator.alert_detectors_exclusive

    def test_a_3_3_monitor_keeps_its_switches_independent(self, make):
        coordinator = make(3.3)
        coordinator._lan_client.protocol = "3.3"
        assert not coordinator.alert_detectors_exclusive

    def test_without_a_lan_client_nothing_is_paired(self, make):
        assert not make(None).alert_detectors_exclusive


class TestOptimisticEcho:
    """Entities never write into coordinator.data; the coordinator echoes a command itself."""

    def test_a_track_choice_shows_under_the_key_the_monitor_reports_it(self, make):
        for version in (None, 3.3, 3.5):
            coordinator = make(version)
            before = coordinator.data
            echo = {"248": '{"bizcode":"phi-no-bm","id":3542155,"errcode":0}'}
            asyncio.run(coordinator.set_dps({"202": "{}", "201": "play"}, optimistic=echo))
            assert coordinator.data["248"] == echo["248"]
            assert coordinator.data["246"] == "playing"
            assert "248" not in before


class TestLocalKey:
    """Entries store no local key; the coordinator adopts the one the first refresh returns."""

    def _capture(self, coordinator, monkeypatch):
        import sys

        started = []

        class Client:
            def __init__(self, hass, device_id, local_key, *args, **kwargs):
                started.append(local_key)

            async def start(self):
                pass

        monkeypatch.setattr(sys.modules[type(coordinator).__module__], "TuyaLANClient", Client)
        return started

    def test_the_key_comes_from_the_first_refresh(self, make, monkeypatch):
        coordinator = make(None)
        coordinator.device_info = {"localKey": "fake-local-key"}
        started = self._capture(coordinator, monkeypatch)
        asyncio.run(coordinator.start_lan())
        assert started == ["fake-local-key"]
        assert coordinator.local_key == "fake-local-key"

    def test_without_a_key_there_is_no_lan_session(self, make, monkeypatch):
        coordinator = make(None)
        started = self._capture(coordinator, monkeypatch)
        asyncio.run(coordinator.start_lan())
        assert started == []
        assert coordinator.local_key is None


class TestPushesLeaveThePollAlone:
    """Home Assistant's async_set_updated_data reschedules the next refresh a full interval out.

    Called on every push, SenseIQ statuses every few seconds kept a 3.3 monitor's
    cloud poll, its only source of alarms, from ever running.
    """

    def _scheduled(self, coordinator):
        clock = [0.0]
        coordinator.clock = lambda: clock[0]
        coordinator._schedule_refresh()  # what Home Assistant does after a refresh
        return clock, coordinator.scheduled_for

    def test_the_stand_in_reschedules_as_home_assistant_does(self, make):
        coordinator = make(3.3)
        clock, due = self._scheduled(coordinator)
        clock[0] = 10
        coordinator.async_set_updated_data(dict(STATE))
        assert coordinator.scheduled_for == due + 10

    def test_pushes_faster_than_the_poll_do_not_delay_it(self, make):
        coordinator = make(3.3)
        clock, due = self._scheduled(coordinator)
        for second in range(3, 300, 3):
            clock[0] = second
            coordinator._on_lan_dps_update({"3": f'{{"r":"b","br":{20 + second % 3}}}', "207": 2300 + second})
        assert coordinator.scheduled_for == due
        assert coordinator.data["207"] == 2300 + 297
        assert coordinator.listener_updates == 99

    def test_a_settled_lullaby_state_does_not_delay_it_either(self, make):
        import time

        coordinator = make(3.3)
        clock, due = self._scheduled(coordinator)
        clock[0] = 10
        coordinator._pending_lullaby = "playing"
        coordinator._pending_lullaby_since = time.monotonic() - 60
        coordinator._commit_lullaby_state()
        assert coordinator.data["246"] == "playing"
        assert coordinator.scheduled_for == due

    def test_commands_in_quick_succession_do_not_delay_it(self, make):
        # Commands closer together than the poll interval: each echo moved the poll out.
        coordinator = make(3.3)
        clock, due = self._scheduled(coordinator)
        for second in range(1, 30):
            clock[0] = second
            asyncio.run(coordinator.set_dps({"209": second}))
        assert coordinator.scheduled_for == due
        assert coordinator.data["209"] == 29
        assert coordinator.listener_updates == 29

    def test_a_command_echo_does_not_end_a_failed_poll(self, make):
        # Without a session the command only went to the cloud: nothing proves it is back.
        coordinator = make(None)
        coordinator.last_update_success = False
        asyncio.run(coordinator.set_dps({"138": True}))
        assert coordinator.data["138"] is True
        assert coordinator.last_update_success is False

    def test_a_push_restores_availability_after_a_failed_poll(self, make):
        # A push proves the LAN session is live (round 3: LAN whenever possible).
        coordinator = make(3.3)
        coordinator.last_update_success = False
        coordinator._on_lan_dps_update({"207": 2500})
        assert coordinator.last_update_success is True
        assert coordinator.data["207"] == 2500


class TestRotatedLocalKey:
    """A key the cloud rotated reaches the running LAN client and the bridge config."""

    def _with_key(self, make, api_key, version=3.3):
        coordinator = make(version, api=FakeApi(local_key=api_key))
        coordinator._local_key = "fake-old-key"
        rewrites = []
        coordinator._rewrite_bridge_config = rewrites.append
        return coordinator, rewrites

    def test_a_new_key_is_handed_over_and_the_bridge_config_rewritten(self, make):
        coordinator, rewrites = self._with_key(make, "fake-new-key")
        asyncio.run(coordinator._async_update_data())
        assert coordinator._lan_client.keys == ["fake-new-key"]
        assert coordinator.local_key == "fake-new-key"
        assert rewrites == ["10.0.0.7"]
        asyncio.run(coordinator._async_update_data())
        assert coordinator._lan_client.keys == ["fake-new-key"]
        assert rewrites == ["10.0.0.7"]

    def test_the_same_key_changes_nothing(self, make):
        coordinator, rewrites = self._with_key(make, "fake-old-key")
        asyncio.run(coordinator._async_update_data())
        assert coordinator._lan_client.keys == []
        assert rewrites == []

    def test_a_device_record_without_a_key_keeps_the_one_in_use(self, make):
        coordinator, rewrites = self._with_key(make, None)
        asyncio.run(coordinator._async_update_data())
        assert coordinator.local_key == "fake-old-key"
        assert rewrites == []


class TestCloudFailureBehindALanSession:
    """LAN whenever possible: a live session keeps the entities available through a cloud failure."""

    def _module(self, coordinator):
        import sys

        return sys.modules[type(coordinator).__module__]

    def _messages(self, caplog, level):
        return [r.getMessage() for r in caplog.records if r.levelname == level and "Cloud for" in r.getMessage()]

    def test_failures_keep_the_state_and_log_once_each_way(self, make, caplog):
        caplog.set_level("DEBUG")
        coordinator = make(3.3, api=FakeApi(device_error=aiohttp.ClientError("cloud down")))
        for _ in range(3):
            assert asyncio.run(coordinator._async_update_data()) == STATE
        assert len(self._messages(caplog, "WARNING")) == 1
        coordinator.api.device_error = None
        assert asyncio.run(coordinator._async_update_data())["207"] == 2400
        asyncio.run(coordinator._async_update_data())
        assert len(self._messages(caplog, "INFO")) == 1
        assert len(self._messages(caplog, "WARNING")) == 1

    def test_every_kind_of_cloud_failure_is_covered(self, make):
        coordinator = make(3.3)
        module = self._module(coordinator)
        for error in (
            aiohttp.ClientError("down"), TimeoutError(), ValueError("not json"),
            module.TuyaAPIError("SYSTEM_ERROR", "busy"),
        ):
            coordinator.api.device_error = error
            assert asyncio.run(coordinator._async_update_data()) == STATE

    def test_a_refused_session_starts_reauth_once_and_stays_available(self, make):
        coordinator = make(3.3)
        coordinator.config_entry = FakeEntry()
        coordinator.api.device_error = self._module(coordinator).TuyaAPIError("SID_INVALID", "session invalid")
        for _ in range(3):
            assert asyncio.run(coordinator._async_update_data()) == STATE
        assert coordinator.config_entry.reauths == 1

    def test_a_refused_session_says_so_in_one_warning(self, make, caplog):
        caplog.set_level("DEBUG")
        coordinator = make(3.3)
        coordinator.config_entry = FakeEntry()
        coordinator.api.device_error = self._module(coordinator).TuyaAPIError("SID_INVALID", "session invalid")
        for _ in range(3):
            asyncio.run(coordinator._async_update_data())
        warnings = [r.getMessage() for r in caplog.records if r.levelname == "WARNING"]
        assert len(warnings) == 1
        assert "Tuya session for Nursery is no longer valid" in warnings[0]

    def test_without_a_lan_session_the_failure_raises_as_before(self, make, caplog):
        caplog.set_level("DEBUG")
        coordinator = make(None, api=FakeApi(device_error=aiohttp.ClientError("cloud down")))
        with pytest.raises(aiohttp.ClientError):
            asyncio.run(coordinator._async_update_data())
        module = self._module(coordinator)
        coordinator.api.device_error = module.TuyaAPIError("SYSTEM_ERROR", "busy")
        with pytest.raises(module.UpdateFailed):
            asyncio.run(coordinator._async_update_data())
        coordinator.api.device_error = module.TuyaAPIError("SID_INVALID", "session invalid")
        with pytest.raises(module.ConfigEntryAuthFailed):
            asyncio.run(coordinator._async_update_data())
        assert self._messages(caplog, "WARNING") == []

    def test_a_dropped_session_hands_availability_back_to_the_poll(self, make):
        coordinator = make(3.3, api=FakeApi(device_error=aiohttp.ClientError("cloud down")))
        assert asyncio.run(coordinator._async_update_data()) == STATE
        coordinator._lan_client.connected = coordinator._lan_client.proven = False
        with pytest.raises(aiohttp.ClientError):
            asyncio.run(coordinator._async_update_data())

    def test_the_first_refresh_still_needs_the_cloud(self, make):
        coordinator = make(3.3, data=None, api=FakeApi(device_error=aiohttp.ClientError("cloud down")))
        with pytest.raises(aiohttp.ClientError):
            asyncio.run(coordinator._async_update_data())

    def test_a_session_coming_up_restores_availability_at_once(self, make):
        coordinator = make(3.3)
        coordinator.last_update_success = False
        before = coordinator.listener_updates
        coordinator._mark_lan_live()
        assert coordinator.last_update_success is True
        assert coordinator.listener_updates == before + 1

    def test_an_available_coordinator_is_left_alone(self, make):
        coordinator = make(3.3)
        before = coordinator.listener_updates
        coordinator._mark_lan_live()
        assert coordinator.listener_updates == before


class TestOnlyAProvenSessionCounts:
    """A bare 3.3 connect proves neither the key nor the version (review M7, M3)."""

    def test_an_unproven_session_does_not_cover_a_failing_poll(self, make):
        coordinator = make(3.3, api=FakeApi(device_error=aiohttp.ClientError("cloud down")))
        coordinator._lan_client.proven = False
        with pytest.raises(aiohttp.ClientError):
            asyncio.run(coordinator._async_update_data())
        coordinator._lan_client.proven = True
        assert asyncio.run(coordinator._async_update_data()) == STATE

    def test_an_unproven_session_does_not_restore_availability(self, make):
        coordinator = make(3.3)
        coordinator._lan_client.proven = False
        coordinator.last_update_success = False
        coordinator._mark_lan_live()
        assert coordinator.last_update_success is False

    def test_a_lullaby_settling_after_the_session_dropped_leaves_availability_alone(self, make):
        import time

        coordinator = make(3.3)
        coordinator._lan_client.connected = coordinator._lan_client.proven = False
        coordinator.last_update_success = False
        coordinator._pending_lullaby = "playing"
        coordinator._pending_lullaby_since = time.monotonic() - 60
        coordinator._commit_lullaby_state()
        assert coordinator.data["246"] == "playing"
        assert coordinator.last_update_success is False


class TestOneWarningAndOneRecoveryPerOutage:
    """Each cloud outage logs one failure line and one recovery line, however the session behaves (review M4)."""

    def _messages(self, caplog, level):
        return [r.getMessage() for r in caplog.records if r.levelname == level and "Cloud for" in r.getMessage()]

    def _poll(self, coordinator):
        """What Home Assistant does around _async_update_data, for last_update_success."""
        try:
            data = asyncio.run(coordinator._async_update_data())
        except (aiohttp.ClientError, ValueError):
            coordinator.last_update_success = False
            return None
        coordinator.last_update_success = True
        return data

    def test_a_session_that_flaps_during_the_outage_warns_once(self, make, caplog):
        caplog.set_level("DEBUG")
        coordinator = make(3.3, api=FakeApi(device_error=aiohttp.ClientError("cloud down")))
        lan = coordinator._lan_client
        assert self._poll(coordinator) == STATE
        lan.connected = lan.proven = False
        assert self._poll(coordinator) is None
        lan.connected = lan.proven = True
        coordinator._mark_lan_live()
        assert self._poll(coordinator) == STATE
        coordinator.api.device_error = None
        assert self._poll(coordinator)["207"] == 2400
        assert len(self._messages(caplog, "WARNING")) == 1
        assert len(self._messages(caplog, "INFO")) == 1

    def test_a_recovery_after_the_session_came_back_is_logged(self, make, caplog):
        # Home Assistant's own "recovered" is skipped once the session restored
        # availability, so this one has to come from us.
        caplog.set_level("DEBUG")
        coordinator = make(3.3, api=FakeApi(device_error=aiohttp.ClientError("cloud down")))
        lan = coordinator._lan_client
        lan.connected = lan.proven = False
        assert self._poll(coordinator) is None
        lan.connected = lan.proven = True
        coordinator._mark_lan_live()
        coordinator.api.device_error = None
        assert self._poll(coordinator)["207"] == 2400
        assert len(self._messages(caplog, "INFO")) == 1
        assert self._messages(caplog, "WARNING") == []

    def test_without_a_session_home_assistant_logs_the_recovery(self, make, caplog):
        caplog.set_level("DEBUG")
        coordinator = make(None, api=FakeApi(device_error=aiohttp.ClientError("cloud down")))
        assert self._poll(coordinator) is None
        coordinator.api.device_error = None
        assert self._poll(coordinator)
        assert self._messages(caplog, "INFO") == []
        assert self._messages(caplog, "WARNING") == []

    def test_behind_a_paused_poll_the_signal_call_opens_and_closes_the_episode(self, make, caplog):
        caplog.set_level("DEBUG")
        coordinator = make(3.5, api=FakeApi(rssi_error=aiohttp.ClientError("cloud down")))
        assert self._poll(coordinator) == STATE
        coordinator._rssi_refreshed_at = None
        assert self._poll(coordinator) == STATE
        assert len(self._messages(caplog, "WARNING")) == 1
        coordinator.api.rssi_error = None
        coordinator._rssi_refreshed_at = None
        assert self._poll(coordinator) == STATE
        assert len(self._messages(caplog, "INFO")) == 1


def test_the_stand_in_leaves_no_modules_behind():
    import sys

    from .ha_stand_in import PKG

    assert [name for name in sys.modules if name == PKG or name.startswith(f"{PKG}.")] == []


class TestATuyaErrorIsAnAnswer:
    """Behind a paused poll, a Tuya error code from the signal call means the cloud is up (re-review N1)."""

    def _messages(self, caplog, level):
        return [r.getMessage() for r in caplog.records if r.levelname == level and "Cloud for" in r.getMessage()]

    def _tuya_error(self, coordinator, code):
        import sys

        return sys.modules[type(coordinator).__module__].TuyaAPIError(code, "from the cloud")

    def test_it_opens_no_outage(self, make, caplog):
        caplog.set_level("DEBUG")
        coordinator = make(3.5)
        coordinator.api.rssi_error = self._tuya_error(coordinator, "FUNCTION_NOT_SUPPORT")
        coordinator.rssi = -70
        assert asyncio.run(coordinator._async_update_data()) == STATE
        assert self._messages(caplog, "WARNING") == []
        assert coordinator._cloud_failing is False
        assert coordinator.rssi == -70

    def test_it_closes_an_outage_that_was_open(self, make, caplog):
        caplog.set_level("DEBUG")
        coordinator = make(3.5, api=FakeApi(rssi_error=aiohttp.ClientError("cloud down")))
        asyncio.run(coordinator._async_update_data())
        assert len(self._messages(caplog, "WARNING")) == 1
        coordinator.api.rssi_error = self._tuya_error(coordinator, "FUNCTION_NOT_SUPPORT")
        coordinator._rssi_refreshed_at = None
        asyncio.run(coordinator._async_update_data())
        assert len(self._messages(caplog, "INFO")) == 1
        assert coordinator._cloud_failing is False

    def test_a_refused_session_is_still_not_an_answer(self, make):
        coordinator = make(3.5)
        coordinator.config_entry = FakeEntry()
        coordinator.api.rssi_error = self._tuya_error(coordinator, "SID_INVALID")
        assert asyncio.run(coordinator._async_update_data()) == STATE
        assert coordinator.config_entry.reauths == 1
        assert coordinator._cloud_failing is True


@pytest.fixture
def platforms(make):
    """binary_sensor and sensor, loaded into the same stand-in package as the coordinator."""
    import importlib

    from .ha_stand_in import PKG

    return importlib.import_module(f"{PKG}.binary_sensor"), importlib.import_module(f"{PKG}.sensor")


class TestDeafAlertsReadUnavailable:
    """A covered cloud failure must not leave a poll-fed alert sensor looking healthy."""

    def _refresh(self, coordinator):
        """_async_update_data, and the success Home Assistant records when it returns."""
        data = asyncio.run(coordinator._async_update_data())
        coordinator.last_update_success = True
        return data

    def _alerts(self, binary, coordinator):
        return [cls(coordinator, "cam") for cls in (
            binary.AventMotionDetected, binary.AventSoundDetected, binary.AventCryDetected,
        )]

    def test_on_3_3_the_alerts_go_unavailable_and_temperature_stays(self, make, platforms):
        binary, sensor = platforms
        coordinator = make(3.3, api=FakeApi(device_error=aiohttp.ClientError("cloud down")))
        alerts = self._alerts(binary, coordinator)
        temperature = sensor.AventTemperatureSensor(coordinator, "cam")
        lullaby = binary.AventLullabyPlaying(coordinator, "cam")
        assert all(alert.available for alert in alerts)

        assert self._refresh(coordinator) == STATE
        assert temperature.available
        assert temperature.native_value == 23.45
        assert lullaby.available
        assert not any(alert.available for alert in alerts)

        coordinator.api.device_error = None
        self._refresh(coordinator)
        assert all(alert.available for alert in alerts)

    def test_behind_a_paused_3_5_poll_the_alerts_stay_available(self, make, platforms):
        # The alerts push over the LAN there, so a failing signal call deafens nothing.
        binary, sensor = platforms
        coordinator = make(3.5, api=FakeApi(rssi_error=aiohttp.ClientError("cloud down")))
        alerts = self._alerts(binary, coordinator)
        assert self._refresh(coordinator) == STATE
        assert coordinator._cloud_failing
        assert all(alert.available for alert in alerts)
        assert sensor.AventTemperatureSensor(coordinator, "cam").available

    def test_a_3_5_monitor_without_dps_212_is_treated_as_poll_fed(self, make, platforms):
        # Its alerts may come in 250 and 141, which nothing shows pushing on 3.4+ (see M5).
        binary, _ = platforms
        coordinator = make(
            3.5, data={"138": False, "207": 2345}, api=FakeApi(device_error=aiohttp.ClientError("cloud down"))
        )
        alerts = self._alerts(binary, coordinator)
        self._refresh(coordinator)
        assert not any(alert.available for alert in alerts)


class TestPushedAlarmsFireWhateverTheClock:
    """A DPS 212 record the LAN pushes fires the sensors, even stamped long ago."""

    @staticmethod
    def _record(command, stamp=1.0):
        import base64
        import json

        payload = {"v": "4.0", "cmd": command, "alarm": True, "time": stamp}
        return base64.b64encode(json.dumps(payload).encode()).decode()

    def _sensors(self, binary, coordinator):
        return (
            binary.AventMotionDetected(coordinator, "cam"),
            binary.AventSoundDetected(coordinator, "cam"),
            binary.AventCryDetected(coordinator, "cam"),
        )

    def test_a_pushed_motion_record_fires_motion(self, make, platforms):
        binary, _ = platforms
        coordinator = make(3.4, data={"138": False})
        motion, sound, cry = self._sensors(binary, coordinator)
        coordinator._on_lan_dps_update({"212": self._record("ipc_motion")})
        assert (motion._motion_reported(), sound._sound_reported(), cry._cry_reported()) == (
            True, False, False,
        )

    def test_a_pushed_cry_record_fires_sound_and_crying(self, make, platforms):
        binary, _ = platforms
        coordinator = make(3.4, data={"138": False})
        motion, sound, cry = self._sensors(binary, coordinator)
        coordinator._on_lan_dps_update({"212": self._record("ipc_baby_cry")})
        assert (motion._motion_reported(), sound._sound_reported(), cry._cry_reported()) == (
            False, True, True,
        )

    def test_a_pushed_decibel_one_fires_sound(self, make, platforms):
        # Issue #59: an SCD860 pushes DPS 141 as "1" for each noise it hears,
        # where the SCD973 family pushes "decibel_upload".
        binary, _ = platforms
        coordinator = make(3.3, data={"138": False, "141": "1"})
        motion, sound, cry = self._sensors(binary, coordinator)
        coordinator._on_lan_dps_update({"141": "1"})
        assert (motion._motion_reported(), sound._sound_reported(), cry._cry_reported()) == (
            False, True, False,
        )

    def test_decibel_one_in_a_full_state_frame_fires_nothing(self, make, platforms):
        # The SCD860 keeps "1" in DPS 141 as state, so a frame that carries the
        # whole state (a baseline answer taken for a push) is not a noise.
        binary, _ = platforms
        coordinator = make(3.4, data={"138": False})
        _, sound, _ = self._sensors(binary, coordinator)
        frame = {str(key): 0 for key in range(200, 210)} | {"141": "1"}
        coordinator._on_lan_dps_update(frame)
        assert not sound._sound_reported()

    def test_a_push_without_141_does_not_refire_decibel_one(self, make, platforms):
        binary, _ = platforms
        coordinator = make(3.3, data={"138": False, "141": "1"})
        _, sound, _ = self._sensors(binary, coordinator)
        coordinator._on_lan_dps_update({"207": 1970})
        assert not sound._sound_reported()

    def test_the_same_record_in_a_baseline_fires_nothing(self, make, platforms):
        binary, _ = platforms
        coordinator = make(3.4, data={"138": False})
        sensors = self._sensors(binary, coordinator)
        coordinator._on_lan_dps_update({"212": self._record("ipc_baby_cry")}, True)
        motion, sound, cry = sensors
        assert not any((motion._motion_reported(), sound._sound_reported(), cry._cry_reported()))

    def test_a_push_without_212_does_not_refire_an_old_record(self, make, platforms):
        binary, _ = platforms
        coordinator = make(3.4, data={"138": False, "212": self._record("ipc_baby_cry")})
        _, sound, cry = self._sensors(binary, coordinator)
        coordinator._on_lan_dps_update({"207": 2400})
        assert not sound._sound_reported()
        assert not cry._cry_reported()

    @pytest.mark.parametrize(("command", "fires"), [
        ("ipc_motion", (True, False, False)),
        ("ipc_baby_cry", (False, True, True)),
    ])
    def test_a_record_the_poll_dropped_as_stale_does_not_fire_when_pushed(
        self, make, platforms, command, fires
    ):
        import time

        now = time.time()
        late = self._record(command, now - 3600)

        class LateAlarmApi(FakeApi):
            async def get_device(self, dev_id):
                return {"dps": {"138": False, "212": late}}

        binary, _ = platforms
        coordinator = make(None, data={"138": False}, api=LateAlarmApi())
        motion, sound, cry = self._sensors(binary, coordinator)

        def reported():
            return (motion._motion_reported(), sound._sound_reported(), cry._cry_reported())

        # The sensors acted on an earlier alarm.
        coordinator._on_lan_dps_update({"212": self._record(command, now - 7200)})
        assert reported() == fires
        # With the LAN session down, a poll brings a later alarm an hour late.
        coordinator.data = asyncio.run(coordinator._async_update_data())
        assert coordinator.data["212"] == late
        assert reported() == (False, False, False)
        # The session returns and hands that same record over as a push.
        coordinator._lan_client = FakeLan(3.4)
        coordinator._on_lan_dps_update({"212": late})
        assert reported() == (False, False, False)

    @pytest.mark.parametrize("cloud_age", [86_400, None])
    def test_a_query_answer_handed_over_as_a_push_is_judged_by_its_age(
        self, make, platforms, cloud_age
    ):
        """tinytuya took a SenseIQ push for the baseline; the full answer follows as a push."""
        import time

        now = time.time()
        cloud = {"138": False}
        if cloud_age is not None:
            cloud["212"] = self._record("ipc_baby_cry", now - cloud_age)
        binary, _ = platforms
        coordinator = make(3.4, data=cloud)
        motion, sound, cry = self._sensors(binary, coordinator)

        def reported():
            return (motion._motion_reported(), sound._sound_reported(), cry._cry_reported())

        # Home Assistant restarted: the sensors first see the cloud's state.
        assert reported() == (False, False, False)
        coordinator._on_lan_dps_update({"3": '{"r":"b","br":20}'}, True)
        assert reported() == (False, False, False)
        # The answer to the query: the whole state, 37 keys as an SCD973/26 sent,
        # with an alarm record an hour old.
        answer = {str(code): 0 for code in range(100, 136)}
        answer["212"] = self._record("ipc_baby_cry", now - 3600)
        assert len(answer) == 37
        coordinator._on_lan_dps_update(answer)
        assert reported() == (False, False, False)
        # A fresh record in such a frame still fires, as it would on a poll.
        answer["212"] = self._record("ipc_baby_cry", now - 5)
        coordinator._on_lan_dps_update(answer)
        assert reported() == (False, True, True)

    @pytest.mark.parametrize("pushed_again", [True, False])
    def test_a_record_from_a_clock_that_ran_ahead_fires_once(
        self, make, platforms, pushed_again
    ):
        import time

        now = time.time()
        ahead = self._record("ipc_baby_cry", now + 3600)
        binary, _ = platforms
        coordinator = make(3.4, data={"138": False})
        motion, sound, cry = self._sensors(binary, coordinator)

        def reported():
            return (motion._motion_reported(), sound._sound_reported(), cry._cry_reported())

        coordinator._on_lan_dps_update({"212": ahead})
        assert reported() == (False, True, True)
        # The clock is right again: a later alarm, stamped earlier, still fires.
        coordinator._on_lan_dps_update({"212": self._record("ipc_baby_cry", now)})
        assert reported() == (False, True, True)
        # The first record turns up again, pushed or in the polled state.
        if pushed_again:
            coordinator._on_lan_dps_update({"212": ahead})
        else:
            coordinator.data = {**coordinator.data, "212": ahead}
        assert reported() == (False, False, False)


class TestAMirrorCannotFailADeliveredCommand:
    """A command the LAN delivered stays delivered when the cloud cannot take its mirror."""

    def test_a_command_is_not_mirrored_while_the_cloud_poll_fails(self, make):
        coordinator = make(3.3, api=FakeApi(device_error=aiohttp.ClientError("cloud down")))
        asyncio.run(coordinator._async_update_data())
        asyncio.run(coordinator.set_dps({"138": True}))
        assert coordinator._lan_client.sent == [{"138": True}]
        assert coordinator.api.published == []

    @pytest.mark.parametrize(
        "error", [aiohttp.ClientConnectionError("cloud down"), TimeoutError(), ValueError("not JSON")]
    )
    def test_a_mirror_that_cannot_reach_the_cloud_leaves_the_command_delivered(self, make, error):
        class UnreachableApi(FakeApi):
            async def set_dps(self, dev_id, dps):
                raise error

        coordinator = make(3.3, api=UnreachableApi())
        assert asyncio.run(coordinator.set_dps({"138": True})) == {"success": True}
        assert coordinator._lan_client.sent == [{"138": True}]

    def test_a_timeout_names_itself_in_the_outage_warning(self, make, caplog):
        # str(TimeoutError()) is empty, which logged "failed ()".
        coordinator = make(3.3, api=FakeApi(device_error=TimeoutError()))
        asyncio.run(coordinator._async_update_data())
        warnings = [r.getMessage() for r in caplog.records if r.levelname == "WARNING"]
        assert len(warnings) == 1
        assert "failed (TimeoutError)" in warnings[0]


def _sleep_session(start: int, duration: int, stage: str) -> str:
    """DPS 4 as the monitor sends it: base64 of the hex of the session JSON."""
    import base64
    import json

    session = {"st": start, "sd": duration, "css": stage, "cssd": 0, "ssd": [{stage: duration}]}
    return base64.b64encode(json.dumps(session).encode().hex().encode()).decode()


IN_BED = '{"r":"b","br":27}'
MOVING = '{"r":"m","br":0}'
OUT_OF_BED = '{"r":"o","br":0}'


class TestSleepSessionWhileInBed:
    """The session outlasts the quiet stretches between DPS 4 updates.

    The monitor sends DPS 4 when the stage changes; in between only DPS 3 comes,
    every few seconds. The stage, the start and the duration went unknown five
    minutes after each change, while the baby slept on.
    """

    @pytest.fixture
    def clock(self, monkeypatch):
        import time

        now = [1_796_320_000.0]
        monkeypatch.setattr(time, "time", lambda: now[0])
        return now

    def _sensors(self, sensor, coordinator):
        return (
            sensor.AventSleepStageSensor(coordinator, "cam"),
            sensor.AventSleepStartSensor(coordinator, "cam"),
        )

    def test_a_night_with_long_stretches_in_one_stage(self, make, platforms, clock):
        _, sensor = platforms
        coordinator = make(3.4, data={})
        stage, since = self._sensors(sensor, coordinator)
        put_in_bed = int(clock[0])

        coordinator._on_lan_dps_update({"3": IN_BED, "4": _sleep_session(put_in_bed, 0, "i")})
        clock[0] += 1800
        coordinator._on_lan_dps_update({"3": IN_BED, "4": _sleep_session(put_in_bed, 1800, "d")})
        assert stage.native_value == "deep"

        # An hour of deep sleep: the status keeps coming, DPS 4 does not.
        for _ in range(60):
            clock[0] += 60
            coordinator._on_lan_dps_update({"3": MOVING if _ % 7 == 0 else IN_BED})
        assert stage.native_value == "deep"
        assert stage.extra_state_attributes["session_active"] is True
        assert since.native_value.timestamp() == put_in_bed

        # Taken out of bed: the session ends, as before.
        coordinator._on_lan_dps_update({"3": OUT_OF_BED})
        assert stage.native_value is None
        assert since.native_value is None

    def test_a_session_that_ended_before_the_baby_was_put_back_stays_ended(
        self, make, platforms, clock
    ):
        _, sensor = platforms
        coordinator = make(3.4, data={})
        stage, _ = self._sensors(sensor, coordinator)
        nap = int(clock[0])
        coordinator._on_lan_dps_update({"3": IN_BED, "4": _sleep_session(nap, 3600, "a")})
        clock[0] += 3600
        coordinator._on_lan_dps_update({"3": OUT_OF_BED})

        # Back in bed three hours later; the monitor has not sent the new session yet.
        clock[0] += 3 * 3600
        coordinator._on_lan_dps_update({"3": IN_BED})
        clock[0] += 400
        coordinator._on_lan_dps_update({"3": IN_BED})
        assert stage.native_value is None

    def test_a_stale_status_ends_the_stretch(self, make, clock):
        coordinator = make(3.4, data={})
        coordinator._on_lan_dps_update({"3": IN_BED})
        assert coordinator.baby_in_bed_since == clock[0]
        coordinator._senseiq_went_stale()
        assert coordinator._in_bed_since is None

    def test_an_unreadable_status_leaves_the_stretch_alone(self, make, clock):
        coordinator = make(3.4, data={})
        coordinator._on_lan_dps_update({"3": IN_BED})
        started = clock[0]
        clock[0] += 60
        coordinator._on_lan_dps_update({"3": "garbage"})
        assert coordinator.baby_in_bed_since == started

    def test_the_cloud_copy_does_not_cut_a_pushed_stretch_short(self, make, clock):
        class LaggingCloud(FakeApi):
            async def get_device(self, dev_id):
                return {"dps": {"3": OUT_OF_BED}}

        coordinator = make(3.3, data={"138": False}, api=LaggingCloud())
        coordinator._on_lan_dps_update({"3": IN_BED})
        started = clock[0]
        asyncio.run(coordinator._poll_cloud())
        assert coordinator.baby_in_bed_since == started

    def test_without_lan_pushes_the_cloud_status_is_followed(self, make, clock):
        class Cloud(FakeApi):
            status = IN_BED

            async def get_device(self, dev_id):
                return {"dps": {"3": self.status}}

        api = Cloud()
        coordinator = make(None, data={"138": False}, api=api)
        asyncio.run(coordinator._poll_cloud())
        assert coordinator.baby_in_bed_since == clock[0]
        api.status = OUT_OF_BED
        asyncio.run(coordinator._poll_cloud())
        assert coordinator.baby_in_bed_since is None
