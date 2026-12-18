"""Preflight and ownership guards for isolated runtime storage."""

import json
import os
import stat
import uuid
from datetime import UTC, datetime
from pathlib import Path

from .config import Settings, paths_overlap

MARKER_NAME = ".documind-runtime.json"
MARKER_VERSION = 1
MANAGED_NAMES = (
    "documents",
    "tmp",
    "documents.sqlite3",
    "documents.sqlite3-wal",
    "documents.sqlite3-shm",
)


class RuntimeSafetyError(ValueError):
    """Raised when startup could touch storage outside the selected runtime."""


def _reject_symlink(path: Path, label: str) -> None:
    current = Path(path.anchor)
    for part in path.parts[1:]:
        current = current / part
        try:
            mode = current.lstat().st_mode
        except FileNotFoundError:
            continue
        if stat.S_ISLNK(mode):
            raise RuntimeSafetyError(f"{label} contains a symbolic link")


def validate_runtime_workspace(settings: Settings) -> dict[str, str] | None:
    """Read-only preflight of the configured workspace and its ownership marker."""
    root = settings.data_dir
    _reject_symlink(root, "DATA_DIR")
    if settings.runtime_environment == "personal":
        return None
    if settings.personal_data_dir is None or paths_overlap(root, settings.personal_data_dir):
        raise RuntimeSafetyError("Synthetic workspace overlaps protected personal storage")
    for name in MANAGED_NAMES:
        _reject_symlink(root / name, f"DATA_DIR/{name}")
    marker_path = root / MARKER_NAME
    _reject_symlink(marker_path, "Runtime ownership marker")
    if marker_path.exists():
        try:
            marker = json.loads(marker_path.read_text(encoding="utf-8"))
        except (OSError, UnicodeError, json.JSONDecodeError) as exc:
            raise RuntimeSafetyError("Runtime ownership marker is unreadable; refusing startup") from exc
        if marker.get("marker_version") != MARKER_VERSION or marker.get("runtime_environment") != settings.runtime_environment or not isinstance(marker.get("workspace_id"), str):
            raise RuntimeSafetyError("Runtime ownership marker does not match this environment")
        return marker
    if root.exists():
        if any(root.iterdir()):
            raise RuntimeSafetyError("Existing non-empty synthetic DATA_DIR has no DocuMind ownership marker")
    return None


def prepare_runtime_workspace(settings: Settings, marker: dict[str, str] | None) -> dict[str, str] | None:
    """Create the guarded synthetic root/marker after all external preflight succeeds."""
    if settings.runtime_environment == "personal":
        return None
    root = settings.data_dir
    marker_path = root / MARKER_NAME
    if marker is not None:
        _reject_symlink(root, "DATA_DIR")
        _reject_symlink(marker_path, "Runtime ownership marker")
        try:
            current = json.loads(marker_path.read_text(encoding="utf-8"))
        except (OSError, UnicodeError, json.JSONDecodeError) as exc:
            raise RuntimeSafetyError("Runtime ownership marker changed during startup; refusing to continue") from exc
        if current != marker:
            raise RuntimeSafetyError("Runtime ownership marker changed during startup; refusing to continue")
        return marker
    root.mkdir(mode=0o700, parents=True, exist_ok=True)
    _reject_symlink(root, "DATA_DIR")
    if settings.personal_data_dir is None or paths_overlap(root.resolve(), settings.personal_data_dir):
        raise RuntimeSafetyError("Synthetic DATA_DIR resolved into protected personal storage")
    payload = {
        "marker_version": MARKER_VERSION,
        "runtime_environment": settings.runtime_environment,
        "workspace_id": uuid.uuid4().hex,
        "created_at": datetime.now(UTC).isoformat(),
    }
    flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL
    if hasattr(os, "O_NOFOLLOW"):
        flags |= os.O_NOFOLLOW
    try:
        descriptor = os.open(marker_path, flags, 0o600)
    except FileExistsError as exc:
        raise RuntimeSafetyError("Runtime marker appeared during startup; refusing to continue") from exc
    try:
        with os.fdopen(descriptor, "w", encoding="utf-8") as handle:
            json.dump(payload, handle, sort_keys=True)
            handle.write("\n")
            handle.flush()
            os.fsync(handle.fileno())
    except BaseException:
        marker_path.unlink(missing_ok=True)
        raise
    return payload


def validate_cleanup_root(settings: Settings, temp_root: Path) -> None:
    """Ensure cleanup can only address the validated runtime's exact temp folder."""
    expected_roots = {settings.data_dir / "tmp", settings.data_dir / "medical_tmp"}
    if temp_root not in expected_roots or paths_overlap(temp_root, settings.personal_data_dir or settings.data_dir) and settings.runtime_environment != "personal":
        raise RuntimeSafetyError("Temporary cleanup target is outside the selected runtime")
    _reject_symlink(settings.data_dir, "DATA_DIR")
    _reject_symlink(temp_root, "Temporary directory")
