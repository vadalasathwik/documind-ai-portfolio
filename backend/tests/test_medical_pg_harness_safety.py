from __future__ import annotations

import json

import pytest

from medical_pg_harness import (
    HarnessSafetyError,
    PgTestTarget,
    load_target,
    validate_cleanup_identity,
    validate_database_snapshot,
    validate_directory_marker,
    validate_disposable_database_name,
    validate_loopback_endpoint,
    is_loopback_address,
)


def _target(tmp_path) -> PgTestTarget:
    root = tmp_path / "owned"
    return PgTestTarget(
        run_root=root,
        marker_path=root / "ownership.json",
        runtime_url="postgresql://documind_app:synthetic@127.0.0.1:56123/documind_test_661h_0123456789ab",
        migration_url="postgresql://documind_migrator:synthetic@127.0.0.1:56123/documind_test_661h_0123456789ab",
        admin_url="postgresql://postgres:synthetic@127.0.0.1:56123/postgres",
        data_dir=root / "runtime",
        storage_dir=root / "runtime" / "documents",
        personal_data_dir=tmp_path / "protected-not-created",
        personal_database_name="documind_phase3",
        run_id="0123456789abcdef0123456789abcdef",
        pgdata=root / "cluster",
        socket_dir=root / "socket",
        port=56123,
        pg_ctl=tmp_path / "pg_ctl",
        pg_config=tmp_path / "pg_config",
        database_name="documind_test_661h_0123456789ab",
        runtime_role="documind_app",
        migration_role="documind_migrator",
        database_oid=73421,
        cluster_system_identifier="7823456789012345678",
    )


def _snapshot(target: PgTestTarget) -> dict[str, object]:
    return {
        "database": target.database_name, "schema": "public", "role": target.runtime_role,
        "superuser": False, "bypass_rls": False, "server_address": "127.0.0.1",
        "server_port": target.port, "database_oid": str(target.database_oid),
        "cluster_system_identifier": target.cluster_system_identifier,
        "ownership": {
            "run_id": target.run_id, "database_name": target.database_name,
            "database_oid": target.database_oid,
            "cluster_system_identifier": target.cluster_system_identifier,
        },
        "schema_migrations_exists": False, "application_tables": [],
    }


def test_missing_opt_in_does_not_enable_postgres_target():
    assert load_target({}) is None


def test_missing_required_configuration_fails_before_any_connection():
    with pytest.raises(HarnessSafetyError, match="configuration is incomplete"):
        load_target({"DOCUMIND_RUN_PG_INTEGRATION": "1"})


def test_missing_outage_configuration_fails_in_initial_preflight():
    environment = {"DOCUMIND_RUN_PG_INTEGRATION": "1"}
    with pytest.raises(HarnessSafetyError, match="DOCUMIND_TEST_PG_CTL"):
        load_target({**environment, **{key: "present" for key in (
            "DOCUMIND_TEST_RUN_ROOT", "DOCUMIND_TEST_CLUSTER_MARKER", "DOCUMIND_TEST_DATABASE_URL",
            "DOCUMIND_TEST_MIGRATION_URL", "DOCUMIND_TEST_PG_ADMIN_URL", "DOCUMIND_TEST_DATA_DIR",
            "DOCUMIND_TEST_STORAGE_DIR", "DOCUMIND_TEST_PERSONAL_DATA_DIR",
            "DOCUMIND_TEST_PERSONAL_DATABASE_NAME", "DOCUMIND_TEST_RUN_ID", "DOCUMIND_TEST_PGDATA",
            "DOCUMIND_TEST_PGSOCKET", "DOCUMIND_TEST_PGPORT", "DOCUMIND_TEST_PG_CONFIG",
        )}})


def test_marked_runtime_storage_and_cluster_directories_are_required(tmp_path):
    target = _target(tmp_path)
    for directory in (target.run_root, target.pgdata, target.socket_dir, target.data_dir, target.storage_dir):
        directory.mkdir(parents=True, mode=0o700, exist_ok=True)
        directory.chmod(0o700)
    values = {
        "format": "documind-medical-pg-test-v1", "run_id": target.run_id,
        "run_root": str(target.run_root), "pgdata": str(target.pgdata),
        "socket_dir": str(target.socket_dir), "port": target.port,
        "database_name": target.database_name, "database_oid": target.database_oid,
        "cluster_system_identifier": target.cluster_system_identifier,
        "data_dir": str(target.data_dir), "storage_dir": str(target.storage_dir),
    }
    target.marker_path.write_text(json.dumps(values), encoding="utf-8")
    (target.marker_path).chmod(0o600)
    runtime_marker = {"runtime_environment": "testing", "workspace_id": "synthetic-id",
                      "test_run_id": target.run_id}
    (target.data_dir / ".documind-runtime.json").write_text(
        json.dumps(runtime_marker), encoding="utf-8")
    (target.data_dir / ".documind-runtime.json").chmod(0o600)
    storage_marker = {"format": "documind-test-storage-v1", "run_id": target.run_id,
                      "directory": str(target.storage_dir)}
    storage_path = target.storage_dir / ".documind-test-storage.json"
    storage_path.write_text(json.dumps(storage_marker), encoding="utf-8")
    storage_path.chmod(0o600)
    cluster_marker = {
        "format": "documind-test-cluster-v1", "run_id": target.run_id,
        "cluster_system_identifier": target.cluster_system_identifier,
        "database_name": target.database_name, "database_oid": target.database_oid,
        "port": target.port,
    }
    cluster_path = target.pgdata / ".documind-test-cluster.json"
    cluster_path.write_text(json.dumps(cluster_marker), encoding="utf-8")
    cluster_path.chmod(0o600)

    assert validate_directory_marker(target)[1] == runtime_marker
    runtime_marker["test_run_id"] = "another-run"
    (target.data_dir / ".documind-runtime.json").write_text(
        json.dumps(runtime_marker), encoding="utf-8")
    with pytest.raises(HarnessSafetyError, match="SQLite runtime ownership"):
        validate_directory_marker(target)


def test_non_loopback_target_is_rejected():
    with pytest.raises(HarnessSafetyError, match="loopback"):
        validate_loopback_endpoint("192.0.2.10", 56123, 56123)


@pytest.mark.parametrize("address", ["127.0.0.1", "127.0.0.1/32", "::1", "::ffff:127.0.0.1"])
def test_loopback_ip_forms_are_accepted(address):
    assert is_loopback_address(address)


@pytest.mark.parametrize("address", [None, "192.0.2.1", "::ffff:192.0.2.1"])
def test_non_loopback_or_missing_server_address_is_rejected(address):
    assert not is_loopback_address(address)


def test_wrong_or_protected_database_identity_is_rejected(tmp_path):
    target = _target(tmp_path)
    snapshot = _snapshot(target)
    snapshot["database"] = "documind_phase3"
    with pytest.raises(HarnessSafetyError, match="database identity"):
        validate_database_snapshot(snapshot, target, "runtime")
    with pytest.raises(HarnessSafetyError, match="unique Phase"):
        validate_disposable_database_name("documind_dev_manual_review", "documind_phase3")


@pytest.mark.parametrize(("field", "value"), [
    ("superuser", True), ("bypass_rls", True), ("role", "unexpected_role"),
])
def test_privileged_or_incorrect_roles_are_rejected(tmp_path, field, value):
    target = _target(tmp_path)
    snapshot = _snapshot(target)
    snapshot[field] = value
    with pytest.raises(HarnessSafetyError, match="role"):
        validate_database_snapshot(snapshot, target, "runtime")


@pytest.mark.parametrize("ownership", [None, {}, {"run_id": "different-run"}])
def test_missing_or_mismatched_database_marker_is_rejected(tmp_path, ownership):
    target = _target(tmp_path)
    snapshot = _snapshot(target)
    snapshot["ownership"] = ownership
    with pytest.raises(HarnessSafetyError, match="ownership"):
        validate_database_snapshot(snapshot, target, "runtime")


@pytest.mark.parametrize(("field", "value"), [
    ("schema_migrations_exists", True), ("application_tables", ["unexpected_table"]),
])
def test_preexisting_database_contents_are_rejected(tmp_path, field, value):
    target = _target(tmp_path)
    snapshot = _snapshot(target)
    snapshot[field] = value
    with pytest.raises(HarnessSafetyError, match="not fresh"):
        validate_database_snapshot(snapshot, target, "runtime")


def test_wrong_cluster_system_identifier_and_database_oid_are_rejected(tmp_path):
    target = _target(tmp_path)
    snapshot = _snapshot(target)
    snapshot["cluster_system_identifier"] = "123"
    with pytest.raises(HarnessSafetyError, match="different PostgreSQL cluster"):
        validate_database_snapshot(snapshot, target, "runtime")
    snapshot = _snapshot(target)
    snapshot["database_oid"] = "8"
    with pytest.raises(HarnessSafetyError, match="database OID"):
        validate_database_snapshot(snapshot, target, "runtime")


def test_cleanup_refuses_unrelated_resource(tmp_path):
    root = tmp_path / "unrelated"
    root.mkdir()
    marker = {"run_id": "different", "run_root": str(root)}
    with pytest.raises(HarnessSafetyError, match="exact task-owned"):
        validate_cleanup_identity(root, root, "0123456789abcdef0123456789abcdef", marker)
