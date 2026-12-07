#!/usr/bin/env python3
"""HTTP control API for the IEEE TAMU officer lounge music player."""

import hmac
import json
import os
import socket
import threading
import time
import urllib.parse
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

MPV_SOCKET = os.environ.get("MPV_SOCKET", "/run/lounge-music/mpv.sock")
BIND_ADDRESS = os.environ.get("BIND_ADDRESS", "0.0.0.0")
PORT = int(os.environ.get("PORT", "8787"))
TOKEN_FILE = os.environ.get("TOKEN_FILE", "")
MAX_QUEUE_LENGTH = int(os.environ.get("MAX_QUEUE_LENGTH", "25"))
MAX_VOLUME = int(os.environ.get("MAX_VOLUME", "100"))
DEFAULT_ALLOWED_HOSTS = ",".join(
    [
        "youtube.com",
        "youtu.be",
        "youtube-nocookie.com",
        "soundcloud.com",
        "bandcamp.com",
    ]
)
ALLOWED_HOSTS = [
    host.strip().lower().rstrip(".")
    for host in os.environ.get("ALLOWED_HOSTS", DEFAULT_ALLOWED_HOSTS).split(",")
    if host.strip()
]
MAX_INPUT_LENGTH = 2048
MAX_BODY_BYTES = 65536
SONOBUS_ACTIVITY_FILE = os.environ.get("SONOBUS_ACTIVITY_FILE", "")
SONOBUS_PAUSE_ON_ACTIVE = os.environ.get("SONOBUS_PAUSE_ON_ACTIVE", "0") == "1"
SONOBUS_RESUME_DELAY = float(os.environ.get("SONOBUS_RESUME_DELAY", "0") or "0")
SONOBUS_REJECT_PLAY = os.environ.get("SONOBUS_REJECT_PLAY", "0") == "1"

_request_lock = threading.Lock()
_request_id = 0


class MpvError(RuntimeError):
    """Raised when mpv cannot be reached or rejects a command."""


class BadRequest(ValueError):
    """Raised for invalid client input."""


class AuxBusy(RuntimeError):
    """Raised when a laptop audio stream owns the speakers."""


def load_token():
    if not TOKEN_FILE:
        return None
    try:
        with open(TOKEN_FILE, "r", encoding="utf-8") as handle:
            token = handle.read().strip()
    except OSError as error:
        print(
            f"lounge-music-agent: cannot read token file {TOKEN_FILE}: {error}",
            flush=True,
        )
        raise SystemExit(1) from error
    if not token:
        print(
            f"lounge-music-agent: token file {TOKEN_FILE} is empty",
            flush=True,
        )
        raise SystemExit(1)
    return token


TOKEN = load_token()


def next_request_id():
    global _request_id
    with _request_lock:
        _request_id += 1
        return _request_id


def mpv_command(*args):
    request_id = next_request_id()
    payload = json.dumps({"command": list(args), "request_id": request_id}) + "\n"
    try:
        with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as sock:
            sock.settimeout(10)
            sock.connect(MPV_SOCKET)
            sock.sendall(payload.encode("utf-8"))
            buffer = b""
            while True:
                chunk = sock.recv(65536)
                if not chunk:
                    raise MpvError("mpv closed the IPC connection")
                buffer += chunk
                while b"\n" in buffer:
                    line, buffer = buffer.split(b"\n", 1)
                    line = line.strip()
                    if not line:
                        continue
                    try:
                        message = json.loads(line)
                    except json.JSONDecodeError:
                        continue
                    if message.get("request_id") != request_id:
                        continue
                    if message.get("error") != "success":
                        raise MpvError(str(message.get("error", "unknown mpv error")))
                    return message.get("data")
    except OSError as error:
        raise MpvError(f"cannot talk to mpv: {error}") from error


def get_property(name, default=None):
    try:
        value = mpv_command("get_property", name)
    except MpvError:
        return default
    return default if value is None else value


def sonobus_activity():
    """Return the latest SonoBus receive state written by the activity monitor."""
    empty = {"active": False, "bytesPerSecond": 0, "lastPacket": None}
    if not SONOBUS_ACTIVITY_FILE:
        return empty
    try:
        with open(SONOBUS_ACTIVITY_FILE, "r", encoding="utf-8") as handle:
            value = json.load(handle)
    except (OSError, ValueError):
        return empty
    if not isinstance(value, dict):
        return empty
    bytes_per_second = value.get("bytesPerSecond")
    if isinstance(bytes_per_second, bool) or not isinstance(
        bytes_per_second, (int, float)
    ):
        bytes_per_second = 0
    last_packet = value.get("lastPacket")
    if isinstance(last_packet, bool) or not isinstance(last_packet, (int, float)):
        last_packet = None
    return {
        "active": bool(value.get("active")),
        "bytesPerSecond": int(round(bytes_per_second)),
        "lastPacket": last_packet,
    }


def prune_played():
    """Drop playlist entries before the currently playing one."""
    position = get_property("playlist-pos", -1)
    if not isinstance(position, int) or position <= 0:
        return
    for index in range(position - 1, -1, -1):
        try:
            mpv_command("playlist-remove", index)
        except MpvError:
            break


def status(prune=True):
    if prune:
        prune_played()
    playlist = get_property("playlist", []) or []
    position = get_property("playlist-pos", -1)
    if prune and isinstance(position, int) and position > 0:
        # A track may have advanced between the first prune and the reads.
        prune_played()
        playlist = get_property("playlist", []) or []
        position = get_property("playlist-pos", -1)
    idle = bool(mpv_command("get_property", "idle-active"))
    paused = bool(get_property("pause", False))
    volume = get_property("volume", 100)

    entries = []
    for entry in playlist:
        if isinstance(entry, dict):
            entries.append(
                {
                    "id": entry.get("id"),
                    "title": entry.get("title") or entry.get("filename"),
                    "current": bool(entry.get("current")),
                }
            )

    return {
        "ok": True,
        "idle": idle,
        "paused": paused,
        "playing": not idle and not paused,
        "title": get_property("media-title"),
        "volume": int(round(volume)) if isinstance(volume, (int, float)) else None,
        "mute": bool(get_property("mute", False)),
        "position": get_property("time-pos"),
        "duration": get_property("duration"),
        "queuePosition": position,
        "queueCount": len(playlist),
        "queue": entries,
        "sonobus": sonobus_activity(),
    }


def host_allowed(host):
    return any(host == allowed or host.endswith("." + allowed) for allowed in ALLOWED_HOSTS)


def resolve_input(value):
    if value.startswith("http://") or value.startswith("https://"):
        parsed = urllib.parse.urlparse(value)
        host = (parsed.hostname or "").lower().rstrip(".")
        if host in {"open.spotify.com", "spotify.link"}:
            raise BadRequest(
                "Spotify links are not supported yet; use a YouTube link or search text."
            )
        if not host:
            raise BadRequest("Could not determine the URL host.")
        if "@" in parsed.netloc or "\\" in parsed.netloc:
            raise BadRequest("Media URLs must not contain userinfo.")
        try:
            port = parsed.port
        except ValueError as error:
            raise BadRequest("Invalid port in media URL.") from error
        if port not in (None, 80, 443):
            raise BadRequest("Media URLs must use port 80 or 443.")
        if not host_allowed(host):
            raise BadRequest(f"{host} is not an allowed media host.")
        return value
    if "://" in value:
        raise BadRequest("Only http(s) URLs or search text are supported.")
    return "ytdl://ytsearch1:" + value


class Handler(BaseHTTPRequestHandler):
    server_version = "lounge-music/0.1"

    def log_message(self, fmt, *args):
        print(f"{self.address_string()} - {fmt % args}", flush=True)

    def send_json(self, status_code, payload):
        body = json.dumps(payload).encode("utf-8")
        self.send_response(status_code)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def authorized(self):
        if TOKEN is None:
            return True
        header = self.headers.get("Authorization", "")
        return hmac.compare_digest(header, f"Bearer {TOKEN}")

    def read_json(self):
        try:
            length = int(self.headers.get("Content-Length") or "0")
        except ValueError as error:
            raise BadRequest("Invalid Content-Length header.") from error
        if length > MAX_BODY_BYTES:
            raise BadRequest("Request body is too large.")
        raw = self.rfile.read(length) if length else b"{}"
        try:
            payload = json.loads(raw.decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError) as error:
            raise BadRequest("Request body must be valid JSON.") from error
        if not isinstance(payload, dict):
            raise BadRequest("Request body must be a JSON object.")
        return payload

    def do_GET(self):
        path = urllib.parse.urlparse(self.path).path
        if path == "/health":
            self.send_json(200, {"ok": True})
            return
        if not self.authorized():
            self.send_json(401, {"ok": False, "error": "unauthorized"})
            return
        if path == "/status":
            try:
                self.send_json(200, status())
            except MpvError as error:
                self.send_json(503, {"ok": False, "error": str(error)})
            return
        self.send_json(404, {"ok": False, "error": "not found"})

    def do_POST(self):
        path = urllib.parse.urlparse(self.path).path
        if not self.authorized():
            self.send_json(401, {"ok": False, "error": "unauthorized"})
            return
        try:
            body = self.read_json()
            if path == "/play":
                self.handle_play(body)
            elif path == "/pause":
                mpv_command("set_property", "pause", True)
                self.send_json(200, status())
            elif path == "/resume":
                mpv_command("set_property", "pause", False)
                self.send_json(200, status())
            elif path == "/volume":
                self.handle_volume(body)
            elif path == "/mute":
                mpv_command("set_property", "mute", not bool(get_property("mute", False)))
                self.send_json(200, status())
            elif path == "/skip":
                self.handle_skip(body)
            elif path == "/remove":
                self.handle_remove(body)
            elif path == "/move":
                self.handle_move(body)
            elif path == "/clear":
                self.handle_clear()
            elif path == "/stop":
                mpv_command("stop")
                mpv_command("playlist-clear")
                self.send_json(200, status())
            else:
                self.send_json(404, {"ok": False, "error": "not found"})
        except AuxBusy as error:
            self.send_json(409, {"ok": False, "error": str(error)})
        except BadRequest as error:
            self.send_json(400, {"ok": False, "error": str(error)})
        except MpvError as error:
            self.send_json(503, {"ok": False, "error": str(error)})

    def handle_play(self, body):
        value = body.get("input")
        if not isinstance(value, str) or not value.strip():
            raise BadRequest("'input' must be a non-empty string.")
        value = value.strip()
        if len(value) > MAX_INPUT_LENGTH:
            raise BadRequest(
                f"'input' must be at most {MAX_INPUT_LENGTH} characters."
            )

        current = status()

        # If nothing is playing, any entries left in the playlist are finished
        # or failed tracks. Clear them so they don't count against the queue
        # limit. Re-check after a short delay to avoid clearing during a track
        # transition.
        if current["idle"] and current["queueCount"] > 0:
            time.sleep(0.3)
            if bool(get_property("idle-active", True)):
                mpv_command("playlist-clear")
                current["queueCount"] = 0
            else:
                current["idle"] = False

        if current["queueCount"] >= MAX_QUEUE_LENGTH:
            raise BadRequest(f"The queue is full ({MAX_QUEUE_LENGTH} tracks).")

        if SONOBUS_REJECT_PLAY and sonobus_activity()["active"]:
            raise AuxBusy(
                "Laptop audio is streaming over SonoBus; stop the stream before "
                "queueing music."
            )

        target = resolve_input(value)
        requested_by = body.get("requestedBy")
        previous_count = current["queueCount"]
        mpv_command("loadfile", target, "append-play")

        # mpv's append-play is not reliable with the yt-dlp hook: it can add
        # the entry but leave playlist-pos at -1, so nothing starts. When the
        # player was idle, explicitly select the first newly queued entry.
        if current["idle"]:
            mpv_command("playlist-play-index", previous_count)

        print(
            f"lounge-music-agent: queued {value!r} requested by "
            f"{requested_by or 'unknown'}",
            flush=True,
        )

        result = status()
        result["queued"] = value
        self.send_json(200, result)

    def handle_skip(self, body):
        count = body.get("count", 1)
        if isinstance(count, bool) or not isinstance(count, int) or count < 1:
            raise BadRequest("'count' must be a positive integer.")

        current = status()
        position = current["queuePosition"]
        total = current["queueCount"]
        if not isinstance(position, int) or position < 0:
            raise BadRequest("Nothing is playing.")

        target = position + count
        if target >= total:
            # Skipping past the end stops playback.
            skipped = total - position
            mpv_command("stop")
            mpv_command("playlist-clear")
        else:
            skipped = count
            mpv_command("playlist-play-index", target)

        result = status()
        result["skipped"] = skipped
        self.send_json(200, result)

    def handle_remove(self, body):
        entry_id = body.get("id")
        if isinstance(entry_id, bool) or not isinstance(entry_id, int):
            raise BadRequest("'id' must be an integer.")

        playlist = get_property("playlist", []) or []
        position = get_property("playlist-pos", -1)
        for index, entry in enumerate(playlist):
            if not isinstance(entry, dict) or entry.get("id") != entry_id:
                continue
            if isinstance(position, int) and index == position:
                raise BadRequest("Cannot remove the currently playing track.")
            if isinstance(position, int) and index < position:
                raise BadRequest("That track has already played.")
            mpv_command("playlist-remove", index)
            result = status()
            result["removedTitle"] = entry.get("title") or entry.get("filename")
            self.send_json(200, result)
            return

        raise BadRequest("That track is no longer in the queue.")

    def handle_move(self, body):
        entry_id = body.get("id")
        target = body.get("position")
        if isinstance(entry_id, bool) or not isinstance(entry_id, int):
            raise BadRequest("'id' must be an integer.")
        if isinstance(target, bool) or not isinstance(target, int) or target < 1:
            raise BadRequest("'position' must be a positive integer.")

        playlist = get_property("playlist", []) or []
        position = get_property("playlist-pos", -1)
        if not isinstance(position, int) or position < 0:
            raise BadRequest("Nothing is playing.")

        upcoming_count = len(playlist) - position - 1
        if target > upcoming_count:
            raise BadRequest(
                f"There are only {upcoming_count} upcoming "
                f"track{'' if upcoming_count == 1 else 's'}."
            )

        for from_index, entry in enumerate(playlist):
            if not isinstance(entry, dict) or entry.get("id") != entry_id:
                continue
            if from_index == position:
                raise BadRequest("Cannot move the currently playing track.")
            if from_index < position:
                raise BadRequest("That track has already played.")

            # Absolute playlist index where the track should end up.
            final_index = position + target
            # mpv's playlist-move takes the index of the entry to insert
            # *before*, so moving a track later needs +1.
            mpv_index = final_index + 1 if from_index < final_index else final_index
            if from_index != final_index:
                mpv_command("playlist-move", from_index, mpv_index)

            result = status()
            result["movedTitle"] = entry.get("title") or entry.get("filename")
            self.send_json(200, result)
            return

        raise BadRequest("That track is no longer in the queue.")

    def handle_clear(self):
        playlist = get_property("playlist", []) or []
        position = get_property("playlist-pos", -1)
        removed = 0
        if isinstance(position, int) and position >= 0:
            for index in range(len(playlist) - 1, position, -1):
                mpv_command("playlist-remove", index)
                removed += 1
        else:
            removed = len(playlist)
            mpv_command("playlist-clear")

        result = status()
        result["removedCount"] = removed
        self.send_json(200, result)

    def handle_volume(self, body):
        value = body.get("volume")
        if isinstance(value, bool) or not isinstance(value, (int, float)):
            raise BadRequest("'volume' must be a number between 0 and 100.")
        volume = max(0, min(MAX_VOLUME, int(round(value))))
        mpv_command("set_property", "volume", volume)
        self.send_json(200, status())


def sonobus_watcher():
    """Pause mpv for laptop audio and resume after the stream ends."""
    paused_by_aux = False
    aux_active = False
    inactive_since = None

    while True:
        time.sleep(1)
        activity = sonobus_activity()

        if activity["active"]:
            aux_active = True
            inactive_since = None
            if not SONOBUS_PAUSE_ON_ACTIVE:
                continue
            try:
                if not bool(get_property("idle-active", True)) and not bool(
                    get_property("pause", False)
                ):
                    mpv_command("set_property", "pause", True)
                    paused_by_aux = True
                    print(
                        "lounge-music-agent: paused mpv while SonoBus is active",
                        flush=True,
                    )
            except MpvError:
                pass
            continue

        if aux_active:
            aux_active = False
            inactive_since = time.monotonic()

        if (
            paused_by_aux
            and SONOBUS_RESUME_DELAY > 0
            and inactive_since is not None
            and time.monotonic() - inactive_since >= SONOBUS_RESUME_DELAY
        ):
            try:
                if bool(get_property("pause", False)):
                    mpv_command("set_property", "pause", False)
                    print(
                        "lounge-music-agent: resumed mpv after SonoBus stopped",
                        flush=True,
                    )
            except MpvError:
                pass
            paused_by_aux = False
            inactive_since = None


def main():
    server = ThreadingHTTPServer((BIND_ADDRESS, PORT), Handler)
    watcher = threading.Thread(
        target=sonobus_watcher, name="sonobus-watcher", daemon=True
    )
    watcher.start()
    auth = "token required" if TOKEN else "no token configured"
    print(
        f"lounge-music-agent: listening on {BIND_ADDRESS}:{PORT} ({auth}), "
        f"mpv socket {MPV_SOCKET}",
        flush=True,
    )
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()


if __name__ == "__main__":
    main()
