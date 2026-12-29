"""Back up, verify and restore a complete Northstar installation.

A backup is one owner-only .tar.gz holding the application code, both SQLite databases (consistent snapshots,
integrity-checked), JSON state, résumés and generated documents, the installed systemd units, and the identity of the
local model and runtime (never the model weights). A manifest of SHA-256 hashes makes every restore verifiable.

    python backup_northstar.py backup [--dest DIR] [--include-secrets] [--keep N]
    python backup_northstar.py verify ARCHIVE
    python backup_northstar.py restore ARCHIVE --target DIR [--overwrite]
    python backup_northstar.py status [--dest DIR] [--max-age-hours N]

Gmail tokens, OAuth client files, the dashboard password and the inference key are left out unless
--include-secrets is given, because an archive that is copied off this machine should not carry credentials.
"""

import argparse
from contextlib import closing
from datetime import datetime, timezone
import gzip
import hashlib
import io
import json
import os
from pathlib import Path, PurePosixPath
import shutil
import sqlite3
import sys
import tarfile
import tempfile
import zlib

ROOT = Path(__file__).resolve().parent
HOME = Path.home()
DEFAULT_DEST = HOME / "northstar-backups"
UNIT_DIR = HOME / ".config" / "systemd" / "user"
MODEL_DIR = HOME / "local-llm-benchmark"
PREFIX = "northstar-backup-"
SUFFIX = ".tar.gz"
FORMAT = 1
MANIFEST = "manifest.json"
MAX_MEMBER = 512 * 1024 * 1024
# The search history keeps every run's report, so a database outgrows the limit for other files. Databases are
# streamed in chunks, so their size does not cost memory.
MAX_DATABASE = 64 * 1024 * 1024 * 1024
CHUNK = 1024 * 1024
MAX_MANIFEST = 8 * 1024 * 1024

SECRETS = frozenset({"gmail-client.json", "gmail-personal-client.json", "gmail-token.json",
                     "gmail-personal-token.json", "dashboard-password", "inference-server.key"})
# Session logins and runtime markers are meaningless after a restore; restoring them could resurrect old logins.
EPHEMERAL = frozenset({"dashboard-sessions.sqlite3", "dashboard-keepalive.lock", "inference-interactive.marker",
                       "inference-server-status.json", "detail-cache.sqlite3"})  # the last is a re-fetchable cache
# Subdirectories the code loads at run time (the employer seed and benchmark cases, and the installable-app icons).
# Without them a restored installation loses its seed registry and its home-screen icons.
RUNTIME_DIRECTORIES = ("data", "pwa_assets")


class BackupError(Exception):
    pass


def _sha256(data):
    return hashlib.sha256(data).hexdigest()


def _utc(now=None):
    return (now or datetime.now(timezone.utc)).astimezone(timezone.utc)


def collect(root, include_secrets=False, unit_dir=None):
    """Decide what goes into a backup. Returns (selected, excluded, skipped).

    selected: (archive name, kind, source path); excluded: names left out on purpose; skipped: files not recognised,
    recorded in the manifest so nothing disappears silently."""
    root = Path(root)
    selected, excluded, skipped = [], [], []
    for path in sorted(root.iterdir()):
        name = path.name
        if path.is_symlink() or not path.is_file() or name.startswith(".") or name.endswith((".lock", ".tmp")):
            continue
        if name.endswith(("-wal", "-shm", "-journal")) and path.with_name(name.rsplit("-", 1)[0]).suffix == ".sqlite3":
            continue  # a live database's sidecar files; the consistent snapshot already includes their contents
        if name in SECRETS:
            if include_secrets:
                selected.append((f"app/{name}", "secret", path))
            else:
                excluded.append(name)
        elif name in EPHEMERAL:
            excluded.append(name)
        elif path.suffix == ".sqlite3":
            selected.append((f"app/{name}", "database", path))
        elif path.suffix in (".py", ".service", ".timer") or (name.startswith("requirements") and path.suffix == ".txt"):
            selected.append((f"app/{name}", "code", path))
        elif path.suffix in (".json", ".md"):
            selected.append((f"app/{name}", "data", path))
        else:
            skipped.append(name)
    resumes = root / "resumes"
    if resumes.is_dir():
        for current, directories, files in os.walk(resumes):
            directories[:] = sorted(d for d in directories if not d.startswith("."))
            for name in sorted(files):
                path = Path(current) / name
                if path.is_symlink() or name.startswith(".") or name.endswith(".tmp"):
                    continue
                selected.append(("app/" + path.relative_to(root).as_posix(), "documents", path))
    for directory in RUNTIME_DIRECTORIES:
        folder = root / directory
        if folder.is_symlink() or not folder.is_dir():
            continue
        for current, directories, files in os.walk(folder):
            directories[:] = sorted(d for d in directories if not d.startswith(".") and not (Path(current) / d).is_symlink())
            for name in sorted(files):
                path = Path(current) / name
                if path.is_symlink() or name.startswith(".") or name.endswith(".tmp"):
                    continue
                selected.append(("app/" + path.relative_to(root).as_posix(), "runtime", path))
    units = Path(unit_dir) if unit_dir else None
    if units and units.is_dir():
        for path in sorted([*units.glob("ed-*.service"), *units.glob("ed-*.timer")]):
            if path.is_file() and not path.is_symlink():
                selected.append((f"systemd/{path.name}", "unit", path))
    return selected, excluded, skipped


def unit_state(unit_dir):
    """How each Northstar unit was installed and enabled, so a restore can re-create the schedule, not just the files."""
    units = Path(unit_dir) if unit_dir else None
    if not units or not units.is_dir():
        return []
    rows = []
    for path in sorted([*units.glob("ed-*.service"), *units.glob("ed-*.timer")]):
        row = {"unit": path.name, "installed_as": "symlink" if path.is_symlink() else "file"}
        if path.is_symlink():
            row["link_target"] = os.readlink(path)
        row["enabled_in"] = sorted(wants.name[:-len(".wants")] for wants in units.glob("*.wants")
                                   if (wants / path.name).is_symlink() or (wants / path.name).exists())
        rows.append(row)
    return rows


def model_identity(model_dir, status_file):
    """What is needed to rebuild the model runtime: file names, sizes and the recorded checksum, not the weights."""
    info = {}
    models = Path(model_dir) / "models"
    if models.is_dir():
        info["models"] = [{"file": path.name, "size": path.stat().st_size} for path in sorted(models.glob("*.gguf"))]
    runtime = Path(model_dir) / "runtime"
    if runtime.is_dir():
        info["runtime"] = sorted(path.name for path in runtime.iterdir() if path.is_dir())
    try:
        status = json.loads(Path(status_file).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        status = {}
    if isinstance(status, dict):
        for key in ("model_sha256", "build"):
            if key in status:
                info[key] = status[key]
    return info


def _integrity(path):
    try:
        with closing(sqlite3.connect(path)) as connection:
            rows = connection.execute("PRAGMA integrity_check").fetchall()
    except sqlite3.Error as exc:
        raise BackupError(f"{Path(path).name} is not a healthy SQLite database: {exc}") from exc
    if rows != [("ok",)]:
        raise BackupError(f"SQLite integrity check failed for {Path(path).name}: {rows[:3]}")


def _snapshot(path, scratch):
    """A consistent copy of a live SQLite database, including anything still in its write-ahead log."""
    path = Path(path)
    if not path.is_file():
        raise FileNotFoundError(path)  # connecting would otherwise create an empty database
    copy = Path(scratch) / path.name
    with closing(sqlite3.connect(path, timeout=30)) as source, closing(sqlite3.connect(copy)) as target:
        source.backup(target)
    _integrity(copy)
    return copy


def _copy(source, *destinations):
    """Stream source into the destinations and return its size and SHA-256."""
    digest, size, handles = hashlib.sha256(), 0, []
    try:
        handles.extend(open(path, "wb") for path in destinations)
        while chunk := source.read(CHUNK):
            digest.update(chunk)
            size += len(chunk)
            for handle in handles:
                handle.write(chunk)
    finally:
        for handle in handles:
            handle.close()
    return size, digest.hexdigest()


def _add(archive, name, stream, size, mtime):
    info = tarfile.TarInfo(name)
    info.size, info.mtime, info.mode = size, int(mtime), 0o600
    archive.addfile(info, stream)


def _prune(dest, keep, newest):
    """Keep the new archive plus the newest keep-1 others, whatever order the clock produced the names in."""
    others = sorted(path for path in Path(dest).glob(f"{PREFIX}*{SUFFIX}") if path.is_file() and path != newest)
    removed = []
    for path in others[:max(0, len(others) - (keep - 1))]:
        path.unlink()
        removed.append(path.name)
    return removed


def backup(root=ROOT, dest=DEFAULT_DEST, include_secrets=False, keep=14, unit_dir=UNIT_DIR, model_dir=MODEL_DIR,
           now=None):
    root, dest = Path(root).resolve(), Path(dest).expanduser()
    if keep < 1:
        raise BackupError("--keep must be at least 1")
    resolved = dest.resolve()
    if resolved == root or root in resolved.parents:
        raise BackupError("Backups must be stored outside the application directory so they never enter source "
                          "control or get backed up into themselves.")
    created = not dest.exists()
    dest.mkdir(parents=True, exist_ok=True)
    if created:
        os.chmod(dest, 0o700)
    moment = _utc(now)
    selected, excluded, skipped = collect(root, include_secrets, unit_dir)
    entries, total = [], 0
    handle, partial = tempfile.mkstemp(prefix=".partial-", suffix=SUFFIX, dir=dest)
    try:
        with os.fdopen(handle, "wb") as stream, tarfile.open(fileobj=stream, mode="w:gz") as archive, \
                tempfile.TemporaryDirectory(prefix=".northstar-snapshot-") as scratch:
            for name, kind, source in selected:
                try:
                    if kind == "database":
                        copy = _snapshot(source, scratch)
                        with copy.open("rb") as handle:
                            size, digest = _copy(handle)
                        with copy.open("rb") as handle:
                            _add(archive, name, handle, size, moment.timestamp())
                        copy.unlink()
                    else:
                        data = source.read_bytes()
                        size, digest = len(data), _sha256(data)
                        _add(archive, name, io.BytesIO(data), size, source.stat().st_mtime)
                except sqlite3.Error as exc:
                    raise BackupError(f"Could not snapshot {source.name}: {exc}") from exc
                except FileNotFoundError:
                    skipped.append(source.name)  # removed while the backup ran
                    continue
                entries.append({"path": name, "kind": kind, "size": size, "sha256": digest})
                total += size
            manifest = {
                "format": FORMAT, "created": moment.isoformat(timespec="seconds"), "app_root": str(root),
                "python": sys.version.split()[0], "include_secrets": bool(include_secrets), "files": entries,
                "excluded": sorted(excluded), "skipped": sorted(skipped), "units": unit_state(unit_dir),
                "model": model_identity(model_dir, root / "inference-server-status.json"),
            }
            document = json.dumps(manifest, indent=2, sort_keys=True).encode("utf-8")
            _add(archive, MANIFEST, io.BytesIO(document), len(document), moment.timestamp())
        os.chmod(partial, 0o600)
        stamp = moment.strftime("%Y%m%dT%H%M%SZ")
        final, counter = dest / f"{PREFIX}{stamp}{SUFFIX}", 0
        while final.exists():
            counter += 1
            final = dest / f"{PREFIX}{stamp}-{counter}{SUFFIX}"
        os.replace(partial, final)
    except BaseException:
        Path(partial).unlink(missing_ok=True)
        raise
    removed = _prune(dest, keep, final)
    return {"archive": str(final), "files": len(entries), "bytes": total, "excluded": sorted(excluded),
            "skipped": sorted(skipped), "pruned": removed, "include_secrets": bool(include_secrets)}


def _safe_parts(name):
    path = PurePosixPath(name)
    parts = path.parts
    if (not parts or path.is_absolute() or "\\" in name or "\x00" in name
            or any(part in ("", ".", "..") or ":" in part for part in parts)):
        return None
    if parts[0] == "app" and len(parts) >= 2:
        return parts
    if parts[0] == "systemd" and len(parts) == 2:
        return parts
    return None


def _scan(archive_path, stage=None):
    """Read an archive once, checking every file against its manifest. With stage, also write the files there."""
    try:
        archive = tarfile.open(archive_path, mode="r:gz")
    except (OSError, tarfile.TarError, EOFError) as exc:
        raise BackupError(f"Not a readable backup archive: {exc}") from exc
    seen, manifest_bytes = {}, None
    with archive, tempfile.TemporaryDirectory(prefix=".northstar-verify-") as scratch:
        try:
            for member in archive:
                if member.name == MANIFEST:
                    if not member.isreg() or member.size > MAX_MANIFEST or manifest_bytes is not None:
                        raise BackupError("The archive manifest is invalid.")
                    manifest_bytes = archive.extractfile(member).read()
                    continue
                parts = _safe_parts(member.name)
                database = member.name.endswith(".sqlite3")
                if parts is None or not member.isreg() or member.name in seen \
                        or member.size > (MAX_DATABASE if database else MAX_MEMBER):
                    raise BackupError(f"Unsafe or unexpected archive member: {member.name!r}")
                destinations = []
                if database:
                    checked = Path(scratch).joinpath(*parts)
                    checked.parent.mkdir(parents=True, exist_ok=True)
                    destinations.append(checked)
                if stage is not None:
                    target = Path(stage).joinpath(*parts)
                    target.parent.mkdir(parents=True, exist_ok=True)
                    destinations.append(target)
                seen[member.name] = _copy(archive.extractfile(member), *destinations)
                if database:
                    _integrity(checked)
                    checked.unlink()
        except (tarfile.TarError, EOFError, gzip.BadGzipFile, zlib.error) as exc:
            raise BackupError(f"The archive is damaged: {exc}") from exc
    if manifest_bytes is None:
        raise BackupError("The archive has no manifest.")
    try:
        manifest = json.loads(manifest_bytes)
        listed = {row["path"]: (row["size"], row["sha256"]) for row in manifest["files"]}
    except (ValueError, KeyError, TypeError) as exc:
        raise BackupError("The archive manifest is invalid.") from exc
    if manifest.get("format") != FORMAT:
        raise BackupError(f"Unsupported backup format: {manifest.get('format')!r}")
    for name in sorted(set(listed) | set(seen)):
        if name not in seen:
            raise BackupError(f"Missing from the archive: {name}")
        if name not in listed:
            raise BackupError(f"Not listed in the manifest: {name}")
        if tuple(listed[name]) != seen[name]:
            raise BackupError(f"Checksum mismatch: {name}")
    return manifest


def verify(archive_path):
    manifest = _scan(archive_path)
    return {"created": manifest["created"], "files": len(manifest["files"]),
            "databases": sum(row["kind"] == "database" for row in manifest["files"]),
            "include_secrets": manifest["include_secrets"], "excluded": manifest["excluded"],
            "units": manifest.get("units", []), "model": manifest["model"]}


def restore(archive_path, target, overwrite=False):
    """Restore into target after verifying the whole archive. Existing files are never replaced unless overwrite."""
    manifest = _scan(archive_path)
    target = Path(target).expanduser()
    fresh = not target.exists()
    target.mkdir(parents=True, exist_ok=True)
    if fresh:
        os.chmod(target, 0o700)
    base = target.resolve()
    plan = []
    for row in manifest["files"]:
        parts = _safe_parts(row["path"])
        relative = Path(*parts[1:]) if parts[0] == "app" else Path("systemd", parts[1])
        destination = base / relative
        if base not in destination.resolve().parents:
            raise BackupError(f"Refusing to write outside the target: {row['path']}")
        plan.append((row["path"], parts, destination))
    conflicts = [str(destination.relative_to(base)) for _, _, destination in plan if destination.exists()]
    if conflicts and not overwrite:
        raise BackupError("Restore would replace existing files (use --overwrite after stopping the services): "
                          + ", ".join(conflicts[:8]) + (" ..." if len(conflicts) > 8 else ""))
    stage = Path(tempfile.mkdtemp(prefix=".northstar-restore-", dir=base))
    try:
        _scan(archive_path, stage)
        for _, parts, destination in plan:
            staged = stage.joinpath(*parts)
            destination.parent.mkdir(parents=True, exist_ok=True)
            if destination.suffix == ".sqlite3":
                for extra in ("-wal", "-shm"):  # a stale journal would be replayed onto the restored database
                    Path(str(destination) + extra).unlink(missing_ok=True)
            os.replace(staged, destination)
            os.chmod(destination, 0o600)
    finally:
        shutil.rmtree(stage, ignore_errors=True)
    return {"target": str(base), "files": len(plan), "replaced": len(conflicts),
            "units": sorted(row["path"].split("/", 1)[1] for row in manifest["files"] if row["kind"] == "unit"),
            "enable": sorted(row["unit"] for row in manifest.get("units", []) if row.get("enabled_in")),
            "excluded": manifest["excluded"], "include_secrets": manifest["include_secrets"]}


def status(dest=DEFAULT_DEST, max_age_hours=48, now=None):
    dest = Path(dest).expanduser()
    archives = sorted(dest.glob(f"{PREFIX}*{SUFFIX}")) if dest.is_dir() else []
    if not archives:
        return {"ok": False, "archive": None, "age_hours": None, "reason": "No backup has been made yet."}
    newest = archives[-1]
    age = (_utc(now).timestamp() - newest.stat().st_mtime) / 3600
    return {"ok": age <= max_age_hours, "archive": newest.name, "age_hours": round(age, 1), "count": len(archives),
            "reason": None if age <= max_age_hours else f"The newest backup is {age:.0f} hours old."}


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    commands = parser.add_subparsers(dest="command", required=True)
    make = commands.add_parser("backup")
    make.add_argument("--dest", default=str(DEFAULT_DEST))
    make.add_argument("--include-secrets", action="store_true")
    make.add_argument("--keep", type=int, default=14)
    check = commands.add_parser("verify")
    check.add_argument("archive")
    back = commands.add_parser("restore")
    back.add_argument("archive")
    back.add_argument("--target", required=True)
    back.add_argument("--overwrite", action="store_true")
    state = commands.add_parser("status")
    state.add_argument("--dest", default=str(DEFAULT_DEST))
    state.add_argument("--max-age-hours", type=float, default=48)
    args = parser.parse_args(argv)
    try:
        if args.command == "backup":
            result = backup(dest=args.dest, include_secrets=args.include_secrets, keep=args.keep)
        elif args.command == "verify":
            result = verify(args.archive)
        elif args.command == "restore":
            result = restore(args.archive, args.target, args.overwrite)
        else:
            result = status(args.dest, args.max_age_hours)
            print(json.dumps(result, indent=2))
            return 0 if result["ok"] else 1
    except BackupError as exc:
        print(f"Backup problem: {exc}", file=sys.stderr)
        return 1
    print(json.dumps(result, indent=2))
    return 0


if __name__ == "__main__":
    sys.exit(main())
