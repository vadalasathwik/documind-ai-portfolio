from __future__ import annotations

import hashlib
from pathlib import Path

import pytest
import httpx
from fastapi.testclient import TestClient
from pydantic import ValidationError

from app.config import Settings
from app.documents.repository import DocumentRepository
from app.main import create_app
from app.runtime import MARKER_NAME, RuntimeSafetyError, prepare_runtime_workspace, validate_runtime_workspace
from runtime_test_helpers import make_test_settings


def test_runtime_mode_and_data_dir_are_required() -> None:
    with pytest.raises(ValidationError):
        Settings(_env_file=None, data_dir=Path("/private/tmp/no-runtime"), rag_enabled=False)
    with pytest.raises(ValidationError):
        Settings(_env_file=None, runtime_environment="testing", rag_enabled=False)
    with pytest.raises(ValidationError, match="RAG_ENABLED"):
        Settings(_env_file=None, runtime_environment="personal", data_dir=Path("/private/tmp/personal"))


def test_test_runtime_requires_separate_protected_personal_root() -> None:
    with pytest.raises(ValidationError, match="PERSONAL_DATA_DIR"):
        Settings(_env_file=None, runtime_environment="testing", data_dir=Path("/private/tmp/test-x"), rag_enabled=False)


def test_nonabsolute_and_symbolic_link_data_paths_are_rejected(tmp_path: Path) -> None:
    with pytest.raises(ValidationError, match="absolute"):
        make_test_settings(data_dir=Path("relative-data"))
    target = tmp_path / "target"
    target.mkdir()
    link = tmp_path / "escape"
    link.symlink_to(target, target_is_directory=True)
    with pytest.raises(ValidationError, match="symbolic links"):
        make_test_settings(data_dir=link)


def test_managed_path_symbolic_link_is_rejected_before_startup(tmp_path: Path) -> None:
    workspace = tmp_path / "synthetic"
    workspace.mkdir()
    marker = workspace / MARKER_NAME
    marker.write_text('{"marker_version": 1, "runtime_environment": "testing", "workspace_id": "synthetic"}', encoding="utf-8")
    protected = tmp_path / "protected"
    protected.mkdir()
    (protected / "sentinel.txt").write_text("synthetic protected sentinel", encoding="utf-8")
    (workspace / "documents").symlink_to(protected, target_is_directory=True)
    with pytest.raises(RuntimeSafetyError, match="symbolic link"):
        validate_runtime_workspace(make_test_settings(data_dir=workspace, personal_data_dir=protected))
    assert (protected / "sentinel.txt").read_text(encoding="utf-8") == "synthetic protected sentinel"


def test_development_or_testing_cannot_target_protected_root_or_parent(tmp_path: Path) -> None:
    protected = tmp_path / "protected"
    protected.mkdir()
    with pytest.raises(ValidationError, match="separate from protected"):
        make_test_settings(data_dir=protected, personal_data_dir=protected)
    with pytest.raises(ValidationError, match="separate from protected"):
        make_test_settings(data_dir=tmp_path, personal_data_dir=protected)


def test_database_runtime_identity_must_be_environment_specific() -> None:
    common = {
        "rag_enabled": True,
        "database_url": "postgresql://app:secret@127.0.0.1:55432/documind_personal",
        "database_migration_url": "postgresql://migrator:secret@127.0.0.1:55432/documind_personal",
    }
    with pytest.raises(ValidationError, match="documind_test"):
        make_test_settings(**common)
    with pytest.raises(ValidationError, match="same database"):
        make_test_settings(
            rag_enabled=True,
            database_url="postgresql://app:secret@127.0.0.1:55432/documind_test_a",
            database_migration_url="postgresql://migrator:secret@127.0.0.1:55432/documind_test_b",
        )
    with pytest.raises(ValidationError, match="PERSONAL_DATABASE_NAME"):
        make_test_settings(
            personal_database_name="documind_test_shared",
            rag_enabled=True,
            database_url="postgresql://app:secret@127.0.0.1:55432/documind_test_shared",
            database_migration_url="postgresql://migrator:secret@127.0.0.1:55432/documind_test_shared",
        )


def test_development_runtime_cannot_use_testing_database() -> None:
    protected = Path("/private/tmp/protected-personal-fixture")
    with pytest.raises(ValidationError, match="documind_dev"):
        make_test_settings(
            runtime_environment="development",
            data_dir=Path("/private/tmp/documind-dev-fixture"),
            personal_data_dir=protected,
            personal_database_name="documind_phase3",
            rag_enabled=True,
            database_url="postgresql://app:secret@127.0.0.1:55432/documind_test_fixture",
            database_migration_url="postgresql://migrator:secret@127.0.0.1:55432/documind_test_fixture",
        )


def test_rag_disabled_rejects_accidentally_inherited_database_urls() -> None:
    with pytest.raises(ValidationError, match="unset when RAG_ENABLED=false"):
        make_test_settings(database_url="postgresql://app:secret@127.0.0.1:55432/documind_personal")


def test_unmarked_nonempty_synthetic_workspace_fails_closed(tmp_path: Path) -> None:
    workspace = tmp_path / "synthetic"
    workspace.mkdir()
    (workspace / "sentinel.txt").write_text("synthetic sentinel", encoding="utf-8")
    settings = make_test_settings(data_dir=workspace)
    with pytest.raises(RuntimeSafetyError, match="non-empty"):
        validate_runtime_workspace(settings)


def test_new_synthetic_workspace_gets_an_environment_marker(tmp_path: Path) -> None:
    workspace = tmp_path / "synthetic"
    settings = make_test_settings(data_dir=workspace)
    marker = validate_runtime_workspace(settings)
    assert marker is None
    created = prepare_runtime_workspace(settings, marker)
    assert created and created["runtime_environment"] == "testing"
    assert validate_runtime_workspace(settings) == created


def test_cleanup_refuses_outside_target_without_touching_sentinel(tmp_path: Path) -> None:
    protected = tmp_path / "protected"
    protected.mkdir()
    sentinel = protected / "sentinel.txt"
    sentinel.write_text("do not modify", encoding="utf-8")
    before = hashlib.sha256(sentinel.read_bytes()).hexdigest()
    settings = make_test_settings(data_dir=tmp_path / "synthetic", personal_data_dir=protected)
    marker = prepare_runtime_workspace(settings, validate_runtime_workspace(settings))
    assert marker
    outside = protected / "tmp"
    outside.mkdir()
    (outside / "synthetic.tmp").write_text("fixture", encoding="utf-8")
    storage = __import__("app.documents.storage", fromlist=["FileStorageService"]).FileStorageService(settings, 1024, 10)
    storage.temp_root = outside
    with pytest.raises(RuntimeSafetyError):
        storage.clear_temporary_files()
    assert hashlib.sha256(sentinel.read_bytes()).hexdigest() == before
    assert (outside / "synthetic.tmp").exists()


def test_startup_recovery_and_temp_cleanup_are_confined_to_synthetic_workspace(tmp_path: Path) -> None:
    protected = tmp_path / "protected"
    protected.mkdir()
    sentinel = protected / "sentinel.txt"
    sentinel.write_text("approved synthetic sentinel", encoding="utf-8")
    checksum = hashlib.sha256(sentinel.read_bytes()).hexdigest()
    workspace = tmp_path / "synthetic"
    settings = make_test_settings(data_dir=workspace, personal_data_dir=protected)
    marker = prepare_runtime_workspace(settings, validate_runtime_workspace(settings))
    assert marker
    repository = DocumentRepository(workspace / "documents.sqlite3")
    repository.initialize()
    record = repository.create_document({
        "id": "a" * 32,
            "owner_id": "00000000-0000-4000-8000-000000000002",
        "job_id": "b" * 32,
        "original_filename": "synthetic-fixture.txt",
        "file_type": "txt",
        "file_size": 8,
        "sha256": "c" * 64,
            "storage_key": f"00000000-0000-4000-8000-000000000002/{'a' * 32}.txt",
    })
    repository.set_processing("00000000-0000-4000-8000-000000000002", "b" * 32, record.id)
    temp_root = workspace / "tmp"
    temp_root.mkdir()
    temp_file = temp_root / "synthetic.tmp"
    temp_file.write_text("disposable synthetic temp", encoding="utf-8")
    app = create_app(settings)
    with TestClient(app, base_url="http://127.0.0.1"):
        pass
    assert not temp_file.exists()
    assert repository.get_job("00000000-0000-4000-8000-000000000002", "b" * 32).status == "failed"
    assert hashlib.sha256(sentinel.read_bytes()).hexdigest() == checksum


def test_database_identity_failure_happens_before_any_storage_mutation(tmp_path: Path) -> None:
    workspace = tmp_path / "synthetic"
    settings = make_test_settings(
        data_dir=workspace,
        rag_enabled=True,
        database_url="postgresql://app:secret@127.0.0.1:1/documind_test_preflight",
        database_migration_url="postgresql://migrator:secret@127.0.0.1:1/documind_test_preflight",
    )
    app = create_app(settings)
    with pytest.raises(RuntimeError, match="identity could not be verified"):
        with TestClient(app):
            pass
    assert not workspace.exists()


def test_invalid_startup_preserves_protected_sentinel_content_and_checksum(tmp_path: Path) -> None:
    protected = tmp_path / "protected"
    protected.mkdir()
    sentinel = protected / "synthetic-sentinel.txt"
    sentinel.write_text("synthetic protected sentinel survives startup refusal", encoding="utf-8")
    checksum = hashlib.sha256(sentinel.read_bytes()).hexdigest()

    workspace = tmp_path / "synthetic"
    workspace.mkdir()
    settings = make_test_settings(data_dir=workspace, personal_data_dir=protected)
    prepare_runtime_workspace(settings, validate_runtime_workspace(settings))
    (workspace / "documents").symlink_to(protected, target_is_directory=True)

    app = create_app(settings)
    with pytest.raises(RuntimeSafetyError, match="symbolic link"):
        with TestClient(app):
            pass

    assert sentinel.read_text(encoding="utf-8") == "synthetic protected sentinel survives startup refusal"
    assert hashlib.sha256(sentinel.read_bytes()).hexdigest() == checksum


def test_runtime_identity_endpoint_exposes_no_paths_or_database_credentials(tmp_path: Path) -> None:
    app = create_app(make_test_settings(data_dir=tmp_path / "synthetic"))
    with TestClient(app, base_url="http://127.0.0.1") as client:
        response = client.get("/api/runtime")
    assert response.status_code == 200
    payload = response.json()
    assert payload["environment"] == "testing"
    assert payload["isolated"] is True
    assert payload["rag_enabled"] is False
    assert "data_dir" not in payload
    assert "database_url" not in payload


@pytest.mark.asyncio
async def test_browser_api_request_with_stale_runtime_identity_is_rejected(tmp_path: Path) -> None:
    app = create_app(make_test_settings(data_dir=tmp_path / "synthetic"))
    app.state.runtime_id = "current-synthetic-runtime"
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://127.0.0.1") as client:
        response = await client.get("/api/health", headers={
            "Origin": "http://127.0.0.1:3000",
            "X-DocuMind-Runtime-ID": "stale-synthetic-runtime",
        })
    assert response.status_code == 409
    assert response.json()["error"]["code"] == "runtime_identity_mismatch"
