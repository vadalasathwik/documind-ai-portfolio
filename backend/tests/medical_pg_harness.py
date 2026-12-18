"""Fail-closed identity and ownership checks for the disposable Medical PG suite."""

from __future__ import annotations

import ipaddress
import json
import os
import re
import stat
from dataclasses import dataclass
from pathlib import Path
from urllib.parse import unquote, urlsplit

RUN_ID = re.compile(r"^[0-9a-f]{32}$")
DATABASE_ID = re.compile(r"^documind_test_661h_[0-9a-f]{12}$")
REQUIRED = (
    "DOCUMIND_TEST_RUN_ROOT", "DOCUMIND_TEST_CLUSTER_MARKER", "DOCUMIND_TEST_DATABASE_URL",
    "DOCUMIND_TEST_MIGRATION_URL", "DOCUMIND_TEST_PG_ADMIN_URL", "DOCUMIND_TEST_DATA_DIR",
    "DOCUMIND_TEST_STORAGE_DIR", "DOCUMIND_TEST_PERSONAL_DATA_DIR",
    "DOCUMIND_TEST_PERSONAL_DATABASE_NAME", "DOCUMIND_TEST_RUN_ID", "DOCUMIND_TEST_PGDATA",
    "DOCUMIND_TEST_PGSOCKET", "DOCUMIND_TEST_PGPORT", "DOCUMIND_TEST_PG_CTL",
    "DOCUMIND_TEST_PG_CONFIG",
)


class HarnessSafetyError(ValueError):
    """A configured integration target failed its safety preflight."""


@dataclass(frozen=True)
class PgTestTarget:
    run_root: Path
    marker_path: Path
    runtime_url: str
    migration_url: str
    admin_url: str
    data_dir: Path
    storage_dir: Path
    personal_data_dir: Path
    personal_database_name: str
    run_id: str
    pgdata: Path
    socket_dir: Path
    port: int
    pg_ctl: Path
    pg_config: Path
    database_name: str
    runtime_role: str
    migration_role: str
    database_oid: int
    cluster_system_identifier: str


def load_target(environ: dict[str, str] | os._Environ[str] | None = None) -> PgTestTarget | None:
    values = os.environ if environ is None else environ
    if values.get("DOCUMIND_RUN_PG_INTEGRATION") != "1":
        return None
    missing = [name for name in REQUIRED if not values.get(name)]
    if missing:
        raise HarnessSafetyError("integration configuration is incomplete: " + ", ".join(missing))

    run_root = Path(values["DOCUMIND_TEST_RUN_ROOT"])
    marker_path = Path(values["DOCUMIND_TEST_CLUSTER_MARKER"])
    pgdata = Path(values["DOCUMIND_TEST_PGDATA"])
    socket_dir = Path(values["DOCUMIND_TEST_PGSOCKET"])
    data_dir = Path(values["DOCUMIND_TEST_DATA_DIR"])
    storage_dir = Path(values["DOCUMIND_TEST_STORAGE_DIR"])
    pg_ctl = Path(values["DOCUMIND_TEST_PG_CTL"])
    pg_config = Path(values["DOCUMIND_TEST_PG_CONFIG"])
    run_id = values["DOCUMIND_TEST_RUN_ID"]
    if not RUN_ID.fullmatch(run_id):
        raise HarnessSafetyError("test run identity is malformed")
    if not run_root.is_absolute() or run_root.parent != Path("/private/tmp"):
        raise HarnessSafetyError("test run root must be a direct child of /private/tmp")
    if marker_path != run_root / "ownership.json" or pgdata != run_root / "cluster":
        raise HarnessSafetyError("cluster marker or PostgreSQL data directory is not the exact run-owned path")
    if socket_dir != run_root / "socket" or data_dir != run_root / "runtime":
        raise HarnessSafetyError("socket or runtime data directory is not the exact run-owned path")
    if storage_dir != data_dir / "documents":
        raise HarnessSafetyError("file storage directory is not the runtime-owned documents directory")
    if pgdata.is_symlink() or socket_dir.is_symlink() or data_dir.is_symlink() or storage_dir.is_symlink():
        raise HarnessSafetyError("test resource path contains a symbolic link")
    try:
        port = int(values["DOCUMIND_TEST_PGPORT"])
    except ValueError as exc:
        raise HarnessSafetyError("test PostgreSQL port is invalid") from exc
    if not 1024 <= port <= 65535 or port in {5432, 55432, 55439, 55449, 55450, 56421}:
        raise HarnessSafetyError("test PostgreSQL port is protected or outside the unprivileged range")
    if not pg_ctl.is_absolute() or not pg_config.is_absolute() or not pg_ctl.is_file() or not pg_config.is_file():
        raise HarnessSafetyError("PostgreSQL lifecycle tools are not verified absolute files")

    runtime = _parse_url(values["DOCUMIND_TEST_DATABASE_URL"], "runtime")
    migration = _parse_url(values["DOCUMIND_TEST_MIGRATION_URL"], "migration")
    admin = _parse_url(values["DOCUMIND_TEST_PG_ADMIN_URL"], "cluster admin")
    database_name = runtime["database"]
    validate_disposable_database_name(database_name, values["DOCUMIND_TEST_PERSONAL_DATABASE_NAME"])
    if (migration["database"] != database_name or admin["database"] != "postgres"
            or admin["username"] != "postgres"):
        raise HarnessSafetyError("runtime, migration, or cluster-admin database identity is inconsistent")
    if {runtime["username"], migration["username"]} != {"documind_app", "documind_migrator"}:
        raise HarnessSafetyError("dedicated runtime and migration roles are required")
    if runtime["username"] == migration["username"]:
        raise HarnessSafetyError("runtime and migration roles must be different")
    for endpoint in (runtime, migration, admin):
        validate_loopback_endpoint(str(endpoint["host"]), int(endpoint["port"]), port)
    if unquote(urlsplit(values["DOCUMIND_TEST_DATABASE_URL"]).password or "") == "":
        raise HarnessSafetyError("runtime credential is missing")
    if unquote(urlsplit(values["DOCUMIND_TEST_MIGRATION_URL"]).password or "") == "":
        raise HarnessSafetyError("migration credential is missing")
    if unquote(urlsplit(values["DOCUMIND_TEST_PG_ADMIN_URL"]).password or "") == "":
        raise HarnessSafetyError("ephemeral cluster-admin credential is missing")
    personal_database_name = values["DOCUMIND_TEST_PERSONAL_DATABASE_NAME"]
    personal_data_dir = Path(values["DOCUMIND_TEST_PERSONAL_DATA_DIR"])
    if (not personal_database_name.strip() or database_name == personal_database_name
            or not personal_data_dir.is_absolute() or personal_data_dir.is_symlink()
            or personal_data_dir.resolve(strict=False) != personal_data_dir
            or personal_data_dir in data_dir.parents or data_dir in personal_data_dir.parents):
        raise HarnessSafetyError("protected-runtime guard configuration is invalid")
    run_marker = _read_marker(marker_path)
    system_id = run_marker.get("cluster_system_identifier")
    try:
        database_oid = int(run_marker["database_oid"])
    except (KeyError, TypeError, ValueError) as exc:
        raise HarnessSafetyError("cluster marker is missing its database identity") from exc
    if (run_marker.get("format") != "documind-medical-pg-test-v1"
            or run_marker.get("run_id") != run_id
            or run_marker.get("database_name") != database_name
            or not isinstance(system_id, str) or not system_id.isdigit() or database_oid <= 0):
        raise HarnessSafetyError("cluster ownership marker does not match this test run")
    if not (run_root / "runtime").resolve().is_relative_to(run_root.resolve()):
        raise HarnessSafetyError("runtime directory resolves outside the owned test root")

    return PgTestTarget(run_root, marker_path, values["DOCUMIND_TEST_DATABASE_URL"],
                      values["DOCUMIND_TEST_MIGRATION_URL"], values["DOCUMIND_TEST_PG_ADMIN_URL"],
                      data_dir, storage_dir, personal_data_dir, personal_database_name, run_id,
                      pgdata, socket_dir, port, pg_ctl, pg_config, database_name,
                      runtime["username"], migration["username"], database_oid, system_id)


def _parse_url(value: str, label: str) -> dict[str, str | int]:
    parsed = urlsplit(value)
    if parsed.scheme not in {"postgres", "postgresql"} or not parsed.hostname or not parsed.port or not parsed.username:
        raise HarnessSafetyError(f"{label} URL is malformed")
    if parsed.query or parsed.fragment:
        raise HarnessSafetyError(f"{label} URL has unsupported parameters")
    return {"host": parsed.hostname, "port": parsed.port,
            "username": unquote(parsed.username), "database": parsed.path.lstrip("/")}


def validate_loopback_endpoint(host: str, port: int, expected_port: int) -> None:
    if not _is_loopback_host(host) or port != expected_port:
        raise HarnessSafetyError("PostgreSQL endpoint is not the expected loopback listener")


def is_loopback_address(address: str | None) -> bool:
    """Accept only IP loopback addresses, including IPv4-mapped IPv6 forms."""
    if address is None:
        return False
    try:
        parsed = (ipaddress.ip_interface(address).ip if "/" in address
                  else ipaddress.ip_address(address))
        return parsed.is_loopback or bool(
            isinstance(parsed, ipaddress.IPv6Address)
            and parsed.ipv4_mapped
            and parsed.ipv4_mapped.is_loopback
        )
    except ValueError:
        return False


def _is_loopback_host(host: str) -> bool:
    return host.lower() == "localhost" or is_loopback_address(host)


def validate_disposable_database_name(database_name: str, protected_name: str) -> None:
    if database_name == protected_name or not DATABASE_ID.fullmatch(database_name):
        raise HarnessSafetyError("database name is not a unique Phase 6.6.1-H test target")


def validate_directory_marker(target: PgTestTarget) -> tuple[dict[str, str], dict[str, str]]:
    manifest = _read_marker(target.marker_path)
    expected = {
        "format": "documind-medical-pg-test-v1", "run_id": target.run_id,
        "run_root": str(target.run_root), "pgdata": str(target.pgdata),
        "socket_dir": str(target.socket_dir), "port": target.port,
        "database_name": target.database_name, "data_dir": str(target.data_dir),
        "storage_dir": str(target.storage_dir),
    }
    if any(manifest.get(key) != value for key, value in expected.items()):
        raise HarnessSafetyError("test ownership marker does not match configured resource identities")
    runtime_marker_path = target.data_dir / ".documind-runtime.json"
    runtime_marker = _read_marker(runtime_marker_path)
    if (runtime_marker.get("runtime_environment") != "testing"
            or not isinstance(runtime_marker.get("workspace_id"), str)
            or runtime_marker.get("test_run_id") != target.run_id):
        raise HarnessSafetyError("SQLite runtime ownership marker is missing or mismatched")
    storage_marker = _read_marker(target.storage_dir / ".documind-test-storage.json")
    if storage_marker != {"format": "documind-test-storage-v1", "run_id": target.run_id,
                          "directory": str(target.storage_dir)}:
        raise HarnessSafetyError("file-storage ownership marker is missing or mismatched")
    cluster_marker = _read_marker(target.pgdata / ".documind-test-cluster.json")
    expected_cluster = {
        "format": "documind-test-cluster-v1", "run_id": target.run_id,
        "cluster_system_identifier": target.cluster_system_identifier,
        "database_name": target.database_name, "database_oid": target.database_oid,
        "port": target.port,
    }
    if cluster_marker != expected_cluster:
        raise HarnessSafetyError("PostgreSQL data-directory ownership marker is missing or mismatched")
    for path in (target.run_root, target.pgdata, target.socket_dir, target.data_dir, target.storage_dir):
        if not path.is_dir() or path.is_symlink():
            raise HarnessSafetyError("an owned test directory is missing or symbolic")
        if stat.S_IMODE(path.stat().st_mode) & 0o077:
            raise HarnessSafetyError("test resource directories must not be group/world accessible")
    return manifest, runtime_marker


def _read_marker(path: Path) -> dict[str, str]:
    if path.is_symlink() or not path.is_file():
        raise HarnessSafetyError("required test ownership marker is missing or symbolic")
    if stat.S_IMODE(path.stat().st_mode) & 0o077:
        raise HarnessSafetyError("test ownership marker permissions are too broad")
    try:
        value = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, UnicodeError, json.JSONDecodeError) as exc:
        raise HarnessSafetyError("test ownership marker is unreadable") from exc
    if not isinstance(value, dict):
        raise HarnessSafetyError("test ownership marker has an invalid structure")
    return value


def validate_database_snapshot(snapshot: dict[str, object], target: PgTestTarget, role: str) -> None:
    expected_role = target.runtime_role if role == "runtime" else target.migration_role
    if snapshot.get("database") != target.database_name or snapshot.get("schema") != "public":
        raise HarnessSafetyError(f"{role} database identity does not match the disposable target")
    if snapshot.get("role") != expected_role or snapshot.get("superuser") is not False or snapshot.get("bypass_rls") is not False:
        raise HarnessSafetyError(f"{role} PostgreSQL role is not the required dedicated least-privilege role")
    if not is_loopback_address(snapshot.get("server_address")) or snapshot.get("server_port") != target.port:
        raise HarnessSafetyError("PostgreSQL server is not listening on the expected loopback address/port")
    marker = snapshot.get("ownership")
    if not isinstance(marker, dict):
        raise HarnessSafetyError("database ownership identity is absent")
    expected = {
        "run_id": target.run_id, "database_name": target.database_name,
        "database_oid": target.database_oid, "cluster_system_identifier": target.cluster_system_identifier,
    }
    if (marker.get("run_id") != expected["run_id"]
            or marker.get("database_name") != expected["database_name"]
            or str(marker.get("database_oid")) != str(expected["database_oid"])
            or str(marker.get("cluster_system_identifier")) != str(expected["cluster_system_identifier"])):
        raise HarnessSafetyError("database ownership identity does not match this run and cluster")
    if str(snapshot.get("database_oid")) != str(target.database_oid):
        raise HarnessSafetyError("database OID does not match its ownership marker")
    if snapshot.get("cluster_system_identifier") != target.cluster_system_identifier:
        raise HarnessSafetyError("database belongs to a different PostgreSQL cluster")
    if snapshot.get("schema_migrations_exists") is not False or snapshot.get("application_tables") != []:
        raise HarnessSafetyError("disposable database is not fresh; refusing migration or test writes")


def validate_cleanup_identity(root: Path, expected_root: Path, run_id: str, marker: dict[str, object]) -> None:
    if root != expected_root or root.parent != Path("/private/tmp") or root.is_symlink():
        raise HarnessSafetyError("refusing cleanup outside the exact task-owned temporary root")
    if marker.get("run_id") != run_id or marker.get("run_root") != str(root):
        raise HarnessSafetyError("refusing cleanup: resource marker does not establish task ownership")


def protected_database_name(target: PgTestTarget) -> bool:
    return target.database_name == target.personal_database_name or not DATABASE_ID.fullmatch(target.database_name)
