from __future__ import annotations

import shutil
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

SCRIPTS = Path(__file__).parents[2] / "scripts"
sys.path.insert(0, str(SCRIPTS))
import run_medical_recovery_pg_integration as runner  # noqa: E402


class FakeChild:
    def __init__(self, *, returncode: int = 0, output: str = "synthetic test output",
                 error: Exception | None = None) -> None:
        self.returncode = returncode
        self.output = output
        self.error = error

    def communicate(self):
        if self.error is not None:
            raise self.error
        return self.output, None

    def poll(self):
        return self.returncode

    def terminate(self):
        self.returncode = -15

    def wait(self, timeout: float | None = None):
        return self.returncode


def _setup_runner(monkeypatch, tmp_path: Path, *, child: FakeChild | None = None):
    run_id = "a1b2c3d4" + "0" * 24
    report_root = tmp_path / "private-tmp"
    report_root.mkdir()
    pg_bin = tmp_path / "postgres-bin"
    pg_bin.mkdir()
    pg_config = tmp_path / "pg_config"
    pg_config.touch()
    shared = tmp_path / "postgres-share"
    extension = shared / "extension" / "vector.control"
    extension.parent.mkdir(parents=True)
    extension.touch()
    roots: list[Path] = []
    cleanup_calls: list[Path] = []

    monkeypatch.setattr(runner.sys, "platform", "darwin")
    monkeypatch.setenv("PERSONAL_DATABASE_NAME", "documind_phase3")
    monkeypatch.setenv("PERSONAL_DATA_DIR", str(tmp_path / "protected-data"))
    monkeypatch.setattr(runner.shutil, "which", lambda _name: str(pg_config))
    monkeypatch.setattr(runner, "REPORT_ROOT", report_root)
    monkeypatch.setattr(runner.uuid, "uuid4", lambda: SimpleNamespace(hex=run_id))
    monkeypatch.setattr(runner, "listener_signature", lambda _port: ("unchanged",))
    monkeypatch.setattr(runner, "choose_port", lambda: 56123)

    def fake_run(args, **_kwargs):
        if args[-1] == "--version":
            return "PostgreSQL 17.11\n"
        if args[-1] == "--bindir":
            return str(pg_bin)
        if args[-1] == "--sharedir":
            return str(shared)
        raise AssertionError(f"unexpected command: {args[0]}")

    monkeypatch.setattr(runner, "run", fake_run)
    real_mkdtemp = runner.tempfile.mkdtemp

    def record_root(*args, **kwargs):
        root = Path(real_mkdtemp(*args, **kwargs))
        roots.append(root)
        return str(root)

    monkeypatch.setattr(runner.tempfile, "mkdtemp", record_root)

    def provision(root: Path, current_run_id: str, *_args):
        assert current_run_id == run_id
        (root / "cluster").mkdir()
        credential_path = root / "credentials.json"
        credential_path.write_text("synthetic-only", encoding="utf-8")
        credential_path.chmod(0o600)
        (root / "ownership.json").write_text("{}", encoding="utf-8")
        return {"DOCUMIND_RUN_PG_INTEGRATION": "1"}, ["synthetic-secret"]

    monkeypatch.setattr(runner, "provision", provision)
    monkeypatch.setattr(runner, "load_target", lambda _env: object())
    monkeypatch.setattr(runner, "validate_directory_marker", lambda _target: None)
    fake_child = child or FakeChild()
    monkeypatch.setattr(runner.subprocess, "Popen", lambda *_args, **_kwargs: fake_child)

    def safe_cleanup(root: Path, _current_run_id: str, _pg_bin: Path):
        cleanup_calls.append(root)
        shutil.rmtree(root)

    monkeypatch.setattr(runner, "safe_cleanup", safe_cleanup)
    return report_root, run_id, roots, cleanup_calls


def test_missing_trusted_protected_identity_stops_before_run_root(monkeypatch, tmp_path: Path):
    report_root, _run_id, roots, cleanup_calls = _setup_runner(monkeypatch, tmp_path)
    monkeypatch.delenv("PERSONAL_DATABASE_NAME")
    monkeypatch.delenv("PERSONAL_DATA_DIR")

    result = runner.main()

    assert result == 2
    assert roots == []
    assert cleanup_calls == []
    assert list(report_root.iterdir()) == []


@pytest.mark.parametrize(("returncode", "expected"), [(0, 0), (1, 1)])
def test_successful_and_failed_test_execution_both_clean_owned_root(
    monkeypatch, tmp_path: Path, returncode: int, expected: int,
):
    report_root, run_id, roots, cleanup_calls = _setup_runner(
        monkeypatch, tmp_path, child=FakeChild(returncode=returncode, output="synthetic result"),
    )

    result = runner.main()

    assert result == expected
    assert cleanup_calls == roots
    assert roots and not roots[0].exists()
    report = report_root / f"documind-medical-pg-661h-result-{run_id}.txt"
    assert report.is_file()


@pytest.mark.parametrize(("failure", "test_returncode", "expected"), [
    ("report_create", 0, 2), ("report_write", 0, 2),
    ("report_create", 1, 1), ("report_write", 1, 1),
])
def test_report_failure_does_not_bypass_cleanup_or_mask_test_failure(
    monkeypatch, tmp_path: Path, failure: str, test_returncode: int, expected: int,
):
    report_root, _run_id, roots, cleanup_calls = _setup_runner(
        monkeypatch, tmp_path, child=FakeChild(returncode=test_returncode),
    )
    real_open = runner.os.open
    real_fdopen = runner.os.fdopen
    report_name = f"documind-medical-pg-661h-result-{'a1b2c3d4' + '0' * 24}.txt"

    if failure == "report_create":
        def fail_report_open(path, *args, **kwargs):
            if Path(path).name == report_name:
                raise OSError("synthetic report creation failure")
            return real_open(path, *args, **kwargs)

        monkeypatch.setattr(runner.os, "open", fail_report_open)
    else:
        calls = 0

        class FailingWriter:
            def __init__(self, handle):
                self.handle = handle

            def __enter__(self):
                return self

            def __exit__(self, *_args):
                self.handle.close()

            def write(self, _value):
                raise OSError("synthetic report write failure")

        def fail_report_fdopen(fd, *args, **kwargs):
            nonlocal calls
            calls += 1
            handle = real_fdopen(fd, *args, **kwargs)
            return FailingWriter(handle) if calls == 2 else handle

        monkeypatch.setattr(runner.os, "fdopen", fail_report_fdopen)

    result = runner.main()

    assert result == expected
    assert cleanup_calls == roots
    assert roots and not roots[0].exists()


@pytest.mark.parametrize("failure_point", ["root", "port", "owner_marker"])
def test_initialization_failure_only_removes_exact_empty_run_root(
    monkeypatch, tmp_path: Path, failure_point: str,
):
    report_root, run_id, roots, cleanup_calls = _setup_runner(monkeypatch, tmp_path)
    if failure_point == "root":
        monkeypatch.setattr(runner.tempfile, "mkdtemp", lambda *_a, **_k: (_ for _ in ()).throw(
            OSError("synthetic run-root creation failure"),
        ))
    elif failure_point == "port":
        monkeypatch.setattr(runner, "choose_port", lambda: (_ for _ in ()).throw(OSError("synthetic bind failure")))
    else:
        real_write_private = runner.write_private

        def fail_owner_marker(path: Path, value: str):
            if path.name == ".run-owner.json":
                raise OSError("synthetic marker initialization failure")
            return real_write_private(path, value)

        monkeypatch.setattr(runner, "write_private", fail_owner_marker)

    result = runner.main()

    assert result == 2
    assert cleanup_calls == []
    if failure_point == "root":
        assert roots == []
    else:
        assert roots and not roots[0].exists()
    assert (report_root / f"documind-medical-pg-661h-result-{run_id}.txt").is_file()


def test_unexpected_test_exception_is_reported_and_cleanup_runs(monkeypatch, tmp_path: Path):
    report_root, run_id, roots, cleanup_calls = _setup_runner(
        monkeypatch, tmp_path, child=FakeChild(error=RuntimeError("synthetic unexpected failure")),
    )

    result = runner.main()

    assert result == 2
    assert cleanup_calls == roots
    report = (report_root / f"documind-medical-pg-661h-result-{run_id}.txt").read_text()
    assert "RuntimeError" in report
    assert "synthetic-secret" not in report


def test_nonempty_unmarked_root_is_retained_after_marker_failure(monkeypatch, tmp_path: Path):
    _report_root, _run_id, roots, cleanup_calls = _setup_runner(monkeypatch, tmp_path)
    real_write_private = runner.write_private
    sentinel = "unrelated-sentinel.txt"

    def fail_owner_marker(path: Path, value: str):
        if path.name == ".run-owner.json":
            (path.parent / sentinel).write_text("preserve", encoding="utf-8")
            raise OSError("synthetic marker initialization failure")
        return real_write_private(path, value)

    monkeypatch.setattr(runner, "write_private", fail_owner_marker)
    result = runner.main()

    assert result == 2
    assert cleanup_calls == []
    assert roots and (roots[0] / sentinel).read_text(encoding="utf-8") == "preserve"


def test_ownership_or_cleanup_failure_does_not_delete_root_or_mask_test_failure(
    monkeypatch, tmp_path: Path,
):
    report_root, run_id, roots, cleanup_calls = _setup_runner(
        monkeypatch, tmp_path, child=FakeChild(returncode=1, output="synthetic test failure"),
    )

    def refuse_cleanup(root: Path, _run_id: str, _pg_bin: Path):
        cleanup_calls.append(root)
        raise runner.HarnessSafetyError("synthetic ownership verification failure")

    monkeypatch.setattr(runner, "safe_cleanup", refuse_cleanup)
    result = runner.main()

    assert result == 1
    assert cleanup_calls == roots
    assert roots and roots[0].is_dir()
    assert not (roots[0] / "credentials.json").exists()
    report = (report_root / f"documind-medical-pg-661h-result-{run_id}.txt").read_text()
    assert "synthetic test failure" in report
