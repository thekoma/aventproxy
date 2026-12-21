#!/usr/bin/env python3
"""Log in to a Philips Avent account and write the bridge config, without Home Assistant.

The bridge (``avent-webrtc-bridge addon --config <file>``) normally reads a JSON
file that the HA integration writes. This script runs the same login as the
integration's config flow (password, then the 6-digit code Tuya emails) with the
integration's own modules, and writes that file itself, so the bridge can run on
any Linux box next to Homebridge, Frigate, go2rtc or a plain RTSP client.

The password is read from the terminal, used for the login and never stored.
The written file holds a live session and is created owner-only (0600).

Run it again whenever the bridge log reports that the session was refused.
"""
from __future__ import annotations

import argparse
import asyncio
import getpass
import json
import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
# Next to a repo checkout the modules live in custom_components; a copied install
# can put the module directory next to this script instead.
for candidate in (os.path.join(HERE, "..", "custom_components", "philips_avent"), os.path.join(HERE, "philips_avent")):
    if os.path.isfile(os.path.join(candidate, "api.py")):
        sys.path.insert(0, os.path.abspath(candidate))
        break
else:
    sys.exit("Cannot find the philips_avent modules (api.py, const.py, payload.py, redact.py, region.py).")

import aiohttp  # noqa: E402
from api import PhilipsAventAPI, TuyaAPIError  # noqa: E402
from const import DEFAULT_BRIDGE_PORT, TUYA_APP_KEY, TUYA_PACKAGE_NAME, TUYA_SIGNING_KEY  # noqa: E402
from payload import build_bridge_config, write_bridge_config_file  # noqa: E402
from region import (  # noqa: E402
    api_host,
    api_url,
    api_url_for_host,
    hosts_from_domain,
    is_wrong_data_center,
    login_candidates,
)


async def request_code(api: PhilipsAventAPI, email: str, password: str) -> None:
    """First login attempt, expected to ask for MFA, then have Tuya email the code."""
    tok = await api.get_rsa_token(email)
    enc = PhilipsAventAPI.encrypt_password(password, tok["pbKey"])
    try:
        await api.login_password(email, enc, tok["token"], mfa_code="")
    except TuyaAPIError as e:
        if e.code != "MFA_NEED_SEND_CODE":
            raise
    tok = await api.get_rsa_token(email)
    enc = PhilipsAventAPI.encrypt_password(password, tok["pbKey"])
    await api.trigger_mfa(email, enc, tok["token"])


def previous_device_id(path: str) -> str | None:
    """Reuse the phone device id of an earlier login, as the integration does (issue #73)."""
    try:
        with open(path) as f:
            return json.load(f).get("device_id") or None
    except (OSError, ValueError):
        return None


async def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--country", default="", help="ISO country the Philips account was created in, e.g. DE")
    ap.add_argument("--out", default="philips_avent_bridge.json", help="bridge config to write")
    ap.add_argument("--port", type=int, default=DEFAULT_BRIDGE_PORT, help="RTSP port the bridge serves")
    ap.add_argument("--talkback", action="store_true", help="ask the camera for two-way audio (stops lullabies)")
    args = ap.parse_args()

    email = input("Philips account email: ").strip()
    password = getpass.getpass("Password (not shown): ")

    async with aiohttp.ClientSession() as session:
        api: PhilipsAventAPI | None = None
        host = ""
        first_error: TuyaAPIError | None = None
        for data_center, calling_code in login_candidates(args.country or None):
            candidate = PhilipsAventAPI(
                session,
                api_url=api_url(data_center),
                country_code=calling_code,
                device_id=previous_device_id(args.out),
            )
            try:
                await request_code(candidate, email, password)
            except TuyaAPIError as e:
                first_error = first_error or e
                if is_wrong_data_center(e.code):
                    continue
                sys.exit(f"Login failed: {e.code}")
            api, host = candidate, api_host(data_center)
            break
        if api is None:
            sys.exit(f"Login failed: {first_error.code if first_error else 'no data center accepted it'}")

        code = input("6-digit code from the email: ").strip()
        tok = await api.get_rsa_token(email)
        enc = PhilipsAventAPI.encrypt_password(password, tok["pbKey"])
        del password
        try:
            result = await api.login_password(email, enc, tok["token"], mfa_code=code)
        except TuyaAPIError as e:
            sys.exit(f"Code refused: {e.code}")
        api.sid = result["sid"]
        reported = hosts_from_domain(result.get("domain")).get("api_host")
        if reported:
            host = reported
            api.api_url = api_url_for_host(reported)

        cameras = await api.discover_cameras()
        if not cameras:
            sys.exit("Logged in, but the account has no camera.")

        config = build_bridge_config(
            signing_key=TUYA_SIGNING_KEY,
            sid=api.sid,
            ecode=result.get("ecode", ""),
            partner=result.get("partnerIdentity", ""),
            app_key=TUYA_APP_KEY,
            device_id=api.device_id,
            package_name=TUYA_PACKAGE_NAME,
            api_host=host,
            bridge_port=args.port,
            cameras=cameras,
            talkback=args.talkback,
            uid=result["uid"],
        )
        write_bridge_config_file(args.out, config)

    print(f"\nWrote {os.path.abspath(args.out)}")
    for cam in config["cameras"]:
        print(f"  {cam['camera_name']}: rtsp://localhost:{args.port}/<path shown in the bridge log>")


if __name__ == "__main__":
    asyncio.run(main())
