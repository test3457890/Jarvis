"""Opt-in metadata-only reference notices for an external desktop sync client.

Jarvis performs local writes only. A notice is not an importable pack or trusted
approval. No account credentials, reference files, scope, chat or records travel.
"""
import argparse
import hashlib
import json
import os
from pathlib import Path
import tempfile

from . import config, reference

CONSENT_VERSION = 2
MAX_FOLDERS = 3


def _canonical(value):
    return json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=True).encode("ascii")


def _digest(value):
    return hashlib.sha256(_canonical(value)).hexdigest()


def _regular_folder(folder):
    target = Path(folder).expanduser().absolute()
    for part in (target, *target.parents):
        if part.is_symlink() or getattr(part, "is_junction", lambda: False)():
            raise ValueError("Sync folder and ancestors must not be links or junctions.")
    if not target.is_dir():
        raise ValueError("Choose an existing folder dedicated to reference notices.")
    target = target.resolve(strict=True)
    app = config.APP_DIR.resolve()
    if target == app or target in app.parents or app in target.parents:
        raise ValueError("Use a dedicated notice folder outside Jarvis application data.")
    return target


def _settings_path():
    return config.APP_DIR / "reference-notice-sync.json"


def _settings():
    path = _settings_path()
    if path.is_symlink():
        raise ValueError("Sync settings must not be a link.")
    if not path.exists():
        return None
    if not path.is_file() or path.stat().st_size > 8192:
        raise ValueError("Invalid sync settings.")
    value = json.loads(path.read_text(encoding="utf-8"))
    if (not isinstance(value, dict) or set(value) != {"consent_version", "folders"}
            or type(value["consent_version"]) is not int or value["consent_version"] != CONSENT_VERSION
            or not isinstance(value["folders"], list) or not 1 <= len(value["folders"]) <= MAX_FOLDERS
            or any(not isinstance(folder, str) for folder in value["folders"])):
        raise ValueError("Invalid or outdated sync consent; disable and review again.")
    return value


def _save_settings(settings):
    path = _settings_path()
    if path.is_symlink():
        raise ValueError("Sync settings must not be a link.")
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=path.parent, prefix=".reference-notice-")
    try:
        with os.fdopen(fd, "wb") as stream:
            stream.write(_canonical(settings))
        os.replace(tmp, path)
    finally:
        if os.path.exists(tmp):
            os.unlink(tmp)


def _notice():
    # Validate the actual active global snapshot; never copy private manifest or contents.
    state = reference._load()
    snap = state["active"].get("")
    if not snap:
        raise ValueError("Activate an independently approved global reference first.")
    reference.validate(snap)
    if snap["scope"]:
        raise ValueError("Protected scopes cannot publish notices.")
    pack = snap["pack"]
    return {
        "schema_version": 1,
        "kind": "untrusted-reference-revision-notice",
        "revision": pack["reference_revision"],
        "version": pack["reference_version"],
        "expires": pack["expires_at"],
        "instruction": "Verify the revision independently using the authorized source. This is not an approval or permission grant.",
    }


def _folders(folders):
    if isinstance(folders, (str, Path)):
        folders = [folders]
    if not isinstance(folders, (list, tuple)) or not 1 <= len(folders) <= MAX_FOLDERS:
        raise ValueError("Choose one to three dedicated folders.")
    targets = [_regular_folder(folder) for folder in folders]
    for i, target in enumerate(targets):
        if any(target == other or target in other.parents or other in target.parents for other in targets[:i]):
            raise ValueError("Sync folders must be distinct and not nested.")
    return [str(target) for target in targets]


def preview(folders):
    consent = {"consent_version": CONSENT_VERSION, "folders": _folders(folders)}
    notice = _notice()
    return {
        "consent": consent, "notice": notice,
        "automatic": "Publish global revision notices after future explicit CLI activations and rollbacks. External sync client is separate.",
        "approval_digest": _digest({"consent": consent, "notice": notice}),
    }


def _publish(folder, notice):
    target = _regular_folder(folder)
    raw = _canonical(notice)
    path = target / f"jarvis-notice-{_digest(notice)}.json"
    if path.exists() or path.is_symlink():
        if path.is_symlink() or not path.is_file() or path.stat().st_size != len(raw):
            raise ValueError("Existing notice has unexpected contents; no overwrite.")
        if path.read_bytes() != raw:
            raise ValueError("Existing notice differs; no overwrite.")
        return path.name
    # Exclusive creation avoids overwriting unrelated files. Other clients must verify
    # independently, including if they observe an incomplete or conflicting copy.
    with path.open("xb") as stream:
        stream.write(raw)
    return path.name


def _publish_all(folders, notice):
    results = []
    # Each folder is independent. An unavailable provider must not stop the others.
    for folder in folders:
        try:
            results.append({"folder": folder, "notice": _publish(folder, notice), "local_written": True})
        except (OSError, ValueError) as exc:
            results.append({"folder": folder, "local_written": False, "error": str(exc)})
    return results


def enable(folders, approval, cfg):
    if cfg.get("lockdown"):
        raise PermissionError("Reference publication is blocked during Lockdown.")
    review = preview(folders)
    if approval != review["approval_digest"]:
        raise ValueError("Sync opt-in requires the exact preview digest.")
    results = _publish_all(review["consent"]["folders"], review["notice"])
    if not all(row["local_written"] for row in results):
        # Some approved notices may already have been written. Existing consent remains
        # unchanged until the complete initial publish succeeds.
        raise ValueError("Initial publication incomplete; consent unchanged. " + json.dumps(results))
    _save_settings(review["consent"])
    return results


def after_activation(scope, cfg):
    """Only called after approved CLI activation or rollback, never from a watcher."""
    if scope or cfg.get("lockdown"):
        return None
    settings = _settings()
    if settings is None:
        return None
    return _publish_all(settings["folders"], _notice())


def disable():
    path = _settings_path()
    if path.is_symlink():
        raise ValueError("Sync settings must not be a link.")
    path.unlink(missing_ok=True)


def cli(argv):
    p = argparse.ArgumentParser(prog="jarvis reference-sync", description=__doc__)
    commands = p.add_subparsers(dest="operation", required=True)
    for name in ("preview", "enable"):
        cmd = commands.add_parser(name)
        cmd.add_argument("--folder", required=True, action="append", help="one to three existing dedicated notice folders")
        if name == "enable":
            cmd.add_argument("--approve", required=True)
    commands.add_parser("status")
    commands.add_parser("disable")
    args = p.parse_args(argv)
    try:
        if args.operation == "preview":
            print(json.dumps(preview(args.folder), indent=2))
        elif args.operation == "enable":
            print(json.dumps(enable(args.folder, args.approve, config.load()), indent=2))
            print("Future approved global CLI activations publish notices into the selected folders.")
            print("External desktop sync must be configured separately. No network request was made by Jarvis.")
        elif args.operation == "status":
            settings = _settings()
            print(json.dumps({"enabled": settings is not None, "settings": settings, "cloud_verified": False}, indent=2))
        elif args.operation == "disable":
            disable()
            print("Future publication disabled. Existing local/cloud copies are not deleted.")
        return 0
    except (ValueError, TypeError, KeyError, OSError, PermissionError) as exc:
        print(f"Reference sync blocked: {exc}")
        return 1
