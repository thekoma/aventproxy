# Running the bridge without Home Assistant

The bridge only needs the config JSON that the integration normally writes. `avent_login.py` writes that file
itself, using the integration's own login code, so the bridge can serve RTSP on any Linux machine: next to
Homebridge, Frigate, go2rtc, or for VLC.

What you get is the video and audio stream. Sensors, night light, lullabies and alerts stay with the Home Assistant
integration.

Tested on a Raspberry Pi 3 Model B+ (Debian 13, arm64) with an SCD953, serving Homebridge through
`homebridge-camera-ffmpeg`.

## 1. Build the bridge

Any machine with Go can cross-compile it. For a 64-bit Raspberry Pi:

```bash
cd avent-webrtc-bridge
CGO_ENABLED=0 GOOS=linux GOARCH=arm64 go build -ldflags "-s -w" -o avent-webrtc-bridge .
```

Use `GOARCH=amd64` for a PC or `GOARCH=arm GOARM=7` for a 32-bit Pi OS. Building on a small Pi itself works too,
but is slow. Use a release tag rather than `main`.

## 2. Install

Copy to the target machine, for example into `/opt/aventproxy`:

- the `avent-webrtc-bridge` binary
- `standalone/avent_login.py`
- `custom_components/philips_avent/`, or at least its `api.py`, `const.py`, `payload.py`, `redact.py` and
  `region.py`, as a folder named `philips_avent` next to the script

The login needs Python 3.11+ with `aiohttp` and `pycryptodome`, for example in a venv:

```bash
python3 -m venv /opt/aventproxy/venv
/opt/aventproxy/venv/bin/pip install aiohttp pycryptodome
```

## 3. Log in

```bash
cd /opt/aventproxy
venv/bin/python avent_login.py --country DE --out philips_avent_bridge.json
```

It asks for the email and password of the Baby Monitor+ app account, then for the 6-digit code Tuya emails. The
password is not stored. `--country` is the country the account was created in; as in the integration, it picks the
Tuya data center (issues #44, #58). The file holds a live session and is written with mode 0600, so run the login as
the user the bridge runs as.

Run it again if the bridge log later shows the session being refused. A rerun keeps the same phone device id.

## 4. Test and run

```bash
./avent-webrtc-bridge addon --config philips_avent_bridge.json --bind localhost
```

The log prints one `rtsp://localhost:38554/<path>` line per camera. Check it with
`ffmpeg -rtsp_transport tcp -i rtsp://localhost:38554/<path> -frames:v 1 test.jpg`.

To start it at boot, adapt `aventproxy-bridge.service` (user and paths) and install it as shown in the file.
`--bind localhost` keeps the stream, which has no password, off the network; see
[Who can reach the RTSP stream](../README.md#who-can-reach-the-rtsp-stream).

## Homebridge

Install `@homebridge-plugins/homebridge-camera-ffmpeg` and add a platform block to `config.json`:

```json
{
  "platform": "Camera-ffmpeg",
  "cameras": [
    {
      "name": "Baby Monitor",
      "manufacturer": "Philips Avent",
      "videoConfig": {
        "source": "-rtsp_transport tcp -i rtsp://localhost:38554/<path>",
        "stillImageSource": "-rtsp_transport tcp -i rtsp://localhost:38554/<path> -frames:v 1",
        "maxStreams": 2,
        "maxWidth": 1920,
        "maxHeight": 1080,
        "maxFPS": 30,
        "vcodec": "copy",
        "audio": true
      }
    }
  ]
}
```

`vcodec: copy` passes the monitor's H.264 through unchanged, which a Raspberry Pi 3 needs: it cannot re-encode
1080p in real time. Audio is transcoded from PCMU to AAC-ELD, which is cheap. The camera is published as its own
accessory, so add it in the Home app with the setup code Homebridge logs.
