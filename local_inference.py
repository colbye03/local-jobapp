"""Local model inference: a persistent llama.cpp server client with queue priority, metrics and a safe fallback.

Callers hand over a prompt and an optional JSON schema. When the Northstar model server is running, the request
goes to it over loopback, so the model stays loaded and the prompt cache is reused. When the server is not running,
the original one-shot llama.cpp process is used instead, so nothing depends on the service being installed.
Prompts are never stored in the database; only their SHA-256 fingerprints and timing metrics are.
"""

from contextlib import closing, contextmanager
from datetime import datetime, timedelta, timezone
import hashlib
import http.client
import json
import math
import os
from pathlib import Path
import re
import socket
import subprocess
import sys
import tempfile
import threading
import time

import northstar_db

HOME = Path.home()
ROOT = Path(__file__).resolve().parent
RUNTIME = HOME / "local-llm-benchmark" / "runtime" / "llama-b13697" / "llama-completion"
SERVER_RUNTIME = RUNTIME.with_name("llama-server")
MODEL = HOME / "local-llm-benchmark" / "models" / "qwen-3b.gguf"
LIBRARY = HOME / "local-llm-benchmark" / "deps" / "usr" / "lib" / "x86_64-linux-gnu"
MODEL_LOCK = ROOT / "model.lock"
HOST = "127.0.0.1"
PORT = 8081
STATUS_FILE = ROOT / "inference-server-status.json"
KEY_FILE = ROOT / "inference-server.key"
INTERACTIVE_MARKER = ROOT / "inference-interactive.marker"
PROFILE_FILE = ROOT / "inference-profiles.json"
LOAD_WAIT_SECONDS = 90
BACKGROUND_YIELD_SECONDS = 45
MARKER_FRESH_SECONDS = 150
CACHE_DAYS = 14
STALE_PROMPT_SECONDS = 3600
PROMPT_PREFIXES = (".model-prompt-", ".chat-prompt-")
DEFAULT_PROFILES = {
    "review": {"n_predict": 220, "temperature": 0.1, "seed": 42, "ctx": 4096, "threads": 2, "timeout": 120},
    "chat": {"n_predict": 220, "temperature": 0.1, "seed": 42, "ctx": 4096, "threads": 2, "timeout": 90},
}
PROFILE_LIMITS = {"n_predict": (16, 1024), "temperature": (0, 1.5), "seed": (0, 2**31 - 1), "ctx": (1024, 16384),
                  "threads": (1, 16), "timeout": (5, 900)}
MIGRATIONS = (
    "CREATE TABLE inference_calls(id INTEGER PRIMARY KEY, started_at TEXT NOT NULL, task TEXT NOT NULL, "
    "profile TEXT NOT NULL, priority TEXT NOT NULL, backend TEXT NOT NULL, model TEXT, status TEXT NOT NULL, "
    "error TEXT, wait_ms INTEGER, prompt_tokens INTEGER, completion_tokens INTEGER, ttft_ms REAL, "
    "total_ms INTEGER NOT NULL, tokens_per_second REAL, prompt_sha256 TEXT);"
    "CREATE INDEX inference_calls_started ON inference_calls(started_at);"
    "CREATE TABLE inference_cache(key TEXT PRIMARY KEY, created_at TEXT NOT NULL, model TEXT NOT NULL, "
    "response TEXT NOT NULL);",
)


class InferenceError(RuntimeError):
    pass


class InferenceTimeout(InferenceError):
    pass


class ServerUnavailable(InferenceError):
    pass


def _remaining(deadline):
    remaining = deadline - time.monotonic()
    if remaining <= 0:
        raise InferenceTimeout("The local inference request deadline expired.")
    return remaining


def _database_timeout(deadline):
    return 30 if deadline is None else max(0, deadline - time.monotonic())


def _now():
    return datetime.now(timezone.utc)


def profiles(path=None):
    """Default profiles, overridden by the private inference-profiles.json when present and valid."""
    merged = {name: dict(values) for name, values in DEFAULT_PROFILES.items()}
    path = Path(path or PROFILE_FILE)
    if not path.is_file():
        return merged
    try:
        custom = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise InferenceError("inference-profiles.json is not valid JSON.") from exc
    if not isinstance(custom, dict):
        raise InferenceError("inference-profiles.json must contain one object per profile.")
    for name, values in custom.items():
        if name not in merged or not isinstance(values, dict):
            raise InferenceError(f"Unknown or invalid inference profile: {name!r}.")
        for field, value in values.items():
            low_high = PROFILE_LIMITS.get(field)
            if low_high is None or isinstance(value, bool) or not isinstance(value, (int, float)) \
                    or not low_high[0] <= value <= low_high[1]:
                raise InferenceError(f"Invalid inference setting {name}.{field}.")
            merged[name][field] = value
    return merged


# ---------------------------------------------------------------- locking, priority and prompt hygiene

@contextmanager
def model_lock():
    import fcntl

    fd = os.open(MODEL_LOCK, os.O_CREAT | os.O_RDWR, 0o600)
    try:
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError as exc:
            raise RuntimeError("The local model is busy with another agent.") from exc
        yield
    finally:
        os.close(fd)


def _marker_fresh(marker=None):
    marker = Path(marker or INTERACTIVE_MARKER)
    try:
        return time.time() - marker.stat().st_mtime < MARKER_FRESH_SECONDS
    except OSError:
        return False


@contextmanager
def priority_gate(priority, marker=None, *, deadline=None):
    """Interactive requests announce themselves; background work yields briefly while one is pending."""
    marker = Path(marker or INTERACTIVE_MARKER)
    waited = 0.0
    if priority == "interactive":
        try:
            marker.write_text(str(os.getpid()), encoding="utf-8")
            os.chmod(marker, 0o600)
        except OSError:
            pass
        try:
            yield waited
        finally:
            try:
                marker.unlink()
            except OSError:
                pass
        return
    started = time.monotonic()
    while _marker_fresh(marker) and time.monotonic() - started < BACKGROUND_YIELD_SECONDS:
        delay = min(0.25, BACKGROUND_YIELD_SECONDS - (time.monotonic() - started))
        if deadline is not None:
            delay = min(delay, _remaining(deadline))
        time.sleep(max(0, delay))
    if deadline is not None:
        _remaining(deadline)
    yield time.monotonic() - started


def sweep_stale_prompt_files(directory, max_age=STALE_PROMPT_SECONDS):
    """Remove prompt files an interrupted run left behind; they can contain personal résumé excerpts."""
    removed = 0
    try:
        entries = list(Path(directory).iterdir())
    except OSError:
        return 0
    for path in entries:
        if path.name.startswith(PROMPT_PREFIXES) and path.is_file():
            try:
                if time.time() - path.stat().st_mtime > max_age:
                    path.unlink()
                    removed += 1
            except OSError:
                continue
    return removed


# ---------------------------------------------------------------- server client

def _auth_headers():
    try:
        key = KEY_FILE.read_text(encoding="utf-8").strip()
    except OSError:
        return {}
    return {"Authorization": f"Bearer {key}"} if key else {}


def _http(path, body=None, timeout=5):
    deadline = time.monotonic() + timeout
    connection = http.client.HTTPConnection(HOST, PORT, timeout=timeout)
    expired = threading.Event()
    watchdog = None
    connected = False
    try:
        connection.connect()
        connected = True
        transport = connection.sock

        def expire():
            expired.set()
            try:
                transport.shutdown(socket.SHUT_RDWR)
            except OSError:
                pass
            transport.close()

        # Socket read timeouts alone are renewed by trickling headers or response bytes.
        timer = threading.Timer(_remaining(deadline), expire)
        timer.daemon = True
        timer.start()
        watchdog = timer
        connection.request("GET" if body is None else "POST", path,
                           body=None if body is None else json.dumps(body).encode("utf-8"),
                           headers={"Content-Type": "application/json", **_auth_headers()})
        with connection.getresponse() as response:
            raw = response.read()
            _remaining(deadline)
            return response.status, raw
    except (socket.timeout, TimeoutError) as exc:
        if not connected:
            raise ServerUnavailable("The local model server is not accepting connections.") from exc
        raise InferenceTimeout("The local model server did not answer in time.") from exc
    except (OSError, http.client.HTTPException) as exc:
        if expired.is_set() or time.monotonic() >= deadline:
            raise InferenceTimeout("The local model server did not answer in time.") from exc
        raise ServerUnavailable("The local model server is not running.") from exc
    finally:
        if watchdog is not None:
            watchdog.cancel()
            watchdog.join()
        connection.close()


def server_state(timeout=1.5, *, raise_timeouts=False):
    """'ready', 'loading' or 'down'."""
    try:
        status, _ = _http("/health", timeout=timeout)
    except InferenceTimeout:
        if raise_timeouts:
            raise
        return "down"
    except InferenceError:
        return "down"
    return "ready" if status == 200 else "loading" if status == 503 else "down"


def _wait_until_ready(deadline):
    load_deadline = time.monotonic() + LOAD_WAIT_SECONDS
    state = server_state(min(1.5, _remaining(deadline)), raise_timeouts=True)
    while state == "loading" and time.monotonic() < load_deadline:
        time.sleep(min(1, _remaining(deadline), max(0, load_deadline - time.monotonic())))
        state = server_state(min(1.5, _remaining(deadline)), raise_timeouts=True)
    _remaining(deadline)
    return state


def model_identity():
    """Model file name, size and (when the supervisor recorded it) SHA-256, for version tracking."""
    status = read_status()
    try:
        size = MODEL.stat().st_size
    except OSError:
        size = None
    return {"file": MODEL.name, "size": size, "sha256": status.get("model_sha256"), "runtime": status.get("build")}


def _model_label():
    identity = model_identity()
    return identity["file"] + (f"@{identity['sha256'][:12]}" if identity.get("sha256") else "")


def _server_complete(prompt, schema, params, timeout):
    body = {"prompt": prompt, "n_predict": params["n_predict"], "temperature": params["temperature"],
            "seed": params["seed"], "cache_prompt": True, "stream": False}
    if schema is not None:
        body["json_schema"] = schema
    status, raw = _http("/completion", body, timeout=timeout)
    if status != 200:
        raise InferenceError(f"The local model server returned HTTP {status}.")
    try:
        data = json.loads(raw)
    except ValueError as exc:
        raise InferenceError("The local model server returned an unreadable response.") from exc
    text = str(data.get("content", "")).strip()
    timings = data.get("timings") or {}
    return text, {
        "prompt_tokens": data.get("tokens_evaluated", timings.get("prompt_n")),
        "completion_tokens": data.get("tokens_predicted", timings.get("predicted_n")),
        "ttft_ms": timings.get("prompt_ms"),
        "tokens_per_second": timings.get("predicted_per_second"),
    }


def _subprocess_complete(prompt, schema, params, timeout, prompt_directory):
    if not RUNTIME.is_file() or not MODEL.is_file():
        raise FileNotFoundError("The configured local model or runtime is unavailable.")
    directory = Path(prompt_directory or ROOT)
    sweep_stale_prompt_files(directory)
    fd, filename = tempfile.mkstemp(prefix=PROMPT_PREFIXES[0], dir=directory)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            handle.write(prompt)
        env = os.environ.copy()
        env["LD_LIBRARY_PATH"] = str(LIBRARY) + (":" + env["LD_LIBRARY_PATH"] if env.get("LD_LIBRARY_PATH") else "")
        command = ["nice", "-n", "10", str(RUNTIME), "-m", str(MODEL), "--offline", "--no-conversation",
                   "--no-display-prompt", "-t", str(int(params["threads"])), "-c", str(int(params["ctx"])),
                   "-n", str(int(params["n_predict"])), "--temp", str(params["temperature"]),
                   "--seed", str(int(params["seed"])), "-ngl", "0"]
        if schema is not None:
            command += ["--json-schema", json.dumps(schema, separators=(",", ":"))]
        command += ["-f", filename]
        with model_lock():
            result = subprocess.run(command, capture_output=True, text=True, timeout=timeout, env=env)
        if result.returncode:
            raise InferenceError(f"Local model exited with status {result.returncode}.")
        return re.sub(r"\s*\[end of text\]\s*$", "", result.stdout).strip(), {}
    except subprocess.TimeoutExpired as exc:
        raise InferenceTimeout("The local model timed out.") from exc
    finally:
        try:
            os.unlink(filename)
        except OSError:
            pass


# ---------------------------------------------------------------- metrics and cache

def _record(database, task, profile, priority, backend, status, started, total_ms, wait_ms, prompt_sha, error="",
            detail=None, deadline=None):
    detail = detail or {}
    try:
        with closing(northstar_db.connect(database, timeout=_database_timeout(deadline))) as connection:
            northstar_db.migrate(connection, "inference", MIGRATIONS)
            connection.execute(
                "INSERT INTO inference_calls(started_at, task, profile, priority, backend, model, status, error, "
                "wait_ms, prompt_tokens, completion_tokens, ttft_ms, total_ms, tokens_per_second, prompt_sha256) "
                "VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                (started.isoformat(), task, profile, priority, backend, _model_label(), status, error[:300] or None,
                 int(wait_ms), detail.get("prompt_tokens"), detail.get("completion_tokens"), detail.get("ttft_ms"),
                 int(total_ms), detail.get("tokens_per_second"), prompt_sha))
            connection.commit()
    except Exception as exc:  # metrics must never break an inference
        print(f"Inference metrics unavailable: {type(exc).__name__}", file=sys.stderr)


def _fingerprint(prompt, schema, profile, params):
    material = json.dumps([model_identity(), profile, params, schema, prompt], sort_keys=True, ensure_ascii=True)
    return hashlib.sha256(material.encode("utf-8")).hexdigest()


def _cache_get(database, key, deadline=None):
    try:
        with closing(northstar_db.connect(database, timeout=_database_timeout(deadline))) as connection:
            northstar_db.migrate(connection, "inference", MIGRATIONS)
            cutoff = (_now() - timedelta(days=CACHE_DAYS)).isoformat()
            row = connection.execute("SELECT response FROM inference_cache WHERE key=? AND created_at>=?",
                                     (key, cutoff)).fetchone()
            return row["response"] if row else None
    except Exception as exc:
        print(f"Inference cache unavailable: {type(exc).__name__}", file=sys.stderr)
        return None


def _cache_put(database, key, text, deadline=None):
    try:
        with closing(northstar_db.connect(database, timeout=_database_timeout(deadline))) as connection:
            northstar_db.migrate(connection, "inference", MIGRATIONS)
            connection.execute("INSERT OR REPLACE INTO inference_cache(key, created_at, model, response) "
                               "VALUES(?,?,?,?)", (key, _now().isoformat(), _model_label(), text))
            connection.execute("DELETE FROM inference_cache WHERE created_at<?",
                               ((_now() - timedelta(days=CACHE_DAYS)).isoformat(),))
            connection.commit()
    except Exception as exc:
        print(f"Inference cache unavailable: {type(exc).__name__}", file=sys.stderr)


# ---------------------------------------------------------------- public entry point

def complete(prompt, schema=None, *, task, profile="review", priority="background", timeout=None,
             cache=False, prompt_directory=None, database=None):
    """Run one completion with a shared queue, readiness and inference deadline."""
    begin = time.monotonic()
    started = _now()
    settings = profiles()
    if profile not in settings:
        raise ValueError("Unknown inference profile.")
    params = settings[profile]
    timeout = params["timeout"] if timeout is None else timeout
    if isinstance(timeout, bool) or not isinstance(timeout, (int, float)) or not math.isfinite(timeout) or timeout <= 0:
        raise ValueError("Inference timeout must be a positive finite number.")
    prompt_sha = hashlib.sha256(prompt.encode("utf-8")).hexdigest()
    deadline = begin + timeout
    backend, detail, wait_ms = "server", {}, 0
    try:
        key = _fingerprint(prompt, schema, profile, params) if cache else None
        if key and (cached := _cache_get(database, key, deadline)) is not None:
            backend = "cache"
            _remaining(deadline)
            _record(database, task, profile, priority, backend, "cached", started, (time.monotonic() - begin) * 1000, 0,
                    prompt_sha, deadline=deadline)
            return {"text": cached, "backend": backend, "metrics": {"cached": True}}
        with priority_gate(priority, deadline=deadline) as waited:
            wait_ms = waited * 1000
            state = _wait_until_ready(deadline)
            if state == "ready":
                text, detail = _server_complete(prompt, schema, params, _remaining(deadline))
            elif state == "loading":
                raise InferenceError("The local model is still loading.")
            else:
                backend = "subprocess"
                text, detail = _subprocess_complete(prompt, schema, params, _remaining(deadline), prompt_directory)
            _remaining(deadline)
            if not text:
                raise InferenceError("The local model returned an empty response.")
    except InferenceTimeout as exc:
        _record(database, task, profile, priority, backend, "timeout", started, (time.monotonic() - begin) * 1000,
                wait_ms, prompt_sha, str(exc), deadline=deadline)
        raise
    except Exception as exc:
        _record(database, task, profile, priority, backend, "error", started, (time.monotonic() - begin) * 1000,
                wait_ms, prompt_sha, f"{type(exc).__name__}: {exc}", deadline=deadline)
        raise
    total_ms = (time.monotonic() - begin) * 1000
    if not detail.get("tokens_per_second") and detail.get("completion_tokens") and total_ms:
        detail["tokens_per_second"] = detail["completion_tokens"] / (total_ms / 1000)
    _record(database, task, profile, priority, backend, "ok", started, total_ms, wait_ms, prompt_sha,
            detail=detail, deadline=deadline)
    if key:
        _cache_put(database, key, text, deadline)
    return {"text": text, "backend": backend,
            "metrics": {**detail, "total_ms": round(total_ms), "wait_ms": round(wait_ms)}}


# ---------------------------------------------------------------- health and reporting

def read_status():
    try:
        return json.loads(STATUS_FILE.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}


def queue_depth():
    """(processing, deferred) from the server's Prometheus endpoint, or None when unavailable."""
    try:
        status, raw = _http("/metrics", timeout=1.5)
    except InferenceError:
        return None
    if status != 200:
        return None
    values = {}
    for line in raw.decode("utf-8", "replace").splitlines():
        match = re.match(r"llamacpp:(requests_processing|requests_deferred)\s+([0-9.]+)", line)
        if match:
            values[match.group(1)] = int(float(match.group(2)))
    return {"processing": values.get("requests_processing", 0), "deferred": values.get("requests_deferred", 0)}


def resources(pid=None):
    """Resident memory of the model server and the system load, read from /proc (Linux only)."""
    pid = pid or read_status().get("pid")
    snapshot = {"server_rss_mib": None, "load_average": None, "cpus": os.cpu_count()}
    try:
        for line in Path(f"/proc/{int(pid)}/status").read_text().splitlines():
            if line.startswith("VmRSS:"):
                snapshot["server_rss_mib"] = round(int(line.split()[1]) / 1024)
    except (OSError, TypeError, ValueError):
        pass
    try:
        snapshot["load_average"] = [float(part) for part in Path("/proc/loadavg").read_text().split()[:3]]
    except (OSError, ValueError):
        pass
    return snapshot


def _percentile(values, fraction):
    if not values:
        return None
    ordered = sorted(values)
    return ordered[min(len(ordered) - 1, max(0, math.ceil(fraction * len(ordered)) - 1))]


def performance_summary(hours=24, database=None):
    """Aggregate recent calls: counts, failures, latency percentiles, throughput and time to first token."""
    cutoff = (_now() - timedelta(hours=hours)).isoformat()
    with closing(northstar_db.connect(database)) as connection:
        northstar_db.migrate(connection, "inference", MIGRATIONS)
        rows = [dict(row) for row in connection.execute(
            "SELECT * FROM inference_calls WHERE started_at>=? ORDER BY id", (cutoff,)).fetchall()]
    ok = [row for row in rows if row["status"] == "ok"]
    server = [row for row in ok if row["backend"] == "server"]
    totals = [row["total_ms"] for row in ok]
    rates = [row["tokens_per_second"] for row in server if row["tokens_per_second"]]
    first = [row["ttft_ms"] for row in server if row["ttft_ms"] is not None]
    by_task = {}
    for row in rows:
        entry = by_task.setdefault(row["task"], {"calls": 0, "failed": 0, "total_ms": []})
        entry["calls"] += 1
        entry["failed"] += row["status"] in ("error", "timeout")
        if row["status"] == "ok":
            entry["total_ms"].append(row["total_ms"])
    failures = [row for row in rows if row["status"] in ("error", "timeout")]
    return {
        "window_hours": hours, "calls": len(rows), "ok": len(ok), "cached": sum(r["status"] == "cached" for r in rows),
        "failed": len(failures), "timeouts": sum(r["status"] == "timeout" for r in rows),
        "backends": {name: sum(r["backend"] == name for r in rows) for name in ("server", "subprocess", "cache")},
        "p50_ms": _percentile(totals, 0.5), "p95_ms": _percentile(totals, 0.95),
        "mean_tokens_per_second": round(sum(rates) / len(rates), 2) if rates else None,
        "mean_ttft_ms": round(sum(first) / len(first)) if first else None,
        "mean_wait_ms": round(sum(r["wait_ms"] or 0 for r in rows) / len(rows)) if rows else None,
        "last_error": failures[-1]["error"] if failures else None,
        "by_task": {task: {"calls": v["calls"], "failed": v["failed"],
                           "mean_ms": round(sum(v["total_ms"]) / len(v["total_ms"])) if v["total_ms"] else None}
                    for task, v in by_task.items()},
    }


def health(database=None):
    """One structured status for the Agents view."""
    state = server_state()
    status = read_status()
    return {"server": state, "model": model_identity(), "model_present": MODEL.is_file(),
            "runtime_present": RUNTIME.is_file(), "load_seconds": status.get("load_seconds"),
            "started_at": status.get("started_at"), "queue": queue_depth() if state == "ready" else None,
            "resources": resources(), "recent": performance_summary(24, database),
            "fallback": "A one-shot llama.cpp process is used while the server is down."}
