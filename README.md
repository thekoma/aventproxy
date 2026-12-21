# Philips Avent Baby Monitor — Home Assistant Integration

<p align="center">
  <img src="custom_components/philips_avent/brand/logo.png" alt="Philips AVENT" width="300">
</p>

[![License: MIT](https://img.shields.io/badge/License-MIT-yellow.svg)](LICENSE)
[![CI](https://github.com/thekoma/aventproxy/actions/workflows/ci.yml/badge.svg)](https://github.com/thekoma/aventproxy/actions/workflows/ci.yml)
[![HACS](https://img.shields.io/badge/HACS-Custom-41BDF5.svg)](https://github.com/hacs/integration)

Home Assistant integration for Philips Avent SCD973/SCD923 baby monitors, providing local streaming, temperature monitoring, night light control, lullaby playback, and motion/sound alerts.

## Features

| Feature | Entity Type | Description |
|---------|-------------|-------------|
| 📹 Live Video | Camera | 1080p H.264 stream via WebRTC→RTSP bridge, over your local network when possible |
| 🌡️ Temperature | Sensor | Room temperature from built-in sensor |
| 💡 Night Light | Switch + Number | On/off + brightness 1-100% |
| 🎵 Lullabies | Buttons + Number + Select | Play/pause/stop/next/prev + volume + track |
| 🎤 Custom Lullabies | Actions + Select | Upload your own audio file into the camera's two custom lullaby slots, and play it |
| 🏃 Detect motion | Switch (configuration) | The camera's motion detection on/off |
| 🔊 Detect sound | Switch (configuration) | The camera's sound detection on/off |
| 😢 Detect crying | Switch (configuration) | The camera's cry detection on/off (SenseIQ monitors) |
| 🎚️ Motion sensitivity, Sound sensitivity | Select (configuration) | Low, medium or high, once the monitor reports it |
| 🏃 Motion Detected | Binary Sensor | Fires when motion is detected (auto-clears after 30s) |
| 🔊 Sound Detected | Binary Sensor | Fires when sound is detected (auto-clears after 30s) |
| 🔒 Privacy Mode | Switch | Camera on/off |
| ⏳ Lullaby time left, Night light time left | Sensor | Time left on the monitor's timer, counted down in Home Assistant |
| 🛰️ Stream path | Sensor (diagnostic, off by default) | Which way the stream runs: `local`, `imm`, `webrtc` or `idle` |
| 🌡️ Temperature alert | Switch + Numbers (configuration) | On/off for both limits + the lower and upper limit, 0-40 °C, once the monitor reports them (the alarm is a Tuya cloud message, not an entity) |

The video travels over your local network whenever the bridge can reach the monitor directly. On monitors that allow it, the signalling that starts a stream stays local too, so no cloud call is needed. See [Local streaming](#local-streaming) below.

Monitors with SenseIQ also get sleep and presence entities. Among them are Baby Detected, Baby Moving, Breathing rate, Sleep stage (awake, light, deep, out of bed, settling), the sleep duration and a nightly summary.

Multiple monitors on one Tuya account are supported: the bridge serves each camera from the same port on a distinct RTSP path derived from the camera's display name.

## Supported devices

The integration is model-agnostic (it talks to the Tuya cloud API generically), so other Philips Avent monitors may work even if they are not listed here. Status below reflects what users have actually confirmed:

| Model | Status |
|-------|--------|
| SCD973 / SCD923 | ✅ Fully supported (primary development hardware) |
| SCD953/26 | ✅ Working, including motion and sound alerts (confirmed in 2026.8.0, [#42](https://github.com/thekoma/aventproxy/issues/42)) |
| SCD951 | ✅ Working, including motion and sound alerts (confirmed in 2026.8.0, [#61](https://github.com/thekoma/aventproxy/issues/61)) |
| SCD643/26 | ✅ Working |
| SCD971 | ✅ Working |
| SCD921 | ⚠️ Partial: video works but is intermittent; motion/sound detection and WiFi signal behave inconsistently ([#40](https://github.com/thekoma/aventproxy/issues/40)) |
| SCD860 | ❓ Requested; sound alerts are mapped since 2026.12.0-rc1, awaiting confirmation ([#59](https://github.com/thekoma/aventproxy/issues/59)) |

Motion and sound alerts do not travel the same way on every monitor. Some report them on DPS 250 and 141, such as an SCD973 on firmware 1.4.0. Others use a timestamped alarm record on DPS 212 instead: the SCD951, the SCD953, and the SCD973/26 in Leonard Pitzu's fork. The choice follows the firmware, not the model, so the integration reads both on every monitor. Both shapes are handled since 2026.8.0. If your monitor raises an alert the app notifies you about and Home Assistant stays quiet, the log now names the alert Tuya sent, which usually turns the fix into one line.

LAN streaming has been tried on an SCD973/26 (3.5 and 3.3), an SCD951 (3.4) and an SCD923 (3.3).

Got a model that isn't listed, or one that misbehaves? A [diagnostics dump](docs/reporting-issues.md) is the fastest way to get it mapped.

### Status light, pairing and reset

The Philips app (Baby Monitor+ 1.9.1) explains the baby unit's light and buttons in its help texts. They are repeated here because a LAN stream needs a monitor that has reached the internet since it booted (see [Local streaming](#local-streaming)), and the light shows whether it is connected now. These are the app's texts, not checked against a monitor here, and they may not fit every model; the SCD860 has its own instructions in the app.

| Light | Meaning |
|-------|---------|
| Solid white | Connected to the internet |
| Blinking white | Trying to connect to the internet |
| Solid green | Not connected to the internet, or privacy mode on |
| Solid blue | Privacy mode on |
| Solid orange | Powering up |
| Blinking orange | Firmware update in progress |

- **Pairing:** press and hold the NIGHTLIGHT and LULLABY buttons together for 3 seconds, until the nightlight pulses soft orange, then continue in the app.
- **Reset:** press and hold the ON/OFF button for 10 seconds and release when the light blinks green and orange. It stays orange for about 10 seconds while resetting; when it turns green, the unit is ready to be paired again. After pairing again, the integration picks up the new local key by itself (see [Local control and alerts](#local-control-and-alerts)).

## Installation

### Integration (HACS)

[![Open HACS repository](https://my.home-assistant.io/badges/hacs_repository.svg)](https://my.home-assistant.io/redirect/hacs_repository/?owner=thekoma&repository=aventproxy&category=integration)

Or manually:

1. Open HACS → Integrations → Three dots menu → Custom repositories
2. Add `https://github.com/thekoma/aventproxy` as category **Integration**
3. Install "Philips Avent Baby Monitor"
4. Restart Home Assistant

### Add-on (WebRTC Bridge)

[![Add add-on repository](https://my.home-assistant.io/badges/supervisor_add_addon_repository.svg)](https://my.home-assistant.io/redirect/supervisor_add_addon_repository/?repository_url=https%3A%2F%2Fgithub.com%2Fthekoma%2Faventproxy)

Or manually:

1. Settings → Add-ons → Add-on Store → Three dots → Repositories
2. Add `https://github.com/thekoma/aventproxy`
3. Install "Philips Avent WebRTC Bridge (Addon)"

**Three cards, one choice.** The store shows the bridge three times:

| Card | Install it when |
|------|-----------------|
| Philips Avent WebRTC Bridge (Addon) | You run a stable release of the integration |
| Philips Avent WebRTC Bridge Beta (Addon) | You run a beta or rc build of the integration |
| Philips Avent WebRTC Bridge Dev (Addon) | Someone asked you to test a specific fix off main. No release notes, no promises |

Keep both sides on the same version. The two halves talk over a config file whose contents grow with each release, so a stable bridge paired with an rc integration can miss a field it needs. As an example, bridges before 2026.7.0-rc2 do not read `api_host`, so an account outside Europe logs in and then fails to stream.

### Setup

[![Add integration](https://my.home-assistant.io/badges/config_flow_start.svg)](https://my.home-assistant.io/redirect/config_flow_start/?domain=philips_avent)

1. Go to Settings → Integrations → Add Integration → **Philips Avent Baby Monitor**
2. Enter your email and password (same as the Baby Monitor+ app), and check that the country matches the one your Avent account was created in (it is pre-filled from your Home Assistant country)
3. Check your email for the 6-digit verification code
4. Enter the code — done!

The integration discovers your cameras automatically and creates all entities. The bridge add-on starts streaming.

The country matters: a Philips/Tuya account lives in one regional server, and the session from one is not valid on another. Getting it wrong shows up as a login that fails right after you type the verification code.

### Audio and snapshots

Two-way audio is off by default. Asking the camera for it makes the monitor stop a playing lullaby and restart it from the beginning when you close the stream, so listening does not imply talking. If a client of yours really talks back through the RTSP stream, turn on **Two-way audio (talkback)** under Configure. Home Assistant 2026.11 can be that client: with talkback on, the camera tells it that it takes audio, and the camera dialog shows a microphone once the two-way audio preview is on under Settings → System → Labs (it needs HTTPS and a WebRTC stream). With `talkback_mode: on_demand`, the add-on's default, the monitor is asked for two-way audio only while someone talks, so the lullaby pauses only then (see the add-on's changelog). On some monitors a stream pauses a playing lullaby even with two-way audio off ([#72](https://github.com/thekoma/aventproxy/issues/72)). On an SCD973 the cause turned out to be the webrtc session itself: the monitor treats it as the app talking. The add-on's `cloud_transport: imm` option avoids it there (see [imm over cloud signalling](#imm-over-cloud-signalling-experimental)). The Dev card's `speaker_off` option, described in its changelog, did not help.

Each camera picture (a dashboard card, `camera.snapshot`) is pulled through the bridge, and each pull can start the monitor's stream (when none runs on the bridge) for about half a minute. To pull at most once every few minutes and reuse the last picture in between, set **Snapshot interval** under Configure (in minutes; 0, the default, pulls a new picture for every request). With an interval set, the picture comes from Home Assistant's stream while one runs.

**Two-way audio over the LAN** (`lan_talk` in the bridge config), also under Configure and off by default, lets a talk use the stream's own LAN or imm session, the way the Philips app talks, instead of opening a webrtc session through the cloud for each talk. It applies with **Two-way audio (talkback)** on and the add-on's `talkback_mode: on_demand`, its default; the bridge config gets the key only when both options are on. The bridge opens the monitor's speaker with the app's command on the running session and sends the audio there as 16 kHz PCM, or G.711 μ-law to a monitor that reports 8 kHz. A stream on webrtc, a session that cannot talk yet, and one a talk already failed on keep the webrtc session for the talk, as without the option. Tried on an SCD923 (protocol 3.3) and an SCD951 (3.4) with test tones sent straight over the LAN session, which were heard in the room on both, and on the SCD951 through the bridge with go2rtc sending a file to the backchannel; a talk from Home Assistant's own dialog has not been tried yet. Needs the bridge 2026.12.0 or later; an older bridge ignores it.

### Running the bridge outside Home Assistant

If you don't run the add-on but host the bridge yourself, in its own container or on another machine, tell the integration where to find it: **Settings → Integrations → Philips Avent → Configure → Bridge host**. It defaults to `localhost`, which is only correct when the bridge shares the network with Home Assistant. A wrong host makes the camera entity flap between `Unavailable` and `Idle`, because Home Assistant marks a camera unavailable while its stream cannot be opened.

Without Home Assistant at all, for example next to Homebridge, `standalone/avent_login.py` runs the integration's login and writes the bridge config itself. See [standalone/README.md](standalone/README.md).

Give that container the directory with `philips_avent_bridge.json` in it, as `docker-compose.yml` does with the whole `/config`, not the file alone. The integration replaces the file in one step (it writes a new one and renames it over the old), and a bind mount of a single file stays on the file that was there when the container started, so the bridge would keep reading the old credentials (thanks to Luuk Visser, [#110](https://github.com/thekoma/aventproxy/issues/110)).

#### Who can reach the RTSP stream

By default the bridge's RTSP server has no password. The add-on therefore listens on loopback only (`localhost`, i.e. 127.0.0.1 and ::1) by default: Home Assistant runs on the host network next to it and opens `rtsp://localhost:38554/<camera>`, so nothing else on your network can watch the nursery. If another machine must open the stream (VLC, Frigate, a separate go2rtc, or Home Assistant itself when the bridge runs elsewhere), set the add-on option **RTSP bind address** (`rtsp_bind_address`) to `0.0.0.0`, to one address, or to a comma-separated list, and restrict port 38554 on your network. Outside the add-on, pass `--bind` to `avent-webrtc-bridge addon` or set `RTSP_BIND_ADDRESS` for `avent-webrtc-bridge supervise`, which the image runs (see `docker-compose.yml`).

With the option **Password on the RTSP streams** under Configure (off by default; it needs the bridge 2026.12.0 or later, see below), the integration generates a password for the bridge's RTSP streams (`rtsp_password` in the bridge config, 32 random bytes, kept in the config entry's options while the option is on) and opens `rtsp://homeassistant:<password>@<host>:38554/<camera>`. Every RTSP request must then authenticate with Digest (Basic is refused, so the password never crosses the wire), and no stream starts before it has; a connection that sends three requests without valid credentials before its first valid one, or none within 10 seconds, is closed. The nonce belongs to the connection, so a request seen on one connection cannot open another. The bridge's `/status` then needs a second generated secret as a bearer token (`status_token`), because the status names each camera and shows when someone watches. The integration never logs the stream URL, and the secrets are left out of diagnostics. What the password protects is the bridge's port, not every copy of the stream:
- Home Assistant's own go2rtc, which serves WebRTC in the frontend, restreams a camera it has opened on `127.0.0.1:18554` without a password, for processes on the Home Assistant host.
- For a camera snapshot, Home Assistant's ffmpeg gets the stream URL on its command line, and haffmpeg logs that command line at debug level. go2rtc does the same with its ffmpeg when a camera has an orientation set in Home Assistant. Anyone who can list processes on the Home Assistant host, or read its debug log, can read the password then.

Two more things the option does not change:
- The password never crosses the wire, but the video does, in plain RTP, and so does the `/status` token; with a bind address other than localhost, keep port 38554 and the next one on a network you trust.
- Talkback's UDP return channel takes audio only from the IP address of the client's RTSP connection, not by password: anything that can send from that address (another process on the client's host, or a forged source address) still can. Home Assistant's go2rtc and ffmpeg use the TCP connection instead.

Turning the option off drops both secrets; turning it on again makes new ones. After turning it off, streams and `/status` answer with 401 until the add-on has picked up the new bridge config (it checks every 10 seconds, then restarts the bridge). An RTSP client of your own needs the user `homeassistant` and the password, which is in the bridge config file. A client with no or the wrong password shows up in the bridge's log as `RTSP: refused a client from <address>`.

The option needs the bridge 2026.12.0 or later; an older bridge ignores it and serves every client while the option says the streams have a password. So, with the option on, the integration checks the bridge a minute after it starts, and every half hour while the check fails: it sends one RTSP `OPTIONS` without credentials for the empty path, which starts no stream, and shows a repair issue when the answer is not a 401. The issue goes once the bridge asks for the password; reloading the integration clears it at once, and the check raises it again a minute later if it still applies. The bridge logs each check as a refused client from Home Assistant's address, so every start or reload of the integration leaves one such line; an older bridge logs it as `Invalid RTSP URL`.

### Automations

The integration exposes `binary_sensor.<camera>_sound_detected` and `binary_sensor.<camera>_motion_detected` that turn on for ~30 seconds when the monitor reports an event. They are the trigger points for any automation.

Note: detection must be enabled on the device side via the `🔊 Detect sound` / `🏃 Detect motion` switches — otherwise the monitor never sends the event. On a monitor whose LAN session has confirmed protocol 3.5 or newer, only one detector runs at a time (measured on an SCD973/26 at 3.5). Turning one switch on there turns the other off, and turning one off leaves the other alone. Below 3.5 the switches are independent: an SCD951 on 3.4 and an SCD923 on 3.3 ran both detectors at once ([#110](https://github.com/thekoma/aventproxy/issues/110)).

```yaml
# Mobile notification when sound is detected
automation:
  - alias: "Baby crying alert"
    trigger:
      - platform: state
        entity_id: binary_sensor.baby_monitor_sound_detected
        to: "on"
    action:
      - service: notify.mobile_app_my_phone
        data:
          title: "Sound detected in nursery"
          message: "Baby may be awake"

# Pop up the camera feed on a dashboard when motion is detected
  - alias: "Show baby cam on motion"
    trigger:
      - platform: state
        entity_id: binary_sensor.baby_monitor_motion_detected
        to: "on"
    action:
      - service: browser_mod.popup
        data:
          content:
            type: picture-entity
            entity: camera.baby_monitor
            camera_view: live
```

### Custom lullabies

The Philips app lets you record two lullabies of your own. `philips_avent.upload_lullaby` fills one of those slots from an audio file instead, in any format ffmpeg reads. Play it from the **Lullaby Recording** select, which lists the camera's recordings the way the app's recording tab does; pause and stop work through the lullaby buttons. The select is unavailable while the camera holds no recordings.

```yaml
action: philips_avent.upload_lullaby
data:
  device_id: <your monitor>        # pick it in the UI
  file: /media/lullabies/song.mp3  # must be readable by Home Assistant: /media works by default
  name: Mum singing                # optional, defaults to the file name
```

- The file is converted to what the app records: 16 kHz mono WAV, cut at 90 seconds. Pass `max_duration` for longer audio; the app never records more than 90 seconds, so longer recordings are untested.
- A camera holds two custom recordings. Free a slot with `philips_avent.delete_lullaby`, giving the recording's name as the Lullaby Recording select shows it, or its id.
- Both actions return the recording's id and name, for use in a script.

## How It Works

The integration uses the same Tuya Mobile SDK API as the official Philips Avent Baby Monitor+ app. Authentication uses the same password + MFA flow — your traffic is indistinguishable from the real app.

```
┌─────────────────────────────┐
│       Home Assistant         │
│                              │
│  ┌────────────────────────┐  │
│  │  Custom Integration    │  │   Tuya Cloud
│  │  (login, sensors,      │◄─┼──► a1.tuya**.com
│  │   lights, lullabies)   │  │   (API calls, your
│  │                        │  │    account's region)
│  └────────────────────────┘  │
│                              │
│  ┌────────────────────────┐  │
│  │  Bridge Add-on         │  │   Camera
│  │  (WebRTC → RTSP)       │◄─┼──► LAN, or WebRTC via Tuya
│  │  :38554                │  │   (1080p H.264)
│  └────────────────────────┘  │
│                              │
│  ┌────────────────────────┐  │
│  │  Camera Entities       │  │
│  │  rtsp://host:38554/N1  │  │
│  │  rtsp://host:38554/N2  │  │
│  │  ...                   │  │
│  └────────────────────────┘  │
└─────────────────────────────┘
```

### Local streaming

The video already travels over your local network whenever the bridge and the monitor can reach each other directly. ICE picks the monitor's LAN address, and a capture on an SCD973 showed every media packet coming straight from the monitor. What can go through the Tuya cloud is the *signalling*, the short exchange that starts a stream. The bridge log names each stream by it: `Streaming <camera> with cloud signalling` or `Streaming <camera> with LAN signalling`. LAN signalling, on the monitors that allow it (below), needs no cloud call, so a stream still starts when Tuya or your internet connection is down.

The bridge tries LAN signalling first, under these conditions:
- the stream is HD, and talkback is off or on demand;
- LAN streaming is on;
- the camera has a local key and a P2P password;
- the integration knows the camera's LAN address.

The monitor must speak Tuya LAN protocol 3.3, 3.4 (such as an SCD951) or 3.5. A 3.3 session proves no key, so the bridge first asks the monitor for its state and goes on only if the answer decrypts under the monitor's local key. The stream must deliver H.264, otherwise the first-frame check below sends it to the cloud. `/sd` streams, and talkback in its session-wide mode, always use cloud signalling. The monitor must also have reached the internet once since it booted, or it sends no media to a stream with LAN signalling.

If no H.264 video arrives within 4 seconds of a LAN attempt, the same start falls back to cloud signalling and that camera skips the LAN for 5 minutes. An HEVC monitor ends up here. A LAN stream that dies restarts on the cloud with the same 5-minute wait. Each further LAN failure in a row doubles the wait, up to an hour, so a monitor whose LAN never works is not probed every 5 minutes for good; a LAN stream that works ends the streak. If cloud signalling fails as well, the wait is cleared, so the next start tries the LAN again. Once the wait is over, a stream on the cloud checks the LAN in the background and moves its viewers back, with one short reconnect. RTSP clients see the same H.264 video and PCMU/8000 audio either way.

To see which way a camera streams, enable its **Stream path** sensor (a diagnostic entity, off by default): `local`, `imm`, `webrtc` or `idle`, with attributes for since when and the last time the bridge left the LAN, or did not try it, and why ("no video", "connection refused", "wrong key", "another device", "protocol unknown"). The bridge serves this as read-only JSON on `/status`, on the port after the RTSP port and on the same addresses, without keys, passwords or addresses (with **Password on the RTSP streams** on, only for the integration's token), and only while a Stream path sensor is enabled: enabling or disabling one rewrites the bridge config, which restarts the bridge once. Otherwise nothing listens on that port. With a second bridge (a second account), keep the RTSP ports at least two apart before enabling the sensor: `/status` takes the port after this bridge's RTSP port, and a bridge that cannot get its RTSP port does not start. Home Assistant polls it every 30 s while a sensor is enabled. Needs the bridge 2026.12.0 or later; with an older bridge the sensor stays unavailable.

The **LAN streaming** option in the integration options is on by default. Turn it off if a stream stopped working after an update, and open an issue with your monitor model and the bridge log. While it is off, the bridge config holds no local key or P2P password.

**Cloud fallback** (`cloud_fallback` in the bridge config), also under Configure, picks what a stream uses when it does not take the LAN path. `webrtc`, the default, is the webrtc session as before; the bridge config gets the key only for another value. `webrtc_lan` (**WebRTC over the LAN only**) keeps the webrtc session's media on your network as a rule rather than by luck. The bridge then ignores the STUN and TURN servers Tuya hands out, so it offers only its own LAN addresses and never allocates a relay, and it uses only the camera's host (and peer-reflexive) candidates on a private address (RFC 1918, link-local, IPv6 ULA `fc00::/7`): server-reflexive and relay candidates are dropped from the answer and from trickled candidates, and the ICE agent ignores connectivity checks from any public address. A UDP host candidate on a public IPv4 address or an mDNS name is kept on the camera's LAN address instead, when the integration knows it, and so is a server-reflexive one whose base is that address. The offer and answer still go through Tuya's MQTT broker, and webrtc cannot connect when the camera is on another network than the bridge. It applies to every webrtc session: the fallback from the LAN or imm, `/sd` streams, and a talk on demand. It does not change imm, which has its own candidate rules (below). Whether a stream tries imm before the webrtc session is the add-on's `cloud_transport` option, also below; with `none`, neither opens. Needs the bridge 2026.12.0 or later; an older bridge ignores it.

`none` (**None (LAN only)**) leaves the cloud out of streaming: a stream takes the LAN path or none, with no webrtc and no imm session. A camera that cannot stream over the LAN (the conditions above) and every `/sd` path answer 404. A start that fails, or a LAN stream that dies, closes its clients, and the LAN cool-down does not apply: the next start tries the LAN again, so a monitor whose LAN start never works is tried again on every request. There is no talkback, since it rides a cloud session: the options form refuses `none` with two-way audio on, and a bridge config that has both (an older or hand-written one) gets no talkback from the bridge either. The bridge then makes no contact with the cloud at all: no account check at start and no MQTT connection. The integration itself still uses Tuya's cloud API as with the other values: at every start for each camera's P2P password, and while it runs for the monitor's state (paused while a LAN session on protocol 3.4 or later pushes the monitor's alarms), its Wi-Fi signal at most every 5 minutes, a SenseIQ monitor's sleep summary, and a command the LAN session could not deliver. It does not change what the monitors themselves send to Tuya. The options form also refuses `none` with LAN streaming off. Like `webrtc_lan`, it needs the bridge named above; an older bridge ignores it and also keeps its MQTT connection.

#### Sound in Home Assistant's own player (AAC)

Home Assistant's own player (HLS) keeps only AAC or MP3 sound, and the monitors send G.711, so a card on HLS plays without sound. HLS is what a dashboard uses when WebRTC does not connect, for example when viewing through Home Assistant from outside the home without exposing the bridge or a TURN server. The option **Sound for Home Assistant's own player (AAC)**, off by default, adds `?audio=aac` to the camera's stream URL, and the bridge then offers that connection an AAC copy of the sound: a 16 kHz mono AAC-LC track before the G.711 one, made by one ffmpeg per stream while a client has that track set up. Other clients, such as Frigate, an NVR or go2rtc with the plain URL, get the stream as before. You can add `?audio=aac` to the URL in another player too. Needs the bridge 2026.12.0 or later; an older bridge ignores it. The add-on image carries a minimal static ffmpeg (about 3 MB) for it, built from the FFmpeg 7.1.2 release (source: https://ffmpeg.org/releases/ffmpeg-7.1.2.tar.gz) with LGPL parts only; it is under the LGPL 2.1 or later, whose text is in the image at `/usr/share/doc/ffmpeg/COPYING.LGPLv2.1`. Without ffmpeg the stream offers the same tracks as before.

#### imm over cloud signalling (experimental)

The add-on has a `cloud_transport` option for streams that do not take the LAN, such as every stream from a 3.3 monitor. `webrtc`, the default, is the cloud session the bridge has always used. With `imm`, the bridge first tries the Philips app's own transport (imm, AES/KCP) with cloud signalling: the offer and answer go through Tuya's broker and the media takes the LAN path's code. The offer goes to Tuya's media relay first. If the monitor does not answer within 3 seconds, the bridge also sends it the way the app does, on the monitor's own MQTT channel, over a separate connection. That connection is shared by your cameras, opened the first time a camera needs it, and stays open as long as a session uses it. It may help with a lullaby that pauses when you open the stream ([#72](https://github.com/thekoma/aventproxy/issues/72)), and with monitors that send no video over webrtc ([#59](https://github.com/thekoma/aventproxy/issues/59)). On an SCD973 on firmware 1.4.0 (protocol 3.3), the monitor answered through the media relay and the stream came up in under a second; a playing lullaby kept playing, where the webrtc session stopped it. Since then it has also run on an SCD951 and an SCD923, both asking for 1080p.

- The first version reaches the monitor on your local network only. If no H.264 video arrives, the same start falls back to the webrtc session, and that camera skips imm for 5 minutes. Nothing moves a running stream back to imm afterwards: with a viewer that never disconnects (Frigate, an always-on go2rtc), the camera stays on webrtc until that viewer reconnects. A start can take up to 16 seconds before it falls back, or 20 when a LAN attempt runs first. A stream that starts while privacy mode is on sends no video, so it uses the webrtc session, which still carries the sound, and that camera skips imm for the next 5 minutes.
- `/sd` streams, and talkback in its session-wide mode, always use webrtc. With `talkback_mode: on_demand` the stream keeps imm, and a talk opens a webrtc session of its own, or, with **Two-way audio over the LAN**, talks on the imm session itself (not tried on a monitor yet).
- The bridge fetches the local key and the P2P password it needs from the cloud, so it does not depend on the integration's **LAN streaming** option.
- The log says `Streaming <camera> with imm over cloud signalling`, and `Answer from <camera> via moto` or `via device channel` tells which route worked. Otherwise one warning names the step that failed, such as `no answer`, `ICE timeout` or `no SPS/IDR`, before `using webrtc cloud signalling`.

### Local control and alerts

The integration keeps its own LAN session with the monitor, separate from the bridge's streams, for pushed state and commands. What it does with that session depends on the protocol the session negotiates.

- **Protocol 3.3.** The cloud stays in the loop, as before. Pushes such as the temperature arrive locally. Commands go over the LAN and are repeated through the cloud. The cloud is still polled every 30 or 120 seconds, and motion and sound alerts arrive only through that poll.
- **Protocol 3.4 and newer.** The session reads the monitor's full state when it comes up, and it receives alarms as pushes in DPS 212. Once the monitor has ever reported an alarm in DPS 212, three things change while the session is up:
  - the cloud poll pauses;
  - commands the LAN delivered are not repeated through the cloud;
  - the cloud is only asked for the WiFi signal every 5 minutes and, on SenseIQ monitors, for the nightly summary every 15 minutes.

  The poll comes back within 30 seconds of the session dropping. A monitor that has never reported DPS 212 keeps the poll and the cloud copy of commands. The integration log says `Cloud poll for <camera> paused: its LAN session at protocol 3.5 pushes state and alarms`, and later `Cloud poll for <camera> resumed`.

The 3.4+ behaviour follows Leonard Pitzu's measurements on his SCD973/26 at protocol 3.5. It has since been measured on an SCD951 at 3.4, not yet on a 3.5 monitor here.

During a cloud outage, a LAN session that has proven its key keeps the entities available. On 3.3, a session proves its key with its first decrypted push. The integration logs one warning when the cloud fails, `Cloud for <camera> failed (…); its LAN session keeps it available until the cloud answers again`, and `Cloud for <camera> answers again` when it does. A session the cloud refuses (a login that expired) starts the reauthentication once and logs `Tuya session for <camera> is no longer valid (…)`, after the generic line when the cloud had already failed in another way; the LAN session keeps running meanwhile. On 3.3, alerts come only from the cloud poll, so Motion Detected, Sound Detected and Crying Detected read unavailable until the cloud answers. They cannot fire in the meantime, and showing them as unavailable makes that visible. The same goes for a 3.4+ monitor that has never reported DPS 212. Without a LAN session, every entity goes unavailable during an outage, as before.

If the monitor is paired again and gets a new local key, the next cloud poll picks it up. The LAN session reconnects with the new key and the bridge config is rewritten, with no Home Assistant restart.

## Camera Data Points

| DPS | Code | Description | Values |
|-----|------|-------------|--------|
| 138 | `bulb_switch` | Night light | on/off |
| 158 | `floodlight_lightness` | Brightness | 1–100 |
| 201 | `play_control` | Lullaby | play/pause/stop/next/prev |
| 202 | `play` | Lullaby track | `{"bizcode":"phi-no-bm","id":<id>}` |
| 249 | `voice_upgrade` | Recordings changed | `upgrade` |
| 207 | `sensor_temperature` | Temperature | °C × 100 |
| 209 | `play_volume` | Volume | 1–100 |
| 134 | `motion_switch` | Detect motion | on/off |
| 139 | `decibel_switch` | Detect sound | on/off |
| 106 / 140 | `motion_sensitivity` / `decibel_sensitivity` | Motion / sound sensitivity | `0` low, `1` medium, `2` high |
| 231 | `temp_max_switch` | Temperature alert, both limits | on/off |
| 233 / 234 | `temp_max_cvalue` / `temp_min_cvalue` | Temperature alert upper / lower limit | °C × 100, step 100 |
| 237 | `privacy_switch` | Privacy mode | 0/1 |

Full reference: [examples/DPS_REFERENCE.md](examples/DPS_REFERENCE.md)

## Technical Background

This integration was built through reverse engineering of the Tuya Mobile SDK API. The complete methodology is documented in [WHITEPAPER.md](WHITEPAPER.md), including:

- API signing algorithm (HMAC-SHA256 with composite key)
- Password + MFA login flow
- MQTT credential derivation for WebRTC signaling
- 10 documented failures and dead ends

## For Developers

### Adapting for other Tuya whitelabel cameras

The signing algorithm is generic to all Tuya Thing SDK apps. See [tools/apk-key-extractor/](tools/apk-key-extractor/) for automated key extraction from any APK.

### Running tests

```bash
python3 -m venv .venv && source .venv/bin/activate
pip install pytest pycryptodome aiohttp voluptuous homeassistant
PYTHONPATH=. pytest tests/test_philips_avent/ -v
```

### Running the bridge manually

```bash
cd avent-webrtc-bridge && go build -o avent-webrtc-bridge .
./avent-webrtc-bridge direct --help
```

## Reporting issues

Found a bug or an entity that behaves oddly? See [`docs/reporting-issues.md`](docs/reporting-issues.md). It's a parent-friendly, three-click walkthrough for downloading the diagnostics dump that lets us triage your device without asking for packet captures.

## Supporting the project

If the integration is useful to you and you would like to say thanks, you can sponsor it through [GitHub Sponsors](https://github.com/sponsors/thekoma). It is entirely optional: bug reports, tests on other models and pull requests help the project just as much.

## Acknowledgments

The WebRTC bridge (`avent-webrtc-bridge/`) is forked from [tuya-ipc-terminal](https://github.com/seydx/tuya-ipc-terminal) by seydx, which itself uses WebRTC and codec utilities from [go2rtc](https://github.com/AlexxIT/go2rtc) by AlexxIT. The bridge has since diverged significantly with Philips Avent-specific features including RTP timestamp rebasing, SPS/PPS injection, RTSP backchannel audio, and MQTT-based WebRTC signaling via the Tuya Mobile SDK.

Protocol research in `WHITEPAPER.md` sections 14 to 17, covering the WebRTC signaling frames, the native `libThingP2PSDK.so` analysis and the local-signaling path, was contributed by [@leonardpitzu](https://github.com/leonardpitzu) in [#51](https://github.com/thekoma/aventproxy/issues/51) from work on the sibling `aventlocal` project.

The local streaming path is a port of [Leonard Pitzu's work](https://github.com/leonardpitzu/aventproxy) ([#51](https://github.com/thekoma/aventproxy/issues/51)): he reverse-engineered the LAN protocol and wrote the first implementation. It is documented in `WHITEPAPER.md` section 20 and in his [PROTOCOL.md](https://github.com/leonardpitzu/aventproxy/blob/main/PROTOCOL.md).

## License

MIT — See [LICENSE](LICENSE)

## Disclaimer

This project is not affiliated with, endorsed by, or connected to Koninklijke Philips N.V., Tuya Inc., or any of their subsidiaries. "Philips" and "AVENT" are registered trademarks of Koninklijke Philips N.V. The Philips AVENT logo and branding are used solely for identification purposes to help users recognize which device this integration supports. All API access uses the owner's own credentials and the same protocol as the official app.
