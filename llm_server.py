#!/usr/bin/env python3
"""Supervise the persistent local llama.cpp server that Northstar's inference client talks to.

Run by systemd (ed-northstar-llm.service). It keeps one quantized model loaded on loopback only, measures how long the
model takes to become ready, and records a small status file that the Agents view and benchmarks read.
"""

import argparse
from datetime import datetime, timezone
import hashlib
import json
import os
from pathlib import Path
import secrets
import signal
import subprocess
import sys
import time

import local_inference

IDLE_SLEEP_SECONDS = 900
READY_TIMEOUT_SECONDS = 240


def ensure_key(path=None):
    """Create the private loopback API key once. Any other local process must read it to use the server."""
    path = Path(path or local_inference.KEY_FILE)
    if not path.is_file():
        fd = os.open(path, os.O_CREAT | os.O_WRONLY | os.O_EXCL, 0o600)
        with os.fdopen(fd, "w") as handle:
            handle.write(secrets.token_urlsafe(32))
    os.chmod(path, 0o600)
    return path


def model_sha256(model, status_path=None):
    """Hash the model once and reuse the result while the file's size and modified time are unchanged."""
    status_path = Path(status_path or local_inference.STATUS_FILE)
    stat = model.stat()
    try:
        previous = json.loads(status_path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        previous = {}
    if previous.get("model_size") == stat.st_size and previous.get("model_mtime") == int(stat.st_mtime) \
            and previous.get("model_sha256"):
        return previous["model_sha256"]
    digest = hashlib.sha256()
    with model.open("rb") as handle:
        for block in iter(lambda: handle.read(1 << 20), b""):
            digest.update(block)
    return digest.hexdigest()


def build_command(profile=None, key_file=None, idle=IDLE_SLEEP_SECONDS):
    settings = profile or local_inference.profiles()["review"]
    return [
        "nice", "-n", "10", str(local_inference.SERVER_RUNTIME), "-m", str(local_inference.MODEL),
        "--host", local_inference.HOST, "--port", str(local_inference.PORT), "--offline", "--no-webui",
        "-t", str(int(settings["threads"])), "-c", str(int(settings["ctx"])), "-np", "1", "-ngl", "0",
        "--cache-prompt", "--metrics", "--api-key-file", str(key_file or local_inference.KEY_FILE),
        "--sleep-idle-seconds", str(idle),
    ]


def write_status(path, **values):
    path = Path(path)
    temporary = path.with_name(path.name + ".tmp")
    temporary.write_text(json.dumps(values, indent=2), encoding="utf-8")
    os.chmod(temporary, 0o600)
    os.replace(temporary, path)


def runtime_build():
    try:
        result = subprocess.run([str(local_inference.SERVER_RUNTIME), "--version"], capture_output=True, text=True,
                                timeout=20, env=server_environment())
        text = (result.stdout + result.stderr).strip().splitlines()
        return next((line for line in text if line.startswith("version:")), "")
    except (OSError, subprocess.SubprocessError):
        return ""


def server_environment():
    env = os.environ.copy()
    env["LD_LIBRARY_PATH"] = str(local_inference.LIBRARY) + (
        ":" + env["LD_LIBRARY_PATH"] if env.get("LD_LIBRARY_PATH") else "")
    return env


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--idle-seconds", type=int, default=IDLE_SLEEP_SECONDS)
    args = parser.parse_args(argv)
    if not local_inference.SERVER_RUNTIME.is_file() or not local_inference.MODEL.is_file():
        print("The configured llama-server or model file is missing.", file=sys.stderr)
        return 2
    os.umask(0o077)
    key_file = ensure_key()
    status_file = local_inference.STATUS_FILE
    sha = model_sha256(local_inference.MODEL, status_file)
    stat = local_inference.MODEL.stat()
    common = {"model_file": local_inference.MODEL.name, "model_size": stat.st_size, "model_mtime": int(stat.st_mtime),
              "model_sha256": sha, "build": runtime_build(), "host": local_inference.HOST,
              "port": local_inference.PORT, "supervisor_pid": os.getpid()}
    started = time.monotonic()
    child = subprocess.Popen(build_command(key_file=key_file, idle=args.idle_seconds), env=server_environment())
    write_status(status_file, state="loading", pid=child.pid,
                 started_at=datetime.now(timezone.utc).isoformat(), **common)

    def stop(signum, frame):
        child.terminate()

    signal.signal(signal.SIGTERM, stop)
    signal.signal(signal.SIGINT, stop)
    ready = False
    while child.poll() is None and time.monotonic() - started < READY_TIMEOUT_SECONDS:
        if local_inference.server_state() == "ready":
            ready = True
            break
        time.sleep(1)
    load_seconds = round(time.monotonic() - started, 1)
    if ready:
        write_status(status_file, state="ready", pid=child.pid, load_seconds=load_seconds,
                     started_at=datetime.now(timezone.utc).isoformat(), idle_sleep_seconds=args.idle_seconds, **common)
    code = child.wait()
    write_status(status_file, state="stopped", pid=None, returncode=code,
                 stopped_at=datetime.now(timezone.utc).isoformat(), **common)
    return code if code > 0 else 0


if __name__ == "__main__":
    sys.exit(main())
