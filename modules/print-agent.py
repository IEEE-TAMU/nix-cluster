#!/usr/bin/env python3
"""HTTP control API for the IEEE TAMU officer lounge printer."""

import hmac
import json
import os
import re
import secrets
import shutil
import subprocess
import tempfile
import threading
import time
import urllib.parse
from datetime import datetime, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

PRINTER_NAME = os.environ.get("PRINTER_NAME", "Brother_MFC-7360N")
BIND_ADDRESS = os.environ.get("BIND_ADDRESS", "0.0.0.0")
PORT = int(os.environ.get("PORT", "8788"))
TOKEN_FILE = os.environ.get("TOKEN_FILE", "")
MAX_FILE_BYTES = int(os.environ.get("MAX_FILE_BYTES", str(10 * 1024 * 1024)))
MAX_COPIES = int(os.environ.get("MAX_COPIES", "20"))
DEFAULT_LP_OPTIONS = [
    option.strip()
    for option in os.environ.get("DEFAULT_LP_OPTIONS", "media=Letter").split(",")
    if option.strip()
]
PAGE_RANGE_RE = re.compile(r"^\d+(?:-\d+)?(?:,\d+(?:-\d+)?)*$")
JOB_ID_RE = re.compile(r"^[A-Za-z0-9_.-]+-\d+$")
DUPLEX_JOB_ID_RE = re.compile(r"^duplex_[A-Za-z0-9_-]+$")
MAX_FILENAME_LENGTH = 120
MAX_JSON_BYTES = 65536

DUPLEX_ENABLED = os.environ.get("DUPLEX_ENABLED", "1") == "1"
DUPLEX_STATE_DIR = os.environ.get(
    "DUPLEX_STATE_DIR", "/var/lib/print-agent/duplex"
)
DUPLEX_FRONT_ORDER = os.environ.get("DUPLEX_FRONT_ORDER", "ascending")
DUPLEX_BACK_ORDER = os.environ.get("DUPLEX_BACK_ORDER", "descending")
DUPLEX_MAX_PAGES = int(os.environ.get("DUPLEX_MAX_PAGES", "200"))
DUPLEX_RELOAD_TIMEOUT_SECONDS = int(
    os.environ.get("DUPLEX_RELOAD_TIMEOUT_SECONDS", "900")
)
DUPLEX_SETTLE_SECONDS = int(os.environ.get("DUPLEX_SETTLE_SECONDS", "10"))
DUPLEX_CALIBRATION = os.environ.get("DUPLEX_CALIBRATION", "0") == "1"
DUPLEX_RELOAD_INSTRUCTIONS = os.environ.get(
    "DUPLEX_RELOAD_INSTRUCTIONS",
    (
        "Wait until the printed stack stops moving, then take the entire stack "
        "out of the output tray. Do not sort, fan, or remove sheets. Flip the "
        "whole stack over once about the vertical/long edge, like turning a "
        "page, and place it in the main paper tray. Then press Continue."
    ),
)
DUPLEX_ANIMATION = "stack-flip"
DUPLEX_MODES = {
    "long-edge": {
        "label": "Long edge (book)",
        "rotation": int(os.environ.get("DUPLEX_LONG_EDGE_ROTATION", "0")),
    },
    "short-edge": {
        "label": "Short edge (tablet)",
        "rotation": int(os.environ.get("DUPLEX_SHORT_EDGE_ROTATION", "180")),
    },
}
if DUPLEX_FRONT_ORDER not in {"ascending", "descending"}:
    raise SystemExit("DUPLEX_FRONT_ORDER must be ascending or descending")
if DUPLEX_BACK_ORDER not in {"ascending", "descending"}:
    raise SystemExit("DUPLEX_BACK_ORDER must be ascending or descending")
for mode_name, mode in DUPLEX_MODES.items():
    if mode["rotation"] not in (0, 180):
        raise SystemExit(
            f"DUPLEX_{mode_name.upper().replace('-', '_')}_ROTATION "
            "must be 0 or 180"
        )
TERMINAL_STATES = {"completed", "cancelled", "failed", "expired"}
TERMINAL_RETENTION_SECONDS = int(
    os.environ.get("DUPLEX_RETENTION_SECONDS", "3600")
)

_state_lock = threading.RLock()
_duplex_jobs = {}
_watchers = set()


class AgentError(RuntimeError):
    """Raised when CUPS cannot be reached or rejects a command."""


class BadRequest(ValueError):
    """Raised for invalid client input."""


class Conflict(RuntimeError):
    """Raised when the printer is busy with another duplex job."""


def load_token():
    if not TOKEN_FILE:
        return None
    try:
        with open(TOKEN_FILE, "r", encoding="utf-8") as handle:
            token = handle.read().strip()
    except OSError as error:
        print(
            f"print-agent: cannot read token file {TOKEN_FILE}: {error}",
            flush=True,
        )
        raise SystemExit(1) from error
    if not token:
        print(f"print-agent: token file {TOKEN_FILE} is empty", flush=True)
        raise SystemExit(1)
    return token


TOKEN = load_token()


def now_iso(timestamp):
    if not timestamp:
        return None
    return datetime.fromtimestamp(timestamp, timezone.utc).isoformat()


def run_command(args, timeout=60):
    try:
        result = subprocess.run(
            args,
            capture_output=True,
            text=True,
            timeout=timeout,
            check=False,
        )
    except FileNotFoundError as error:
        raise AgentError(f"missing command: {args[0]}") from error
    except subprocess.TimeoutExpired as error:
        raise AgentError(f"{args[0]} timed out") from error

    if result.returncode != 0:
        message = (result.stderr or result.stdout).strip()
        raise AgentError(message or f"{args[0]} exited with {result.returncode}")
    return result.stdout.strip()


def printer_status():
    try:
        output = run_command(["lpstat", "-p", PRINTER_NAME], timeout=10)
    except AgentError as error:
        return {
            "name": PRINTER_NAME,
            "state": "unknown",
            "message": str(error),
        }

    lowered = output.lower()
    if "disabled since" in lowered or " is stopped" in lowered:
        state = "stopped"
    elif "now printing" in lowered:
        state = "printing"
    elif "is idle" in lowered:
        state = "idle"
    else:
        state = "unknown"

    return {
        "name": PRINTER_NAME,
        "state": state,
        "message": output,
    }


def active_cups_job_ids():
    output = run_command(
        ["lpstat", "-W", "not-completed", "-o", PRINTER_NAME],
        timeout=10,
    )
    return {
        line.split()[0]
        for line in output.splitlines()
        if line.strip()
    }


def completed_cups_alerts(job_id):
    output = run_command(
        ["lpstat", "-l", "-W", "completed", "-o", PRINTER_NAME],
        timeout=10,
    )
    current = None
    for line in output.splitlines():
        if not line.strip():
            continue
        if not line.startswith((" ", "\t")):
            parts = line.split()
            current = parts[0] if parts else None
            continue
        if current != job_id:
            continue
        stripped = line.strip()
        if stripped.lower().startswith("alerts:"):
            return stripped.split(":", 1)[1].strip().lower()
    return None


def cups_job_state(job_id):
    try:
        active = active_cups_job_ids()
    except AgentError:
        return "unknown"

    if job_id in active:
        return "active"

    try:
        alerts = completed_cups_alerts(job_id)
    except AgentError:
        return "unknown"

    if alerts is None:
        return "missing"
    if "job-completed-successfully" in alerts:
        return "completed"
    return "failed"


def queued_jobs():
    try:
        output = run_command(
            ["lpstat", "-W", "not-completed", "-o", PRINTER_NAME],
            timeout=10,
        )
    except AgentError:
        return []

    jobs = []
    for line in output.splitlines():
        parts = line.split()
        if not parts:
            continue
        job = {"id": parts[0], "kind": "cups", "state": "queued"}
        if len(parts) > 1:
            job["owner"] = parts[1]
        if len(parts) > 2:
            job["size"] = parts[2]
        jobs.append(job)
    return jobs


def safe_filename(value, fallback):
    name = os.path.basename(value or "").strip()
    name = "".join(
        character
        for character in name
        if character.isprintable() and character not in "\r\n"
    )
    name = name[:MAX_FILENAME_LENGTH].strip()
    return name or fallback


def detect_type(declared, filename, data):
    declared = (declared or "").split(";", 1)[0].strip().lower()
    suffix = os.path.splitext(filename)[1].lower()

    if b"%PDF-" in data[:1024]:
        return "application/pdf", ".pdf"
    if data.startswith(b"\x89PNG\r\n\x1a\n"):
        return "image/png", ".png"
    if data.startswith(b"\xff\xd8\xff"):
        return "image/jpeg", ".jpg"

    if declared == "text/plain" or suffix == ".txt":
        try:
            data.decode("utf-8")
        except UnicodeDecodeError as error:
            raise BadRequest("Text files must be valid UTF-8.") from error
        if b"\x00" in data:
            raise BadRequest("Text files must not contain NUL bytes.")
        return "text/plain", ".txt"

    raise BadRequest("Only PDF, PNG, JPEG, and plain-text files are supported.")


def parse_copies(value):
    try:
        copies = int(value)
    except (TypeError, ValueError) as error:
        raise BadRequest("'copies' must be an integer.") from error
    if copies < 1 or copies > MAX_COPIES:
        raise BadRequest(f"'copies' must be between 1 and {MAX_COPIES}.")
    return copies


def parse_duplex(value):
    value = (value or "").strip().lower()
    if value in {"", "none", "off"}:
        return None
    if value not in DUPLEX_MODES:
        raise BadRequest("'duplex' must be long-edge, short-edge, or none.")
    if not DUPLEX_ENABLED:
        raise BadRequest("Virtual duplex is not enabled.")
    return value


def calibration_choice(query, name, default, allowed):
    if not DUPLEX_CALIBRATION:
        return default
    raw = (query.get(name) or [""])[0].strip().lower()
    if not raw:
        return default
    if raw not in allowed:
        raise BadRequest(f"'{name}' must be one of {', '.join(allowed)}.")
    return raw


def calibration_rotation(query, name, default):
    if not DUPLEX_CALIBRATION:
        return default
    raw = (query.get(name) or [""])[0].strip()
    if not raw:
        return default
    try:
        value = int(raw)
    except ValueError as error:
        raise BadRequest(f"'{name}' must be 0 or 180.") from error
    if value not in (0, 180):
        raise BadRequest(f"'{name}' must be 0 or 180.")
    return value


def qpdf_page_count(path):
    try:
        return int(run_command(["qpdf", "--show-npages", path], timeout=60))
    except (ValueError, AgentError) as error:
        raise AgentError(f"could not read PDF page count: {error}") from error


def qpdf_extract(source, indices, output):
    page_arg = ",".join(str(index) for index in indices)
    run_command(
        ["qpdf", "--empty", "--pages", source, page_arg, "--", output],
        timeout=60,
    )


def qpdf_extract_range(source, pages, output):
    run_command(
        ["qpdf", "--empty", "--pages", source, pages, "--", output],
        timeout=60,
    )


def qpdf_merge(output, parts):
    args = ["qpdf", "--empty", "--pages"]
    for path, page_range in parts:
        args.extend([path, page_range])
    args.extend(["--", output])
    run_command(args, timeout=60)


def make_blank_pdf(path):
    postscript = path + ".ps"
    try:
        with open(postscript, "w", encoding="utf-8") as file:
            file.write(
                "%!PS\n"
                "<< /PageSize [612 792] >> setpagedevice\n"
                "showpage\n"
            )
        run_command(
            [
                "gs",
                "-q",
                "-dNOPAUSE",
                "-dBATCH",
                "-sDEVICE=pdfwrite",
                f"-sOutputFile={path}",
                postscript,
            ],
            timeout=30,
        )
    finally:
        try:
            os.unlink(postscript)
        except FileNotFoundError:
            pass


def qpdf_rotate(path, rotation):
    if rotation % 360 == 0:
        return
    run_command(
        ["qpdf", path, f"--rotate=+{rotation}:1-z", "--replace-input"],
        timeout=60,
    )


def lp_submit(path, title, extra_options=None, copies=1):
    args = ["lp", "-d", PRINTER_NAME, "-n", str(copies), "-t", title]
    for option in DEFAULT_LP_OPTIONS:
        args.extend(["-o", option])
    for option in extra_options or []:
        args.extend(["-o", option])
    args.append(path)
    output = run_command(args, timeout=60)
    match = re.search(r"request id is (\S+)", output)
    return match.group(1) if match else None


def save_job(job):
    metadata = {
        key: value
        for key, value in job.items()
        if key not in {"directory", "backPdf"}
    }
    directory = job["directory"]
    os.makedirs(directory, mode=0o700, exist_ok=True)
    handle, temporary = tempfile.mkstemp(
        dir=directory, prefix=".meta-", suffix=".json"
    )
    try:
        with os.fdopen(handle, "w", encoding="utf-8") as file:
            json.dump(metadata, file, indent=2, sort_keys=True)
            file.write("\n")
        os.replace(temporary, os.path.join(directory, "meta.json"))
    finally:
        try:
            os.unlink(temporary)
        except FileNotFoundError:
            pass


def public_job(job):
    can_continue = job.get("state") == "awaiting-reload"
    actions = []
    if can_continue:
        actions.append(
            {"action": "continue", "label": "Continue after reload"}
        )
    return {
        "id": job["id"],
        "kind": "duplex",
        "title": job.get("title"),
        "filename": job.get("filename"),
        "owner": job.get("owner", "print-agent"),
        "state": job.get("state"),
        "phase": job.get("phase"),
        "binding": job.get("binding"),
        "frontOrder": job.get("frontOrder"),
        "backOrder": job.get("backOrder"),
        "backRotation": job.get("backRotation"),
        "pageCount": job.get("pageCount"),
        "sheetCount": job.get("sheetCount"),
        "canContinue": can_continue,
        "instructions": job.get("instructions"),
        "animation": job.get("animation"),
        "actions": actions,
        "frontJobId": job.get("frontJobId"),
        "backJobId": job.get("backJobId"),
        "createdAt": now_iso(job.get("createdAt")),
        "expiresAt": now_iso(job.get("expiresAt")),
        "error": job.get("error"),
    }


def duplex_capabilities():
    if not DUPLEX_ENABLED:
        return {
            "supported": False,
            "maxPages": 0,
            "copies": 0,
            "animation": DUPLEX_ANIMATION,
            "modes": [],
        }
    return {
        "supported": True,
        "maxPages": DUPLEX_MAX_PAGES,
        "copies": 1,
        "animation": DUPLEX_ANIMATION,
        "modes": [
            {"id": key, "label": value["label"]}
            for key, value in DUPLEX_MODES.items()
        ],
    }


def status():
    with _state_lock:
        duplex_jobs = [
            public_job(job)
            for job in _duplex_jobs.values()
            if job["state"] not in TERMINAL_STATES
        ]
        duplex_cups_ids = {
            cups_id
            for job in _duplex_jobs.values()
            for cups_id in (job.get("frontJobId"), job.get("backJobId"))
            if cups_id
        }
        awaiting = any(
            job["state"] == "awaiting-reload"
            for job in _duplex_jobs.values()
        )
        printing_front = any(
            job["state"] == "printing-front"
            for job in _duplex_jobs.values()
        )
        printing_back = any(
            job["state"] == "printing-back"
            for job in _duplex_jobs.values()
        )

    printer = printer_status()
    if awaiting:
        printer["state"] = "awaiting-reload"
        printer["message"] = DUPLEX_RELOAD_INSTRUCTIONS
    elif printing_front:
        printer["state"] = "printing"
        printer["message"] = "Printing front sides."
    elif printing_back:
        printer["state"] = "printing"
        printer["message"] = "Printing back sides."

    regular_jobs = [
        job for job in queued_jobs() if job["id"] not in duplex_cups_ids
    ]

    return {
        "ok": True,
        "printer": printer,
        "jobs": duplex_jobs + regular_jobs,
        "duplex": duplex_capabilities(),
        "limits": {
            "maxFileBytes": MAX_FILE_BYTES,
            "maxCopies": MAX_COPIES,
            "maxDuplexPages": DUPLEX_MAX_PAGES,
        },
    }


def pause_printer(job):
    if job.get("pausedPrinter"):
        return
    run_command(["cupsdisable", PRINTER_NAME], timeout=10)
    job["pausedPrinter"] = True


def resume_printer(job):
    if not job.get("pausedPrinter"):
        return
    run_command(["cupsenable", PRINTER_NAME], timeout=10)
    job["pausedPrinter"] = False


def cleanup_job_files(job):
    try:
        os.unlink(job["backPdf"])
    except FileNotFoundError:
        pass
    except KeyError:
        pass


def finish_job(job_id, state, error=None):
    with _state_lock:
        job = _duplex_jobs.get(job_id)
        if not job or job["state"] in TERMINAL_STATES:
            return
        job["state"] = state
        job["phase"] = None
        job["error"] = error
        job["updatedAt"] = time.time()
        job["updatedAtEpoch"] = job["updatedAt"]
        try:
            resume_printer(job)
        except AgentError as resume_error:
            job["error"] = (
                f"{error}; could not resume printer: {resume_error}"
                if error
                else f"could not resume printer: {resume_error}"
            )
        cleanup_job_files(job)
        save_job(job)
    print(f"print-agent: duplex job {job_id} {state}: {job.get('error') or ''}", flush=True)


def fail_job(job_id, error):
    finish_job(job_id, "failed", error)


def expire_job(job_id):
    finish_job(job_id, "expired", "Reload timed out.")


def on_front_complete(job_id):
    with _state_lock:
        job = _duplex_jobs.get(job_id)
        if not job or job["state"] != "printing-front":
            return
        job["state"] = "awaiting-reload"
        job["phase"] = "front"
        job["instructions"] = DUPLEX_RELOAD_INSTRUCTIONS
        job["animation"] = DUPLEX_ANIMATION
        job["updatedAt"] = time.time()
        job["updatedAtEpoch"] = job["updatedAt"]
        job["expiresAt"] = time.time() + DUPLEX_RELOAD_TIMEOUT_SECONDS
        job["error"] = None
        try:
            pause_printer(job)
        except AgentError as error:
            job["error"] = f"could not pause printer: {error}"
        save_job(job)
    print(f"print-agent: duplex job {job_id} waiting for reload", flush=True)


def on_back_complete(job_id):
    finish_job(job_id, "completed")


def start_watcher(job_id):
    with _state_lock:
        if job_id in _watchers:
            return
        _watchers.add(job_id)
    thread = threading.Thread(
        target=watch_job, args=(job_id,), daemon=True
    )
    thread.start()


def watch_job(job_id):
    missing = 0
    try:
        while True:
            with _state_lock:
                job = _duplex_jobs.get(job_id)
                if not job or job["state"] in TERMINAL_STATES:
                    return
                state = job["state"]
                expires_at = job.get("expiresAt")

            if state == "awaiting-reload":
                with _state_lock:
                    try:
                        pause_printer(job)
                    except AgentError as error:
                        job["error"] = f"could not pause printer: {error}"
                        save_job(job)
                    if expires_at and time.time() >= expires_at:
                        expire_job(job_id)
                        return
                time.sleep(2)
                continue

            cups_id = (
                job.get("frontJobId")
                if state == "printing-front"
                else job.get("backJobId")
            )
            if not cups_id:
                fail_job(job_id, "missing CUPS job id")
                return

            result = cups_job_state(cups_id)
            if result == "completed":
                if state == "printing-front":
                    with _state_lock:
                        try:
                            pause_printer(job)
                        except AgentError as error:
                            job["error"] = f"could not pause printer: {error}"
                            save_job(job)
                    if DUPLEX_SETTLE_SECONDS > 0:
                        time.sleep(DUPLEX_SETTLE_SECONDS)
                    on_front_complete(job_id)
                else:
                    on_back_complete(job_id)
                return
            if result == "failed":
                fail_job(job_id, "CUPS reported the job failed.")
                return
            if result == "missing":
                missing += 1
                if missing >= 3:
                    fail_job(job_id, "CUPS job disappeared.")
                    return
            else:
                missing = 0
                if state == "printing-back" and job.get("pausedPrinter"):
                    with _state_lock:
                        try:
                            resume_printer(job)
                        except AgentError as error:
                            job["error"] = f"could not resume printer: {error}"
                            save_job(job)
            time.sleep(2)
    finally:
        with _state_lock:
            _watchers.discard(job_id)


def cleanup_terminal_jobs():
    now = time.time()
    with _state_lock:
        expired = [
            job_id
            for job_id, job in _duplex_jobs.items()
            if job["state"] in TERMINAL_STATES
            and now - job.get("updatedAtEpoch", now)
            > TERMINAL_RETENTION_SECONDS
        ]
        for job_id in expired:
            job = _duplex_jobs.pop(job_id)
            shutil.rmtree(job["directory"], ignore_errors=True)


def cleanup_loop():
    while True:
        try:
            cleanup_terminal_jobs()
        except Exception as error:
            print(f"print-agent: cleanup failed: {error}", flush=True)
        time.sleep(60)


def cancel_duplex_job(job_id):
    with _state_lock:
        job = _duplex_jobs.get(job_id)
        if not job:
            raise BadRequest("That duplex job does not exist.")
        if job["state"] in TERMINAL_STATES:
            return public_job(job)
        cups_ids = [
            cups_id
            for cups_id in (job.get("frontJobId"), job.get("backJobId"))
            if cups_id
        ]
        job["state"] = "cancelled"
        job["phase"] = None
        job["error"] = "Cancelled."
        job["updatedAt"] = time.time()
        job["updatedAtEpoch"] = job["updatedAt"]
        try:
            resume_printer(job)
        except AgentError as error:
            job["error"] = f"Cancelled; could not resume printer: {error}"
        cleanup_job_files(job)
        save_job(job)
        result = public_job(job)

    for cups_id in cups_ids:
        try:
            run_command(["cancel", cups_id], timeout=15)
        except AgentError:
            pass
    print(f"print-agent: cancelled duplex job {job_id}", flush=True)
    return result


def load_jobs():
    if not DUPLEX_ENABLED:
        return
    os.makedirs(DUPLEX_STATE_DIR, mode=0o700, exist_ok=True)
    for name in os.listdir(DUPLEX_STATE_DIR):
        directory = os.path.join(DUPLEX_STATE_DIR, name)
        if not os.path.isdir(directory):
            continue
        metadata_path = os.path.join(directory, "meta.json")
        try:
            with open(metadata_path, "r", encoding="utf-8") as file:
                job = json.load(file)
        except (OSError, json.JSONDecodeError):
            continue
        if not job.get("id"):
            continue
        job["directory"] = directory
        job["backPdf"] = os.path.join(directory, "back.pdf")
        if job.get("state") in TERMINAL_STATES:
            with _state_lock:
                _duplex_jobs[job["id"]] = job
            continue
        if job.get("state") not in {
            "printing-front",
            "awaiting-reload",
            "printing-back",
        }:
            job["state"] = "failed"
            job["error"] = "Interrupted by agent restart."
            job["updatedAt"] = time.time()
            job["updatedAtEpoch"] = job["updatedAt"]
            save_job(job)
            continue
        with _state_lock:
            _duplex_jobs[job["id"]] = job
        start_watcher(job["id"])


def create_duplex_job(source, filename, pages, binding, overrides):
    selected_source = source
    selected_temp = None
    if pages:
        handle, selected_temp = tempfile.mkstemp(
            prefix="selected-", suffix=".pdf"
        )
        os.close(handle)
        try:
            qpdf_extract_range(source, pages, selected_temp)
        except AgentError as error:
            raise BadRequest(f"Invalid page range: {error}") from error
        selected_source = selected_temp

    try:
        page_count = qpdf_page_count(selected_source)
        if page_count < 1:
            raise BadRequest("The selected page range is empty.")
        if page_count > DUPLEX_MAX_PAGES:
            raise BadRequest(
                f"Virtual duplex is limited to {DUPLEX_MAX_PAGES} pages."
            )

        if page_count == 1:
            job_id = lp_submit(selected_source, filename)
            return {
                "ok": True,
                "kind": "single",
                "jobId": job_id,
                "printer": PRINTER_NAME,
                "filename": filename,
                "copies": 1,
                "pages": pages or None,
                "pageCount": 1,
                "sheetCount": 1,
                "duplex": None,
            }

        front_order = overrides.get("frontOrder") or DUPLEX_FRONT_ORDER
        back_order = overrides.get("backOrder") or DUPLEX_BACK_ORDER
        rotation = overrides.get("backRotation")
        if rotation is None:
            rotation = DUPLEX_MODES[binding]["rotation"]

        front_pages = list(range(1, page_count + 1, 2))
        back_pages = list(range(2, page_count + 1, 2))
        if front_order == "descending":
            front_pages.reverse()
        if back_order == "descending":
            back_pages.reverse()

        token = secrets.token_urlsafe(18)
        job_id = f"duplex_{token}"
        directory = os.path.join(DUPLEX_STATE_DIR, token)
        os.makedirs(directory, mode=0o700, exist_ok=False)
        front_pdf = os.path.join(directory, "front.pdf")
        back_pdf = os.path.join(directory, "back.pdf")

        try:
            qpdf_extract(selected_source, front_pages, front_pdf)
            qpdf_extract(selected_source, back_pages, back_pdf)
            if page_count % 2 == 1:
                blank_pdf = os.path.join(directory, "blank.pdf")
                combined_pdf = os.path.join(directory, "back-combined.pdf")
                make_blank_pdf(blank_pdf)
                if back_order == "descending":
                    qpdf_merge(
                        combined_pdf,
                        [(blank_pdf, "1"), (back_pdf, "1-z")],
                    )
                else:
                    qpdf_merge(
                        combined_pdf,
                        [(back_pdf, "1-z"), (blank_pdf, "1")],
                    )
                os.replace(combined_pdf, back_pdf)
                try:
                    os.unlink(blank_pdf)
                except FileNotFoundError:
                    pass
            qpdf_rotate(back_pdf, rotation)

            now = time.time()
            job = {
                "id": job_id,
                "kind": "duplex",
                "title": filename,
                "filename": filename,
                "owner": "print-agent",
                "state": "printing-front",
                "phase": "front",
                "binding": binding,
                "frontOrder": front_order,
                "backOrder": back_order,
                "backRotation": rotation,
                "pageCount": page_count,
                "sheetCount": (page_count + 1) // 2,
                "createdAt": now,
                "updatedAt": now,
                "updatedAtEpoch": now,
                "expiresAt": None,
                "frontJobId": None,
                "backJobId": None,
                "pausedPrinter": False,
                "instructions": None,
                "animation": DUPLEX_ANIMATION,
                "error": None,
                "directory": directory,
                "backPdf": back_pdf,
            }

            front_job_id = lp_submit(front_pdf, f"{filename} [front]")
            job["frontJobId"] = front_job_id
            save_job(job)
            with _state_lock:
                _duplex_jobs[job_id] = job
            start_watcher(job_id)
            try:
                os.unlink(front_pdf)
            except FileNotFoundError:
                pass

            print(
                f"print-agent: queued duplex {filename!r} "
                f"({page_count} pages, {job['sheetCount']} sheets) "
                f"as {job_id} front={front_job_id}",
                flush=True,
            )
            return public_job(job)
        except Exception:
            shutil.rmtree(directory, ignore_errors=True)
            raise
    finally:
        if selected_temp:
            try:
                os.unlink(selected_temp)
            except FileNotFoundError:
                pass


class Handler(BaseHTTPRequestHandler):
    server_version = "print-agent/0.2"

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

    def read_body(self, limit=MAX_FILE_BYTES):
        try:
            length = int(self.headers.get("Content-Length") or "0")
        except ValueError as error:
            raise BadRequest("Invalid Content-Length header.") from error
        if length <= 0:
            raise BadRequest("Request body is required.")
        if length > limit:
            raise BadRequest(f"Request body is too large (limit {limit} bytes).")

        chunks = []
        remaining = length
        while remaining:
            chunk = self.rfile.read(min(remaining, 65536))
            if not chunk:
                raise BadRequest("Request body ended unexpectedly.")
            chunks.append(chunk)
            remaining -= len(chunk)

        body = b"".join(chunks)
        if len(body) > limit:
            raise BadRequest(f"Request body is too large (limit {limit} bytes).")
        return body

    def read_json(self):
        body = self.read_body(limit=MAX_JSON_BYTES)
        try:
            payload = json.loads(body.decode("utf-8"))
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
            self.send_json(200, status())
            return
        if path == "/duplex/config":
            self.send_json(
                200,
                {
                    "ok": True,
                    "duplex": duplex_capabilities(),
                    "settings": {
                        "frontOrder": DUPLEX_FRONT_ORDER,
                        "backOrder": DUPLEX_BACK_ORDER,
                        "longEdgeBackRotation": DUPLEX_MODES["long-edge"][
                            "rotation"
                        ],
                        "shortEdgeBackRotation": DUPLEX_MODES["short-edge"][
                            "rotation"
                        ],
                        "reloadTimeoutSeconds": DUPLEX_RELOAD_TIMEOUT_SECONDS,
                        "maxPages": DUPLEX_MAX_PAGES,
                        "calibration": DUPLEX_CALIBRATION,
                    },
                },
            )
            return
        self.send_json(404, {"ok": False, "error": "not found"})

    def do_POST(self):
        path = urllib.parse.urlparse(self.path).path
        if not self.authorized():
            self.send_json(401, {"ok": False, "error": "unauthorized"})
            return
        try:
            if path == "/print":
                self.handle_print()
            elif path == "/duplex/continue":
                self.handle_duplex_continue()
            elif path == "/cancel":
                self.handle_cancel()
            else:
                self.send_json(404, {"ok": False, "error": "not found"})
        except BadRequest as error:
            self.send_json(400, {"ok": False, "error": str(error)})
        except Conflict as error:
            self.send_json(409, {"ok": False, "error": str(error)})
        except AgentError as error:
            self.send_json(503, {"ok": False, "error": str(error)})

    def handle_print(self):
        query = urllib.parse.parse_qs(urllib.parse.urlparse(self.path).query)
        filename = safe_filename((query.get("filename") or [""])[0], "print")
        copies = parse_copies((query.get("copies") or ["1"])[0])
        pages = (query.get("pages") or [""])[0].strip()
        duplex = parse_duplex((query.get("duplex") or [""])[0])
        if pages and not PAGE_RANGE_RE.fullmatch(pages):
            raise BadRequest("'pages' must look like 1-3,5.")
        if duplex and copies != 1:
            raise BadRequest("Virtual duplex requires copies=1.")

        with _state_lock:
            active = next(
                (
                    job["id"]
                    for job in _duplex_jobs.values()
                    if job["state"] not in TERMINAL_STATES
                ),
                None,
            )
        if active:
            raise Conflict(
                "A manual duplex job is already in progress. "
                "Wait for it to finish or cancel it first."
            )

        if duplex:
            if queued_jobs():
                raise Conflict(
                    "Wait for the print queue to empty before starting "
                    "a virtual duplex job."
                )
            printer = printer_status()
            if printer["state"] in {"stopped", "unknown"}:
                raise Conflict("The printer is not ready for a duplex job.")

        data = self.read_body()
        declared = self.headers.get("Content-Type", "")
        _, suffix = detect_type(declared, filename, data)
        if duplex and suffix != ".pdf":
            raise BadRequest("Virtual duplex currently requires a PDF file.")

        handle, source = tempfile.mkstemp(prefix="print-", suffix=suffix)
        try:
            with os.fdopen(handle, "wb") as file:
                file.write(data)

            if duplex:
                overrides = {
                    "frontOrder": calibration_choice(
                        query,
                        "frontOrder",
                        None,
                        ["ascending", "descending"],
                    ),
                    "backOrder": calibration_choice(
                        query,
                        "backOrder",
                        None,
                        ["ascending", "descending"],
                    ),
                    "backRotation": calibration_rotation(
                        query, "backRotation", None
                    ),
                }
                result = create_duplex_job(
                    source, filename, pages, duplex, overrides
                )
                self.send_json(200, result)
                return

            args_title = filename
            args_pages = pages or None
            job_id = lp_submit(
                source,
                args_title,
                [f"page-ranges={args_pages}"] if args_pages else None,
                copies=copies,
            )
            print(
                f"print-agent: queued {filename!r} ({copies} copy/copies, "
                f"pages={pages or 'all'}) as {job_id or 'unknown job'}",
                flush=True,
            )
            self.send_json(
                200,
                {
                    "ok": True,
                    "kind": "cups",
                    "jobId": job_id,
                    "printer": PRINTER_NAME,
                    "filename": filename,
                    "copies": copies,
                    "pages": pages or None,
                },
            )
        finally:
            try:
                os.unlink(source)
            except FileNotFoundError:
                pass

    def handle_duplex_continue(self):
        payload = self.read_json()
        job_id = payload.get("jobId")
        if not isinstance(job_id, str) or not DUPLEX_JOB_ID_RE.fullmatch(job_id):
            raise BadRequest("'jobId' must be a valid duplex job ID.")

        with _state_lock:
            job = _duplex_jobs.get(job_id)
            if not job:
                raise BadRequest("That duplex job does not exist.")
            if job["state"] != "awaiting-reload":
                raise Conflict("That duplex job is not waiting for reload.")
            if job.get("expiresAt") and time.time() >= job["expiresAt"]:
                expire_job(job_id)
                raise Conflict("That duplex job expired before it was continued.")

            back_pdf = job["backPdf"]
            title = f"{job['title']} [back]"

        back_job_id = lp_submit(back_pdf, title)
        with _state_lock:
            job = _duplex_jobs.get(job_id)
            if not job or job["state"] != "awaiting-reload":
                try:
                    if back_job_id:
                        run_command(["cancel", back_job_id], timeout=15)
                except AgentError:
                    pass
                raise Conflict("That duplex job is no longer waiting for reload.")
            job["backJobId"] = back_job_id
            job["state"] = "printing-back"
            job["phase"] = "back"
            job["updatedAt"] = time.time()
            job["updatedAtEpoch"] = job["updatedAt"]
            job["expiresAt"] = None
            job["instructions"] = None
            job["error"] = None
            save_job(job)
            try:
                resume_printer(job)
            except AgentError as error:
                job["error"] = f"could not resume printer: {error}"
                save_job(job)
            result = public_job(job)

        start_watcher(job_id)
        print(
            f"print-agent: duplex job {job_id} continuing as "
            f"back={back_job_id}",
            flush=True,
        )
        self.send_json(200, result)

    def handle_cancel(self):
        payload = self.read_json()
        job_id = payload.get("jobId")
        if not isinstance(job_id, str):
            raise BadRequest("'jobId' must be a string.")

        if DUPLEX_JOB_ID_RE.fullmatch(job_id):
            self.send_json(200, cancel_duplex_job(job_id))
            return

        if not JOB_ID_RE.fullmatch(job_id):
            raise BadRequest("'jobId' must be a valid job ID.")

        with _state_lock:
            virtual = next(
                (
                    job
                    for job in _duplex_jobs.values()
                    if job_id
                    in {job.get("frontJobId"), job.get("backJobId")}
                ),
                None,
            )
        if virtual:
            self.send_json(200, cancel_duplex_job(virtual["id"]))
            return

        run_command(["cancel", job_id], timeout=15)
        print(f"print-agent: cancelled {job_id}", flush=True)
        self.send_json(200, {"ok": True, "jobId": job_id})


def main():
    if DUPLEX_ENABLED:
        load_jobs()
        threading.Thread(target=cleanup_loop, daemon=True).start()

    server = ThreadingHTTPServer((BIND_ADDRESS, PORT), Handler)
    auth = "token required" if TOKEN else "no token configured"
    duplex = "virtual duplex enabled" if DUPLEX_ENABLED else "virtual duplex disabled"
    print(
        f"print-agent: listening on {BIND_ADDRESS}:{PORT} ({auth}), "
        f"printer {PRINTER_NAME} ({duplex})",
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
