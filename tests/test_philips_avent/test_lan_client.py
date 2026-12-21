"""TuyaLANClient against fake tinytuya devices: connecting, keep-alive, baseline and writes."""
from __future__ import annotations

import asyncio
from types import SimpleNamespace
from typing import ClassVar

import pytest

from .ha_stand_in import home_assistant_installed, load

pytestmark = pytest.mark.skipif(home_assistant_installed(), reason="uses a stand-in for Home Assistant")


class FakeHass:
    async def async_add_executor_job(self, func, *args):
        return func(*args)


class FakeDevice:
    """The parts of tinytuya.Device the client uses."""

    instances: ClassVar[list[FakeDevice]] = []
    write_results: ClassVar[list] = []

    def __init__(self, dev_id, ip, local_key, version=3.3):
        self.ip, self.version, self.local_key = ip, version, local_key
        self.closed = False
        self.written: list[tuple[str, object]] = []
        self.nowait: list[bool] = []
        self.heartbeat_result = None
        self.status_result = None
        self.status_calls = 0
        # tinytuya's defaults; an open socket stands in as any object.
        self.socket = object()
        self.socketRetryLimit = 5
        self.heartbeat_limits: list[int] = []
        FakeDevice.instances.append(self)

    def set_socketPersistent(self, value):
        pass

    def set_socketTimeout(self, value):
        pass

    def heartbeat(self, nowait=True):
        self.heartbeat_limits.append(self.socketRetryLimit)
        if isinstance(self.heartbeat_result, Exception):
            raise self.heartbeat_result
        return self.heartbeat_result

    def status(self):
        self.status_calls += 1
        return self.status_result

    def set_value(self, key, value, nowait=False):
        self.written.append((key, value))
        self.nowait.append(nowait)
        return FakeDevice.write_results.pop(0) if FakeDevice.write_results else None

    def receive(self):
        return None

    def close(self):
        self.closed = True


@pytest.fixture
def lan(monkeypatch):
    module = load(monkeypatch, "lan")
    FakeDevice.instances = []
    FakeDevice.write_results = []
    monkeypatch.setattr(module.tinytuya, "Device", FakeDevice, raising=False)
    return module


def make_client(lan, *, last_ip=None, last_protocol=""):
    published: list[tuple[dict, bool]] = []
    client = lan.TuyaLANClient(
        FakeHass(), "dev", "key", lambda dps, baseline=False: published.append((dps, baseline)),
        None, last_ip, last_protocol,
    )
    client.published = published
    return client


def script_connect(monkeypatch, client, *, accept, scan=("10.0.0.7", 3.5)):
    """Record connection attempts; `accept` decides which (ip, version) pairs work."""
    attempts, scans = [], []

    def try_direct(ip, version):
        attempts.append((ip, version))
        return FakeDevice("dev", ip, "key", version) if accept(ip, version) else None

    async def discover():
        scans.append(True)
        return scan

    monkeypatch.setattr(client, "_try_direct_connect", try_direct)
    monkeypatch.setattr(client, "_discover_device", discover)
    return attempts, scans


class TestFirstConnect:
    def test_a_keyed_seed_is_dialled_without_a_scan(self, lan, monkeypatch):
        client = make_client(lan, last_ip="10.0.0.7", last_protocol="3.5")
        attempts, scans = script_connect(monkeypatch, client, accept=lambda ip, v: v == 3.5)
        assert asyncio.run(client._connect())
        assert attempts == [("10.0.0.7", 3.5)]
        assert scans == []
        assert client.session_version == 3.5

    def test_a_stale_seed_falls_back_to_the_scan(self, lan, monkeypatch):
        client = make_client(lan, last_ip="10.0.0.99", last_protocol="3.5")
        attempts, scans = script_connect(monkeypatch, client, accept=lambda ip, v: ip == "10.0.0.7" and v == 3.5)
        assert asyncio.run(client._connect())
        # No bare 3.3 session with whatever answers at the old address.
        assert attempts == [("10.0.0.99", 3.5), ("10.0.0.7", 3.5)]
        assert scans == [True]

    def test_a_3_3_monitor_scans_first_as_before(self, lan, monkeypatch):
        client = make_client(lan, last_ip="10.0.0.7", last_protocol="3.3")
        attempts, scans = script_connect(monkeypatch, client, accept=lambda ip, v: True, scan=("10.0.0.7", 3.3))
        assert asyncio.run(client._connect())
        assert scans == [True]
        assert attempts == [("10.0.0.7", 3.3)]

    def test_a_3_3_fallback_does_not_pin_later_reconnects(self, lan, monkeypatch):
        client = make_client(lan)
        works = {"3.5": False}
        attempts, _ = script_connect(
            monkeypatch, client, accept=lambda ip, v: v == 3.3 or works["3.5"], scan=("10.0.0.7", 3.5)
        )
        assert asyncio.run(client._connect())
        assert client.session_version == 3.3
        client._disconnect()
        works["3.5"] = True
        attempts.clear()
        assert asyncio.run(client._connect())
        assert attempts[0] == ("10.0.0.7", 3.5)
        assert client.session_version == 3.5


class TestNotFound:
    def test_an_absent_camera_is_warned_once(self, lan, monkeypatch, caplog):
        client = make_client(lan)
        script_connect(monkeypatch, client, accept=lambda ip, v: False, scan=(None, None))
        with caplog.at_level("DEBUG"):
            for _ in range(3):
                assert not asyncio.run(client._connect())
        warnings = [r for r in caplog.records if r.levelname == "WARNING" and "not found on LAN" in r.getMessage()]
        assert len(warnings) == 1

    def test_finding_it_again_rearms_the_warning(self, lan, monkeypatch):
        client = make_client(lan)
        script_connect(monkeypatch, client, accept=lambda ip, v: True, scan=(None, None))
        assert not asyncio.run(client._connect())
        assert client._missing_reported
        monkeypatch.setattr(client, "_discover_device", lambda: _found("10.0.0.7"))
        assert asyncio.run(client._connect())
        assert not client._missing_reported


async def _found(ip):
    return ip, 3.5


class TestNoDowngradeAfterAKeyedSession:
    """A monitor that had a keyed session is never offered a bare 3.3 session again."""

    def test_a_reconnect_after_a_keyed_session(self, lan, monkeypatch):
        client = make_client(lan)
        works = {"3.4": True}
        attempts, _ = script_connect(
            monkeypatch, client, accept=lambda ip, v: v == 3.3 or (v == 3.4 and works["3.4"]), scan=("10.0.0.7", 3.4)
        )
        assert asyncio.run(client._connect())
        assert client.session_version == 3.4
        client._disconnect()
        works["3.4"] = False
        attempts.clear()
        assert not asyncio.run(client._connect())
        assert ("10.0.0.7", 3.3) not in attempts

    def test_a_reload_with_a_keyed_seed(self, lan, monkeypatch):
        # A fresh client after a restart or reload knows the keyed session only
        # from the pair it was seeded with.
        client = make_client(lan, last_ip="10.0.0.7", last_protocol="3.4")
        attempts, scans = script_connect(
            monkeypatch, client, accept=lambda ip, v: v == 3.3, scan=("10.0.0.7", 3.4)
        )
        assert not asyncio.run(client._connect())
        assert scans == [True]
        assert ("10.0.0.7", 3.3) not in attempts


class TestKeepAlive:
    def test_a_push_read_by_the_keep_alive_is_returned(self, lan):
        client = make_client(lan)
        client._device = FakeDevice("dev", "10.0.0.7", "key")
        client._device.heartbeat_result = {"dps": {"212": "record"}}
        assert client._send_heartbeat() == (True, {"212": "record"})

    def test_an_unanswered_keep_alive_is_a_failure(self, lan):
        client = make_client(lan)
        client._device = FakeDevice("dev", "10.0.0.7", "key")
        client._device.heartbeat_result = {"Error": "Timeout Waiting for Device", "Err": "902"}
        assert client._send_heartbeat() == (False, None)

    def test_a_dead_socket_is_reported(self, lan):
        client = make_client(lan)
        client._device = FakeDevice("dev", "10.0.0.7", "key")
        client._device.heartbeat_result = {"Error": "Network Error", "Err": "905"}
        assert client._send_heartbeat() == (False, None)

    def test_the_keep_alive_goes_out_once(self, lan):
        # tinytuya re-sends after every socket timeout, up to socketRetryLimit
        # times on a new socket: a silent monitor took 30 s to notice.
        client = make_client(lan)
        device = client._device = FakeDevice("dev", "10.0.0.7", "key")
        client._send_heartbeat()
        assert device.heartbeat_limits == [0]
        assert device.socketRetryLimit == 5

    def test_the_limit_comes_back_after_a_failure(self, lan):
        client = make_client(lan)
        device = client._device = FakeDevice("dev", "10.0.0.7", "key")
        device.heartbeat_result = OSError("reset")
        assert client._send_heartbeat() == (False, None)
        assert device.heartbeat_limits == [0]
        assert device.socketRetryLimit == 5

    def test_without_a_socket_tinytuya_may_still_open_one(self, lan):
        # At a limit of 0 tinytuya's _get_socket makes no connect attempt.
        client = make_client(lan)
        device = client._device = FakeDevice("dev", "10.0.0.7", "key")
        device.socket = None
        client._send_heartbeat()
        assert device.heartbeat_limits == [5]


class TestBaseline:
    def test_the_answer_is_published_as_a_baseline(self, lan):
        client = make_client(lan)
        client._device = FakeDevice("dev", "10.0.0.7", "key", 3.5)
        client._device.status_result = {"dps": {"207": 2570}}
        asyncio.run(client._load_baseline())
        assert client.published == [({"207": 2570}, True)]

    def test_no_answer_publishes_nothing(self, lan):
        client = make_client(lan)
        client._device = FakeDevice("dev", "10.0.0.7", "key", 3.5)
        client._device.status_result = {"Error": "Timeout Waiting for Device", "Err": "902"}
        asyncio.run(client._load_baseline())
        assert client.published == []


class TestWrites:
    def _connected(self, lan, version=3.5):
        client = make_client(lan)
        client._ip, client._version = "10.0.0.7", version
        return client

    def test_values_go_out_one_by_one_in_order(self, lan):
        client = self._connected(lan)
        assert asyncio.run(client.set_dps({"139": False, "134": True})) == {"success": True}
        assert FakeDevice.instances[-1].written == [("139", False), ("134", True)]
        assert FakeDevice.instances[-1].version == 3.5

    def test_a_write_that_never_left_reports_failure(self, lan):
        client = self._connected(lan)
        FakeDevice.write_results = [{"Error": "Network Error: Device Unreachable", "Err": "905"}]
        assert asyncio.run(client.set_dps({"138": True})) is None

    def test_a_late_reply_never_repeats_a_step(self, lan):
        client = self._connected(lan, 3.3)
        FakeDevice.write_results = [{"Error": "Timeout Waiting for Device", "Err": "902"}]
        assert asyncio.run(client.set_dps({"201": "next"}, repeatable=False)) == {"success": True}

    def test_a_step_is_sent_once_without_waiting_for_the_reply(self, lan):
        # tinytuya re-sends the frame each time the reply is slower than the socket
        # timeout, up to its retry limit, so a slow ack used to take Next twice or
        # more (#91). Without waiting, the frame goes out exactly once.
        client = self._connected(lan, 3.3)
        assert asyncio.run(client.set_dps({"201": "next"}, repeatable=False)) == {"success": True}
        assert FakeDevice.instances[-1].nowait == [True]

    def test_a_step_that_never_left_still_goes_to_the_cloud(self, lan):
        client = self._connected(lan, 3.3)
        FakeDevice.write_results = [{"Error": "Network Error: Device Unreachable", "Err": "905"}]
        assert asyncio.run(client.set_dps({"201": "next"}, repeatable=False)) is None

    def test_an_absolute_value_still_waits_for_the_reply(self, lan):
        client = self._connected(lan, 3.3)
        asyncio.run(client.set_dps({"138": True}))
        assert FakeDevice.instances[-1].nowait == [False]

    def test_a_late_reply_sends_an_absolute_value_again(self, lan):
        client = self._connected(lan, 3.5)
        FakeDevice.write_results = [{"Error": "Timeout Waiting for Device", "Err": "902"}]
        assert asyncio.run(client.set_dps({"138": True})) is None


class TestRotatedKey:
    def test_commands_use_the_new_key(self, lan):
        client = make_client(lan)
        client._ip, client._version = "10.0.0.7", 3.3
        client.set_local_key("fake-new-key")
        asyncio.run(client.set_dps({"138": True}))
        assert FakeDevice.instances[-1].local_key == "fake-new-key"

    def test_a_session_opened_with_the_old_key_is_dropped_once(self, lan):
        client = make_client(lan)
        old = client._device = FakeDevice("dev", "10.0.0.7", "key")
        client.connected = True
        client.set_local_key("fake-new-key")
        client._drop_session_if_rekeyed()
        assert old.closed
        assert client._device is None
        assert not client.connected
        assert client._local_key == "fake-new-key"
        fresh = client._device = FakeDevice("dev", "10.0.0.7", "fake-new-key")
        client._drop_session_if_rekeyed()
        assert client._device is fresh

    def test_without_a_session_nothing_is_dropped(self, lan):
        client = make_client(lan)
        client.set_local_key("fake-new-key")
        client._drop_session_if_rekeyed()
        assert client._device is None


class TestSessionUp:
    def test_the_coordinator_hears_when_a_session_comes_up(self, lan, monkeypatch):
        announced = []
        client = lan.TuyaLANClient(
            FakeHass(), "dev", "key", lambda dps, baseline=False: None,
            on_session_up=lambda: (announced.append(True), client._stop_event.set()),
        )

        async def connect():
            client._device = FakeDevice("dev", "10.0.0.7", "key")
            client.connected = True
            return True

        monkeypatch.setattr(client, "_connect", connect)
        asyncio.run(client._run())
        assert announced == [True]

    def test_no_callback_is_fine(self, lan):
        make_client(lan)._announce_session()


class TestListenerRestarts:
    """An unexpected error in the listener reconnects instead of ending the session for good."""

    def test_an_unexpected_error_is_logged_and_the_listener_comes_back(self, lan, monkeypatch, caplog):
        client = make_client(lan)
        connects, pauses = [], []

        async def connect():
            connects.append(True)
            if len(connects) == 1:
                # Fails with a half-open session, which the restart must close.
                client._device = FakeDevice("dev", "10.0.0.7", "key")
                client.connected = True
                raise RuntimeError("boom")
            client._device = FakeDevice("dev", "10.0.0.7", "key")
            client.connected = True
            client._stop_event.set()
            return True

        async def pause(seconds):
            pauses.append(seconds)

        monkeypatch.setattr(client, "_connect", connect)
        monkeypatch.setattr(client, "_interruptible_sleep", pause)
        asyncio.run(client._run())
        assert len(connects) == 2
        assert pauses == [lan.reconnect_delay(2)]
        assert pauses[0] > 0
        assert FakeDevice.instances[0].closed
        assert "LAN listener of dev failed; reconnecting" in caplog.text

    @staticmethod
    def _failing(client, monkeypatch, times, clock=None, run_for=0.0):
        """Every connect raises, `times` times; each one `run_for` s (or the list's n-th) after the listener started."""
        connects, pauses = [], []

        async def connect():
            connects.append(True)
            if clock is not None:
                clock[0] += run_for[len(connects) - 1] if isinstance(run_for, list) else run_for
            if len(connects) <= times:
                raise RuntimeError("boom")
            client._stop_event.set()
            return False

        async def pause(seconds):
            pauses.append(seconds)

        monkeypatch.setattr(client, "_connect", connect)
        monkeypatch.setattr(client, "_interruptible_sleep", pause)
        return pauses

    def test_an_error_that_comes_back_is_logged_in_full_once(self, lan, monkeypatch, caplog):
        caplog.set_level("DEBUG")
        client = make_client(lan)
        pauses = self._failing(client, monkeypatch, 6)
        asyncio.run(client._run())
        failed = [r for r in caplog.records if "LAN listener of dev failed" in r.getMessage()]
        assert [r.levelname for r in failed] == ["ERROR", "WARNING", "WARNING", "DEBUG", "DEBUG", "DEBUG"]
        assert [r.exc_info is not None for r in failed] == [True] + [False] * 5
        assert "RuntimeError: boom" in failed[1].getMessage()
        # The pause grows as for failed connects, up to the cap.
        assert pauses[:6] == [lan.reconnect_delay(n) for n in range(2, 8)]
        assert pauses[:6] == [15.0, 30.0, 60.0, 60.0, 60.0, 60.0]

    def test_a_listener_that_ran_steadily_starts_the_count_again(self, lan, monkeypatch, caplog):
        clock = [1000.0]
        monkeypatch.setattr(lan, "time", SimpleNamespace(monotonic=lambda: clock[0]))
        client = make_client(lan)
        pauses = self._failing(client, monkeypatch, 3, clock=clock, run_for=lan.LISTENER_STEADY)
        asyncio.run(client._run())
        failed = [r for r in caplog.records if "LAN listener of dev failed" in r.getMessage()]
        assert [r.exc_info is not None for r in failed] == [True, True, True]
        assert pauses[:3] == [15.0, 15.0, 15.0]

    def test_short_failures_after_a_long_run_count_up_again(self, lan, monkeypatch, caplog):
        # Each run's own length counts, not the time since the first start.
        caplog.set_level("DEBUG")
        clock = [1000.0]
        monkeypatch.setattr(lan, "time", SimpleNamespace(monotonic=lambda: clock[0]))
        client = make_client(lan)
        pauses = self._failing(client, monkeypatch, 4, clock=clock, run_for=[lan.LISTENER_STEADY, 1.0, 1.0, 1.0, 0.0])
        asyncio.run(client._run())
        failed = [r for r in caplog.records if "LAN listener of dev failed" in r.getMessage()]
        assert [r.exc_info is not None for r in failed] == [True, False, False, False]
        assert pauses[:4] == [15.0, 30.0, 60.0, 60.0]

    def test_a_cancel_still_ends_it(self, lan, monkeypatch):
        client = make_client(lan)

        async def connect():
            raise asyncio.CancelledError

        monkeypatch.setattr(client, "_connect", connect)
        with pytest.raises(asyncio.CancelledError):
            asyncio.run(client._run())


class TestProven:
    """Below 3.4 a connect is bare TCP; a decrypted frame proves the key (review M7)."""

    def _run_once(self, lan, monkeypatch, version, frames):
        seen = []
        client = lan.TuyaLANClient(FakeHass(), "dev", "key", lambda dps, baseline=False: seen.append(client.proven))
        device = FakeDevice("dev", "10.0.0.7", "key", version)
        queue = list(frames)

        def receive():
            if not queue:
                client._stop_event.set()
                return None
            return queue.pop(0)

        device.receive = receive

        async def connect():
            client._device, client.connected, client._version = device, True, version
            return True

        monkeypatch.setattr(client, "_connect", connect)
        asyncio.run(client._run())
        return client, seen

    def test_a_3_3_connect_proves_nothing_until_a_frame_decrypts(self, lan, monkeypatch):
        client, _ = self._run_once(lan, monkeypatch, 3.3, [{"Error": "Unexpected Payload", "Err": "904"}])
        assert client.connected and not client.proven

    def test_a_decrypted_push_proves_a_3_3_session_before_it_is_published(self, lan, monkeypatch):
        client, seen = self._run_once(lan, monkeypatch, 3.3, [{"dps": {"207": 2500}}])
        assert seen == [True]
        assert client.proven

    def test_a_keyed_handshake_is_proof_enough(self, lan, monkeypatch):
        client, _ = self._run_once(lan, monkeypatch, 3.5, [])
        assert client.proven

    def test_a_dropped_session_has_to_prove_itself_again(self, lan):
        client = make_client(lan)
        client._device, client.connected, client._version, client._exchanged = (
            FakeDevice("dev", "10.0.0.7", "key"), True, 3.3, True,
        )
        assert client.proven
        client._disconnect()
        client.connected, client._version = True, 3.3
        assert not client.proven


class TestBaselineOnlyOnAKeyedSession:
    """The 3.3 invariant at run level: DP_QUERY goes out once on 3.5 and never on 3.3."""

    @pytest.mark.parametrize(("version", "queries"), [(3.3, 0), (3.5, 1)])
    def test_dp_query_only_on_a_keyed_session(self, lan, monkeypatch, version, queries):
        published = []
        client = lan.TuyaLANClient(FakeHass(), "dev", "key", lambda dps, baseline=False: published.append((dps, baseline)))
        device = FakeDevice("dev", "10.0.0.7", "key", version)
        device.status_result = {"dps": {"207": 2500}}
        turns = [0]

        async def connect():
            client._device, client.connected, client._version = device, True, version
            return True

        def receive():
            turns[0] += 1
            if turns[0] >= 3:
                client._stop_event.set()
            return None

        device.receive = receive
        monkeypatch.setattr(client, "_connect", connect)
        asyncio.run(client._run())
        assert device.status_calls == queries
        assert published == ([({"207": 2500}, True)] if queries else [])


class SessionDevice(FakeDevice):
    """The listener's held session: writes land on its socket, without tinytuya's retries."""

    def __init__(self, *args, events=None, **kwargs):
        super().__init__(*args, **kwargs)
        self.frames: list[tuple[str, object]] = []
        self.events = events if events is not None else []
        self.echo = None  # set to (key, value) -> None to answer like the monitor
        self.fail_sends = False
        self.send_attempts = 0
        self.socket = self

    def generate_payload(self, command, data):
        return command, data

    def _encode_message(self, payload):
        return payload

    def sendall(self, frame):
        self.send_attempts += 1
        if self.fail_sends:
            raise OSError("broken pipe")
        _command, data = frame
        ((key, value),) = data.items()
        self.frames.append((key, value))
        self.events.append(("send", key))
        if self.echo:
            self.echo(key, value)


class TestWritesOnTheHeldSession:
    """From 3.4 up a command goes over the listener's session, not a second one (#189)."""

    @pytest.fixture(autouse=True)
    def _control(self, lan, monkeypatch):
        monkeypatch.setattr(lan.tinytuya, "CONTROL", 7, raising=False)
        monkeypatch.setattr(lan, "SESSION_WRITE_CONFIRM_SECONDS", 0.05)

    def _session(self, lan, version=3.5):
        client = make_client(lan)
        client._ip, client._version = "10.0.0.7", version
        client._device = SessionDevice("dev", "10.0.0.7", "key", version)
        client.connected = True
        client._exchanged = True
        return client

    @staticmethod
    def _echo(client):
        def echo(key, value):
            client._device.events.append(("push", key))
            client._publish({key: value})
        return echo

    @staticmethod
    def _short_lived():
        return [d for d in FakeDevice.instances if not isinstance(d, SessionDevice)]

    def test_a_monitor_refusing_a_second_session_still_gets_the_command(self, lan):
        # The #189 monitor answers 914 on a second keyed socket; its own session works.
        client = self._session(lan)
        client._device.echo = self._echo(client)
        FakeDevice.write_results = [{"Error": "Check device key or version", "Err": "914"}]
        assert asyncio.run(client.set_dps({"138": True})) == {"success": True}
        assert client._device.frames == [("138", True)]
        assert self._short_lived() == []

    def test_values_wait_for_each_report_in_order(self, lan):
        # The partner switch must land before the one turned on (alert_selection).
        client = self._session(lan)
        client._device.echo = self._echo(client)
        assert asyncio.run(client.set_dps({"134": False, "139": True})) == {"success": True}
        assert client._device.events == [("send", "134"), ("push", "134"), ("send", "139"), ("push", "139")]

    def test_a_track_pick_is_confirmed_by_the_key_the_monitor_reports_it_under(self, lan):
        # The monitor answers a write of 202 in DPS 248 (select.py, `optimistic`).
        client = self._session(lan)

        def echo(key, value):
            client._publish({"248": "track"} if key == "202" else {key: value})

        client._device.echo = echo
        result = asyncio.run(client.set_dps({"202": "pick", "201": "play"}, confirm_keys=("248",)))
        assert result == {"success": True}
        assert client._device.frames == [("202", "pick"), ("201", "play")]
        assert self._short_lived() == []

    def test_an_unreported_value_goes_the_old_way_and_the_session_stops_trying(self, lan):
        client = self._session(lan)
        assert asyncio.run(client.set_dps({"138": True})) == {"success": True}
        assert client._device.frames == [("138", True)]
        assert self._short_lived()[-1].written == [("138", True)]
        # The rest of this session's commands skip the wait.
        asyncio.run(client.set_dps({"158": 50}))
        assert client._device.frames == [("138", True)]
        assert self._short_lived()[-1].written == [("158", 50)]

    def test_a_baseline_does_not_confirm_a_write(self, lan):
        client = self._session(lan)
        client._device.echo = lambda key, value: client._publish({key: value}, baseline=True)
        asyncio.run(client.set_dps({"138": True}))
        assert client._device.frames == [("138", True)]
        assert self._short_lived()[-1].written == [("138", True)]

    def test_a_step_goes_on_the_session_only_once_it_confirmed_a_write(self, lan):
        client = self._session(lan)
        asyncio.run(client.set_dps({"201": "next"}, repeatable=False))
        assert client._device.frames == []
        assert self._short_lived()[-1].nowait == [True]
        client._device.echo = self._echo(client)
        asyncio.run(client.set_dps({"138": True}))
        client._device.echo = None
        before = len(FakeDevice.instances)
        assert asyncio.run(client.set_dps({"201": "next"}, repeatable=False)) == {"success": True}
        assert client._device.frames == [("138", True), ("201", "next")]
        assert len(FakeDevice.instances) == before

    def test_a_write_the_socket_refuses_goes_the_old_way_and_keeps_the_session(self, lan):
        client = self._session(lan)
        session = client._device
        session.fail_sends = True
        assert asyncio.run(client.set_dps({"138": True})) == {"success": True}
        assert session.send_attempts == 1 and session.frames == []
        assert self._short_lived()[-1].written == [("138", True)]
        assert client._device is session and not session.closed

    def test_only_a_keyed_session_carries_commands(self, lan):
        # A 3.3 monitor takes the short socket (Andrea's SCD973), so it keeps it.
        for version, on_session in ((3.5, [("138", True)]), (3.3, [])):
            FakeDevice.instances = []
            client = self._session(lan, version)
            client._device.echo = self._echo(client)
            asyncio.run(client.set_dps({"138": True}))
            assert client._device.frames == on_session, version
            assert len(self._short_lived()) == (0 if on_session else 1), version

    def test_the_keep_alive_never_shares_the_socket_with_a_write(self, lan):
        import threading

        client = self._session(lan)
        done = threading.Event()
        with client._write_lock:
            worker = threading.Thread(target=lambda: (client._send_heartbeat(), done.set()))
            worker.start()
            assert not done.wait(0.05)
        worker.join(1)
        assert done.is_set()
