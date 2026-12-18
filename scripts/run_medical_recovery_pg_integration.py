#!/usr/bin/env python3
"""Provision, run, and clean one uniquely marked disposable PostgreSQL suite."""

from __future__ import annotations

import json
import os
import re
import shutil
import signal
import socket
import stat
import subprocess
import sys
import tempfile
import uuid
from pathlib import Path
from urllib.parse import quote

REPO = Path(__file__).resolve().parents[1]
BACKEND = REPO / "backend"
sys.path.insert(0, str(BACKEND / "tests"))
sys.path.insert(0, str(BACKEND))

from app.config import Settings  # noqa: E402
from app.runtime import prepare_runtime_workspace, validate_runtime_workspace  # noqa: E402
from medical_pg_harness import HarnessSafetyError, load_target, validate_directory_marker  # noqa: E402

PROTECTED_PORTS = (5432, 55432, 55439, 55449, 55450, 56421)
REPORT_ROOT = Path("/private/tmp")
URL_RE = re.compile(r"(postgres(?:ql)?://)[^@\s]+@", re.IGNORECASE)


def run(args: list[str], *, input_text: str | None = None) -> str:
    result = subprocess.run(args, input=input_text, text=True, capture_output=True, check=False)
    if result.returncode:
        raise RuntimeError(f"owned test setup command failed: {Path(args[0]).name}")
    return result.stdout


def listener_signature(port: int) -> tuple[str, ...]:
    result = subprocess.run(["lsof", "-nP", f"-iTCP:{port}", "-sTCP:LISTEN", "-Fpcn"],
                            text=True, capture_output=True, check=False)
    return tuple(sorted(line for line in result.stdout.splitlines()
                        if line.startswith(("p", "c", "n"))))


def choose_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as probe:
        probe.bind(("127.0.0.1", 0))
        port = int(probe.getsockname()[1])
    return choose_port() if port in PROTECTED_PORTS else port


def write_private(path: Path, value: str) -> None:
    descriptor = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    with os.fdopen(descriptor, "w", encoding="utf-8") as handle:
        handle.write(value)
        handle.flush()
        os.fsync(handle.fileno())


def psql_scalar(psql: Path, socket_dir: Path, port: int, database: str, query: str) -> str:
    result = run([str(psql), "-X", "-qAt", "-v", "ON_ERROR_STOP=1", "-h", str(socket_dir),
                  "-p", str(port), "-U", "postgres", "-d", database, "-c", query])
    return result.strip()


def provision(root: Path, run_id: str, pg_bin: Path, pg_config: Path, port: int) -> tuple[dict[str, str], list[str]]:
    pgdata, socket_dir = root / "cluster", root / "socket"
    runtime_dir, storage_dir = root / "runtime", root / "runtime" / "documents"
    for path in (socket_dir, runtime_dir):
        path.mkdir(mode=0o700)
    if listener_signature(port):
        raise RuntimeError("selected test port became occupied before PostgreSQL startup")
    run([str(pg_bin / "initdb"), "-D", str(pgdata), "-U", "postgres", "--encoding=UTF8",
         "--no-locale", "--auth-local=trust", "--auth-host=scram-sha-256"])
    run([str(pg_bin / "pg_ctl"), "-D", str(pgdata), "-o",
         f"-h 127.0.0.1 -k {socket_dir} -p {port}",
         "-l", str(root / "postgres.log"), "-w", "start"])

    app_password, migrator_password, admin_password = uuid.uuid4().hex, uuid.uuid4().hex, uuid.uuid4().hex
    database_name = f"documind_test_661h_{run_id[:12]}"
    bootstrap_sql = (
        f"ALTER ROLE postgres PASSWORD '{admin_password}';\n"
        f"CREATE ROLE documind_app LOGIN PASSWORD '{app_password}';\n"
        f"CREATE ROLE documind_migrator LOGIN PASSWORD '{migrator_password}';\n"
        f"CREATE DATABASE {database_name} OWNER documind_migrator;\n"
        f"GRANT CONNECT ON DATABASE {database_name} TO documind_app;\n"
    )
    run([str(pg_bin / "psql"), "-X", "-q", "-v", "ON_ERROR_STOP=1", "-h", str(socket_dir),
         "-p", str(port), "-U", "postgres", "-d", "postgres"], input_text=bootstrap_sql)
    vector_result = run([str(pg_bin / "psql"), "-X", "-qAt", "-v", "ON_ERROR_STOP=1",
                         "-h", str(socket_dir), "-p", str(port), "-U", "postgres", "-d", database_name,
                         "-c", "CREATE EXTENSION vector; SELECT extversion FROM pg_extension WHERE extname='vector';"])
    if vector_result.strip().splitlines()[-1] != "0.8.7":
        raise RuntimeError("installed pgvector is not version 0.8.7")
    sys_id = next((line.split(":", 1)[1].strip() for line in
                   run([str(pg_bin / "pg_controldata"), "-D", str(pgdata)]).splitlines()
                   if line.startswith("Database system identifier:")), None)
    db_oid = psql_scalar(pg_bin / "psql", socket_dir, port, database_name,
                         "SELECT oid::text FROM pg_database WHERE datname=current_database()")
    if not sys_id or not sys_id.isdigit() or not db_oid.isdigit():
        raise RuntimeError("could not establish PostgreSQL cluster and database identities")
    identity_sql = f"""
    CREATE SCHEMA documind_test_meta AUTHORIZATION postgres;
    REVOKE ALL ON SCHEMA documind_test_meta FROM PUBLIC;
    CREATE TABLE documind_test_meta.run_identity (
      run_id text PRIMARY KEY, database_name text NOT NULL, database_oid oid NOT NULL,
      cluster_system_identifier text NOT NULL
    );
    INSERT INTO documind_test_meta.run_identity VALUES
      ('{run_id}','{database_name}',{db_oid},'{sys_id}');
    GRANT USAGE ON SCHEMA documind_test_meta TO documind_app,documind_migrator;
    GRANT SELECT ON documind_test_meta.run_identity TO documind_app,documind_migrator;
    """
    run([str(pg_bin / "psql"), "-X", "-q", "-v", "ON_ERROR_STOP=1", "-h", str(socket_dir),
         "-p", str(port), "-U", "postgres", "-d", database_name], input_text=identity_sql)

    personal_dir_value = os.environ.get("PERSONAL_DATA_DIR")
    personal_database_name = os.environ.get("PERSONAL_DATABASE_NAME")
    if not personal_dir_value or not personal_database_name:
        raise HarnessSafetyError(
            "trusted PERSONAL_DATA_DIR and PERSONAL_DATABASE_NAME must be supplied before provisioning"
        )
    personal_dir = Path(personal_dir_value)
    if not personal_dir.is_absolute() or not personal_database_name.strip():
        raise HarnessSafetyError("trusted protected runtime identity is malformed")
    settings = Settings(_env_file=None, runtime_environment="testing", data_dir=runtime_dir,
                        personal_data_dir=personal_dir, personal_database_name=personal_database_name,
                        rag_enabled=False, database_url=None, database_migration_url=None)
    runtime_marker = prepare_runtime_workspace(settings, validate_runtime_workspace(settings))
    if runtime_marker is None:
        raise RuntimeError("testing runtime marker creation failed")
    runtime_marker["test_run_id"] = run_id
    runtime_marker_path = runtime_dir / ".documind-runtime.json"
    replacement = runtime_dir / ".documind-runtime.json.tmp"
    write_private(replacement, json.dumps(runtime_marker, sort_keys=True) + "\n")
    os.replace(replacement, runtime_marker_path)
    storage_dir.mkdir(mode=0o700)
    write_private(storage_dir / ".documind-test-storage.json",
                  json.dumps({"format": "documind-test-storage-v1", "run_id": run_id,
                              "directory": str(storage_dir)}, sort_keys=True) + "\n")

    ownership = {
        "format": "documind-medical-pg-test-v1", "run_id": run_id, "run_root": str(root),
        "pgdata": str(pgdata), "socket_dir": str(socket_dir), "port": port,
        "database_name": database_name, "database_oid": int(db_oid),
        "cluster_system_identifier": sys_id, "pg_bindir": str(pg_bin),
        "data_dir": str(runtime_dir), "storage_dir": str(storage_dir),
    }
    write_private(root / "ownership.json", json.dumps(ownership, sort_keys=True) + "\n")
    write_private(pgdata / ".documind-test-cluster.json", json.dumps({
        "format": "documind-test-cluster-v1", "run_id": run_id,
        "cluster_system_identifier": sys_id, "database_name": database_name,
        "database_oid": int(db_oid), "port": port,
    }, sort_keys=True) + "\n")
    credentials = {
        "admin": f"postgresql://postgres:{quote(admin_password, safe='')}@127.0.0.1:{port}/postgres",
        "runtime": f"postgresql://documind_app:{quote(app_password, safe='')}@127.0.0.1:{port}/{database_name}",
        "migration": f"postgresql://documind_migrator:{quote(migrator_password, safe='')}@127.0.0.1:{port}/{database_name}",
    }
    write_private(root / "credentials.json", json.dumps(credentials, sort_keys=True) + "\n")
    secrets = [admin_password, app_password, migrator_password, *credentials.values()]
    values = {
        "DOCUMIND_RUN_PG_INTEGRATION": "1", "DOCUMIND_TEST_RUN_ROOT": str(root),
        "DOCUMIND_TEST_CLUSTER_MARKER": str(root / "ownership.json"),
        "DOCUMIND_TEST_DATABASE_URL": credentials["runtime"],
        "DOCUMIND_TEST_MIGRATION_URL": credentials["migration"],
        "DOCUMIND_TEST_PG_ADMIN_URL": credentials["admin"],
        "DOCUMIND_TEST_DATA_DIR": str(runtime_dir), "DOCUMIND_TEST_STORAGE_DIR": str(storage_dir),
        "DOCUMIND_TEST_PERSONAL_DATA_DIR": str(personal_dir),
        "DOCUMIND_TEST_PERSONAL_DATABASE_NAME": personal_database_name,
        "DOCUMIND_TEST_RUN_ID": run_id, "DOCUMIND_TEST_PGDATA": str(pgdata),
        "DOCUMIND_TEST_PGSOCKET": str(socket_dir), "DOCUMIND_TEST_PGPORT": str(port),
        "DOCUMIND_TEST_PG_CTL": str(pg_bin / "pg_ctl"), "DOCUMIND_TEST_PG_CONFIG": str(pg_config),
        "DATA_DIR": str(runtime_dir), "APP_RUNTIME_ENV": "testing", "RAG_ENABLED": "true",
        "DATABASE_URL": credentials["runtime"], "DATABASE_MIGRATION_URL": credentials["migration"],
        "PERSONAL_DATA_DIR": str(personal_dir), "PERSONAL_DATABASE_NAME": personal_database_name,
    }
    return values, secrets


def safe_cleanup(root: Path, run_id: str, pg_bin: Path) -> None:
    marker_path = root / "ownership.json"
    if (root.parent != REPORT_ROOT or root.is_symlink() or marker_path.is_symlink()
            or not marker_path.is_file() or marker_path.stat().st_mode & 0o077
            or root.stat().st_mode & 0o077):
        raise HarnessSafetyError("cleanup refused: exact ownership marker is missing")
    marker = json.loads(marker_path.read_text(encoding="utf-8"))
    if marker.get("run_id") != run_id or marker.get("run_root") != str(root):
        raise HarnessSafetyError("cleanup refused: run ownership does not match")
    if root.parent != REPORT_ROOT or root.is_symlink() or root.name != marker.get("run_root", "").split("/")[-1]:
        raise HarnessSafetyError("cleanup refused: run root is not the exact private temporary directory")
    pgdata = root / "cluster"
    if marker.get("pgdata") != str(pgdata) or pgdata.is_symlink():
        raise HarnessSafetyError("cleanup refused: PostgreSQL path differs from ownership marker")
    system_id = next((line.split(":", 1)[1].strip() for line in
                      run([str(pg_bin / "pg_controldata"), "-D", str(pgdata)]).splitlines()
                      if line.startswith("Database system identifier:")), None)
    if system_id != marker.get("cluster_system_identifier"):
        raise HarnessSafetyError("cleanup refused: actual cluster identity differs from marker")
    cluster_marker_path = pgdata / ".documind-test-cluster.json"
    if cluster_marker_path.is_symlink() or not cluster_marker_path.is_file():
        raise HarnessSafetyError("cleanup refused: PostgreSQL ownership marker is missing")
    cluster_marker = json.loads(cluster_marker_path.read_text(encoding="utf-8"))
    if (cluster_marker.get("run_id") != run_id
            or cluster_marker.get("cluster_system_identifier") != system_id
            or cluster_marker.get("database_name") != marker.get("database_name")
            or cluster_marker.get("database_oid") != marker.get("database_oid")
            or cluster_marker.get("port") != marker.get("port")):
        raise HarnessSafetyError("cleanup refused: PostgreSQL directory marker differs")

    port, database_name = int(marker["port"]), str(marker["database_name"])
    pid_path = pgdata / "postmaster.pid"
    status = subprocess.run([str(pg_bin / "pg_ctl"), "-D", str(pgdata), "status"],
                            text=True, capture_output=True, check=False)
    if status.returncode != 0:
        started = subprocess.run([str(pg_bin / "pg_ctl"), "-D", str(pgdata), "-o",
                                  f"-h 127.0.0.1 -k {root / 'socket'} -p {port}",
                                  "-l", str(root / "postgres.log"), "-w", "start"],
                                 text=True, capture_output=True, check=False)
        if started.returncode:
            raise HarnessSafetyError("cleanup refused: stopped cluster identity could not be reverified")
    if pid_path.is_symlink() or not pid_path.is_file():
        raise HarnessSafetyError("cleanup refused: postmaster PID is missing")
    pid = pid_path.read_text(encoding="utf-8").splitlines()[0]
    listener = subprocess.run(["lsof", "-nP", f"-iTCP:{port}", "-sTCP:LISTEN", "-t"],
                              text=True, capture_output=True, check=False)
    if pid not in listener.stdout.split():
        raise HarnessSafetyError("cleanup refused: test port listener is not the owned postmaster")
    identity_query = (
        "SELECT current_database()||'|'||(SELECT oid::text FROM pg_database WHERE datname=current_database())"
        "||'|'||(SELECT system_identifier::text FROM pg_control_system())"
        "||'|'||(SELECT run_id FROM documind_test_meta.run_identity)"
    )
    actual = psql_scalar(pg_bin / "psql", root / "socket", port, database_name, identity_query)
    expected = f"{database_name}|{marker['database_oid']}|{system_id}|{run_id}"
    if actual != expected:
        raise HarnessSafetyError("cleanup refused: live PostgreSQL database identity differs")
    stopped = subprocess.run([str(pg_bin / "pg_ctl"), "-D", str(pgdata), "-m", "fast", "-w", "stop"],
                             text=True, capture_output=True, check=False)
    if stopped.returncode:
        raise HarnessSafetyError("cleanup failed to stop the verified disposable cluster")
    remaining = subprocess.run(["lsof", "-nP", f"-iTCP:{port}", "-sTCP:LISTEN", "-t"],
                               text=True, capture_output=True, check=False)
    if remaining.stdout.strip():
        raise HarnessSafetyError("cleanup refused: disposable listener remains active")
    shutil.rmtree(root)


def redact(output: str, secrets: list[str]) -> str:
    output = URL_RE.sub(r"\1[REDACTED]@", output)
    for secret in secrets:
        if secret:
            output = output.replace(secret, "[REDACTED]")
    return output


def remove_created_empty_root(root: Path, run_id: str, identity: tuple[int, int] | None) -> None:
    """Remove only the exact empty directory returned by this run's mkdtemp call."""
    if (identity is None or root.parent != REPORT_ROOT or root.is_symlink()
            or not root.name.startswith(f"documind-medical-pg-661h-{run_id[:8]}-")):
        raise HarnessSafetyError("cleanup refused for a run root without a trusted identity")
    current = root.lstat()
    if not stat.S_ISDIR(current.st_mode) or (current.st_dev, current.st_ino) != identity:
        raise HarnessSafetyError("cleanup refused because the temporary root identity changed")
    if next(root.iterdir(), None) is not None:
        raise HarnessSafetyError("cleanup refused for a nonempty root without its ownership marker")
    root.rmdir()


def cleanup_partial_run(root: Path, run_id: str, pg_bin: Path) -> None:
    """Clean a provisioned-but-not-fully-marked cluster using its run marker."""
    owner_marker = root / ".run-owner.json"
    if (root.parent != REPORT_ROOT or root.is_symlink() or root.stat().st_mode & 0o077
            or owner_marker.is_symlink() or not owner_marker.is_file()
            or owner_marker.stat().st_mode & 0o077):
        raise HarnessSafetyError("cleanup refused for an unmarked provisioning path")
    partial = json.loads(owner_marker.read_text(encoding="utf-8"))
    if (partial.get("format") != "documind-medical-pg-run-v1"
            or partial.get("run_id") != run_id or partial.get("run_root") != str(root)
            or partial.get("pgdata") != str(root / "cluster")
            or partial.get("pg_bindir") != str(pg_bin)
            or not root.name.startswith(f"documind-medical-pg-661h-{run_id[:8]}-")):
        raise HarnessSafetyError("cleanup refused because the partial run marker does not match")

    partial_pgdata = root / "cluster"
    if partial_pgdata.exists():
        if partial_pgdata.is_symlink():
            raise HarnessSafetyError("cleanup refused: partial PostgreSQL directory is symbolic")
        status = subprocess.run([str(pg_bin / "pg_ctl"), "-D", str(partial_pgdata), "status"],
                                text=True, capture_output=True, check=False)
        version_file = partial_pgdata / "PG_VERSION"
        if not version_file.is_file():
            listener = subprocess.run(
                ["lsof", "-nP", f"-iTCP:{partial['port']}", "-sTCP:LISTEN", "-t"],
                text=True, capture_output=True, check=False,
            )
            if status.returncode == 0 or listener.stdout.strip():
                raise HarnessSafetyError("cleanup refused: incomplete cluster has an active listener")
        else:
            control = run([str(pg_bin / "pg_controldata"), "-D", str(partial_pgdata)])
            system_id = next((line.split(":", 1)[1].strip() for line in control.splitlines()
                              if line.startswith("Database system identifier:")), None)
            if not system_id or not system_id.isdigit():
                raise HarnessSafetyError("cleanup refused: partial cluster system identity is unavailable")
        if version_file.is_file() and status.returncode == 0:
            pid_path = partial_pgdata / "postmaster.pid"
            if pid_path.is_symlink() or not pid_path.is_file():
                raise HarnessSafetyError("cleanup refused: partial postmaster identity is missing")
            pid = pid_path.read_text(encoding="utf-8").splitlines()[0]
            listener = subprocess.run(
                ["lsof", "-nP", f"-iTCP:{partial['port']}", "-sTCP:LISTEN", "-t"],
                text=True, capture_output=True, check=False,
            )
            if pid not in listener.stdout.split():
                raise HarnessSafetyError("cleanup refused: partial test listener is not owned")
            stopped = subprocess.run(
                [str(pg_bin / "pg_ctl"), "-D", str(partial_pgdata), "-m", "fast", "-w", "stop"],
                text=True, capture_output=True, check=False,
            )
            if stopped.returncode:
                raise HarnessSafetyError("partial disposable cluster did not stop safely")
    shutil.rmtree(root)


def main() -> int:
    if sys.platform != "darwin":
        print("This runner supports the project's macOS PostgreSQL installation only.", file=sys.stderr)
        return 2
    pg_config_text = shutil.which("pg_config")
    if not pg_config_text:
        print("pg_config not found; no fallback PostgreSQL service is permitted.", file=sys.stderr)
        return 2
    pg_config = Path(pg_config_text).resolve()
    if not run([str(pg_config), "--version"]).strip().startswith("PostgreSQL 17."):
        print("PostgreSQL 17 is required; no fallback service is permitted.", file=sys.stderr)
        return 2
    pg_bin = Path(run([str(pg_config), "--bindir"]).strip()).resolve()
    sharedir = Path(run([str(pg_config), "--sharedir"]).strip()).resolve()
    if not (sharedir / "extension" / "vector.control").is_file():
        print("Existing pgvector extension files are unavailable; no installation attempted.", file=sys.stderr)
        return 2
    if not os.environ.get("PERSONAL_DATABASE_NAME") or not os.environ.get("PERSONAL_DATA_DIR"):
        print("Trusted protected runtime identity is unavailable; no resources created.", file=sys.stderr)
        return 2
    protected_before = {port: listener_signature(port) for port in PROTECTED_PORTS}
    run_id = uuid.uuid4().hex
    report = REPORT_ROOT / f"documind-medical-pg-661h-result-{run_id}.txt"
    secrets: list[str] = []
    captured = ""
    result_code = 2
    cleanup_error: str | None = None
    report_error: str | None = None
    env_values: dict[str, str] = {}
    child: subprocess.Popen[str] | None = None
    root: Path | None = None
    root_identity: tuple[int, int] | None = None
    old_handlers = {sig: signal.getsignal(sig) for sig in (signal.SIGINT, signal.SIGTERM)}
    installed_signals: list[int] = []
    cleanup_started = [False]

    def handle_signal(signum: int, _frame: object) -> None:
        if cleanup_started[0]:
            return
        if child and child.poll() is None:
            try:
                child.send_signal(signum)
            except Exception:
                pass
        raise KeyboardInterrupt

    try:
        for sig in old_handlers:
            signal.signal(sig, handle_signal)
            installed_signals.append(sig)

        root = Path(tempfile.mkdtemp(
            prefix=f"documind-medical-pg-661h-{run_id[:8]}-", dir=REPORT_ROOT,
        ))
        root_stat = root.lstat()
        if not stat.S_ISDIR(root_stat.st_mode) or root.is_symlink():
            raise HarnessSafetyError("new test run root is not a private directory")
        root_identity = (root_stat.st_dev, root_stat.st_ino)
        root.chmod(0o700)
        port = choose_port()
        write_private(root / ".run-owner.json", json.dumps({
            "format": "documind-medical-pg-run-v1", "run_id": run_id, "run_root": str(root),
            "pgdata": str(root / "cluster"), "port": port, "pg_bindir": str(pg_bin),
        }, sort_keys=True) + "\n")

        env_values, secrets = provision(root, run_id, pg_bin, pg_config, port)
        target = load_target(env_values)
        if target is None:
            raise HarnessSafetyError("explicit integration target was not established")
        validate_directory_marker(target)
        env = os.environ.copy()
        env.update(env_values)
        env["PYTHONPATH"] = f"{BACKEND}:{env.get('PYTHONPATH', '')}".rstrip(":")
        command = [sys.executable, "-m", "pytest", "-q",
                   str(BACKEND / "tests/test_medical_recovery_postgres_integration.py")]
        child = subprocess.Popen(command, cwd=REPO, env=env, text=True,
                                 stdout=subprocess.PIPE, stderr=subprocess.STDOUT, start_new_session=True)
        captured, _ = child.communicate()
        result_code = int(child.returncode if child.returncode is not None else 2)
    except KeyboardInterrupt:
        captured += "\nInterrupted; attempting verified cleanup.\n"
        result_code = 130
    except Exception as error:
        captured += f"\nProvisioning or verification stopped safely: {type(error).__name__}.\n"
        result_code = 2
    finally:
        cleanup_started[0] = True
        if child:
            try:
                if child.poll() is None:
                    child.terminate()
                    try:
                        child.wait(timeout=10)
                    except subprocess.TimeoutExpired:
                        child.kill()
                        child.wait()
            except Exception as error:
                cleanup_error = f"child process shutdown failed: {type(error).__name__}"

        if root is not None:
            try:
                if (root / "ownership.json").is_file():
                    safe_cleanup(root, run_id, pg_bin)
                elif (root / ".run-owner.json").is_file():
                    cleanup_partial_run(root, run_id, pg_bin)
                else:
                    remove_created_empty_root(root, run_id, root_identity)
            except Exception as error:
                cleanup_error = cleanup_error or f"resource cleanup failed: {type(error).__name__}"
                owner_marker = root / ".run-owner.json"
                credential_file = root / "credentials.json"
                try:
                    owner = json.loads(owner_marker.read_text(encoding="utf-8"))
                    if (owner.get("run_id") == run_id and owner.get("run_root") == str(root)
                            and root.parent == REPORT_ROOT and not root.is_symlink()
                            and credential_file.is_file() and not credential_file.is_symlink()
                            and credential_file.stat().st_mode & 0o077 == 0):
                        credential_file.unlink()
                except (OSError, ValueError, json.JSONDecodeError):
                    pass

        try:
            protected_after = {protected: listener_signature(protected) for protected in PROTECTED_PORTS}
            if protected_after != protected_before:
                cleanup_error = cleanup_error or "protected PostgreSQL listener identities changed"
        except Exception as error:
            cleanup_error = cleanup_error or f"protected listener verification failed: {type(error).__name__}"

        for sig in installed_signals:
            try:
                signal.signal(sig, old_handlers[sig])
            except Exception:
                cleanup_error = cleanup_error or "signal handler restoration failed"

        # Report creation/writing is deliberately last: it cannot bypass resource cleanup.
        try:
            sanitized = redact(captured, secrets)
            descriptor = os.open(report, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
            with os.fdopen(descriptor, "w", encoding="utf-8") as handle:
                handle.write(sanitized)
        except Exception as error:
            report_error = type(error).__name__
            sanitized = "Sanitized test output is unavailable because result reporting failed."

    if cleanup_error:
        print(f"Cleanup refused or incomplete: {cleanup_error}", file=sys.stderr)
        print(f"Retained owned resources, if present: {root or '[run root not created]'}", file=sys.stderr)
        if report_error:
            print(f"Sanitized result report could not be written: {report_error}", file=sys.stderr)
            print(sanitized, file=sys.stderr)
        else:
            print(f"Sanitized result: {report}", file=sys.stderr)
        return result_code if result_code != 0 else 2
    if report_error:
        print(f"Sanitized result report could not be written: {report_error}", file=sys.stderr)
        print(sanitized, file=sys.stderr)
        return result_code if result_code != 0 else 2
    print(sanitized, end="" if sanitized.endswith("\n") else "\n")
    print("Disposable PostgreSQL cluster cleaned; protected listener identities unchanged.")
    print(f"Sanitized result: {report}")
    return result_code


if __name__ == "__main__":
    raise SystemExit(main())
