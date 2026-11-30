#!/usr/bin/env python3
"""Read lounge presence lines from the ESP32 serial port and post them to the bot."""

import json
import os
import sys
import time
import urllib.error
import urllib.request

import serial

BOT_URL = os.environ["BOT_URL"]
DEVICE_ID = os.environ.get("DEVICE_ID", "esp32-lounge-light-1")
SERIAL_DEVICE = os.environ.get("SERIAL_DEVICE", "/dev/lounge-presence")
BAUD_RATE = int(os.environ.get("BAUD_RATE", "115200"))
TOKEN_FILE = os.environ.get("TOKEN_FILE")

PRESENT_LINE = "PRESENCE:PRESENT"
EMPTY_LINE = "PRESENCE:EMPTY"


def log(message: str) -> None:
    print(message, flush=True)


def read_token() -> str | None:
    if not TOKEN_FILE:
        return None
    try:
        with open(TOKEN_FILE, encoding="utf-8") as handle:
            token = handle.read().strip()
    except OSError as exc:
        log(f"could not read token file {TOKEN_FILE}: {exc}")
        return None
    if not token:
        log(f"token file {TOKEN_FILE} is empty")
        return None
    return token


def post_presence(present: bool, token: str | None) -> None:
    body = json.dumps({"deviceId": DEVICE_ID, "greenActive": present}).encode("utf-8")
    request = urllib.request.Request(BOT_URL, data=body, method="POST")
    request.add_header("Content-Type", "application/json")
    if token:
        request.add_header("Authorization", f"Bearer {token}")

    try:
        with urllib.request.urlopen(request, timeout=5) as response:
            if response.status >= 300:
                log(f"bot returned HTTP {response.status}")
    except urllib.error.HTTPError as exc:
        log(f"bot rejected update: HTTP {exc.code}")
    except (urllib.error.URLError, TimeoutError, OSError) as exc:
        log(f"bot request failed: {exc}")


def parse_line(line: str) -> bool | None:
    if line == PRESENT_LINE:
        return True
    if line == EMPTY_LINE:
        return False
    return None


def run() -> None:
    log(f"reading {SERIAL_DEVICE} at {BAUD_RATE} baud, posting to {BOT_URL}")
    token = read_token()

    while True:
        try:
            with serial.Serial(SERIAL_DEVICE, BAUD_RATE, timeout=1) as port:
                log(f"serial port {SERIAL_DEVICE} open")
                while True:
                    raw = port.readline()
                    if not raw:
                        continue
                    line = raw.decode("utf-8", errors="replace").strip()
                    present = parse_line(line)
                    if present is None:
                        if line:
                            log(f"ignoring serial line: {line!r}")
                        continue
                    log(f"presence: {'PRESENT' if present else 'EMPTY'}")
                    post_presence(present, token)
        except (serial.SerialException, OSError) as exc:
            log(f"serial error: {exc}; retrying in 5 seconds")
            time.sleep(5)


def main() -> None:
    try:
        run()
    except KeyboardInterrupt:
        return


if __name__ == "__main__":
    sys.exit(main())
