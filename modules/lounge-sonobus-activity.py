#!/usr/bin/env python3
"""Report whether the lounge SonoBus receiver is currently receiving audio.

The music agent cannot ask SonoBus directly whether a peer is sending audio, so
this service watches the firewall counters for the fixed SonoBus UDP port.  The
result is written as JSON for the agent to read.
"""

import json
import os
import subprocess
import time

PORT = int(os.environ.get("SONOBUS_PORT", "43210"))
ACTIVITY_FILE = os.environ.get(
    "SONOBUS_ACTIVITY_FILE", "/run/lounge-sonobus/activity.json"
)
IPTABLES = os.environ.get("IPTABLES", "iptables")
THRESHOLD = float(os.environ.get("SONOBUS_ACTIVITY_THRESHOLD", "4096"))
IDLE_TIMEOUT = float(os.environ.get("SONOBUS_ACTIVITY_IDLE", "5"))
INTERVAL = float(os.environ.get("SONOBUS_ACTIVITY_INTERVAL", "1"))


def read_counters():
    """Return (packets, bytes) for the firewall rule matching the audio port."""
    try:
        output = subprocess.check_output(
            [IPTABLES, "-w", "-vnxL", "INPUT"],
            text=True,
            stderr=subprocess.DEVNULL,
        )
    except (OSError, subprocess.CalledProcessError):
        return None

    # The module inserts a counter rule at the top of INPUT with this comment.
    # Fall back to a port match for older rulesets.
    needle = f"dpt:{PORT}"
    for line in output.splitlines():
        if "lounge-sonobus-activity" not in line and needle not in line:
            continue
        fields = line.split()
        if len(fields) < 2:
            continue
        try:
            return int(fields[0]), int(fields[1])
        except ValueError:
            continue
    return None


def write_activity(payload):
    temporary = ACTIVITY_FILE + ".tmp"
    with open(temporary, "w", encoding="utf-8") as handle:
        json.dump(payload, handle)
        handle.write("\n")
    os.replace(temporary, ACTIVITY_FILE)


def main():
    previous = read_counters()
    previous_time = time.monotonic()
    last_packet = None
    active = False

    while True:
        time.sleep(INTERVAL)
        now = time.monotonic()
        current = read_counters()
        elapsed = max(now - previous_time, 0.001)
        bytes_per_second = 0.0

        if current is not None and previous is not None:
            packet_delta = current[0] - previous[0]
            byte_delta = current[1] - previous[1]
            # A negative delta means the firewall counters were reset.
            if packet_delta >= 0 and byte_delta >= 0:
                bytes_per_second = byte_delta / elapsed
                if packet_delta > 0:
                    last_packet = time.time()

        previous = current
        previous_time = now

        if bytes_per_second >= THRESHOLD:
            active = True
        elif last_packet is not None and time.time() - last_packet > IDLE_TIMEOUT:
            active = False
        elif last_packet is None:
            active = False

        write_activity(
            {
                "active": active,
                "bytesPerSecond": round(bytes_per_second),
                "lastPacket": last_packet,
            }
        )


if __name__ == "__main__":
    main()
