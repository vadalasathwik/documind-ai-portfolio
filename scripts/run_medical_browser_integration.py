#!/usr/bin/env python3
"""Run the Medical browser suite against one owned disposable PostgreSQL cluster."""

from __future__ import annotations

import json
import errno
import os
import signal
import shutil
import socket
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.request
import uuid
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

import run_medical_recovery_pg_integration as pg

REPO = pg.REPO
FRONTEND = REPO / "frontend"


def free_port(excluded: set[int]) -> int:
    while True:
        with socket.socket() as probe:
            probe.bind(("127.0.0.1", 0))
            port = int(probe.getsockname()[1])
        if port not in excluded and not pg.listener_signature(port):
            excluded.add(port)
            return port


def request_ready(url: str) -> bool:
    try:
        opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
        with opener.open(url, timeout=1) as response:
            return response.status == 200
    except (OSError, urllib.error.URLError):
        return False


def wait_ready(url: str, process: subprocess.Popen[str], timeout: float) -> bool:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline and process.poll() is None:
        if request_ready(url):
            return True
        time.sleep(0.1)
    return request_ready(url)


def stop_process_group(process: subprocess.Popen[str], label: str) -> str | None:
    try:
        os.killpg(process.pid, signal.SIGTERM)
    except ProcessLookupError:
        return None
    if process.poll() is None:
        try:
            process.wait(timeout=12)
        except subprocess.TimeoutExpired:
            try:
                os.killpg(process.pid, signal.SIGKILL)
            except ProcessLookupError:
                pass
            process.wait(timeout=5)
    try:
        os.killpg(process.pid, 0)
    except ProcessLookupError:
        return None
    except PermissionError:
        return f"{label} process-group identity could not be verified"
    return f"{label} process group remains after shutdown"


def hardlink_or_copy(source: str, destination: str) -> str:
    """Keep the temporary frontend inside its workspace for Next's package resolver."""
    try:
        os.link(source, destination)
        return destination
    except OSError as error:
        if error.errno not in {errno.EXDEV, errno.EPERM, errno.EACCES}:
            raise
        return shutil.copy2(source, destination)


def local_json(url: str, timeout: float = 5.0) -> dict[str, Any]:
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    with opener.open(url, timeout=timeout) as response:
        payload = json.loads(response.read())
    if not isinstance(payload, dict):
        raise pg.HarnessSafetyError("local Ollama returned invalid metadata")
    return payload


def ollama_live_preflight() -> tuple[str, tuple[str, ...], dict[str, Any]]:
    base_url = os.environ.get("OLLAMA_BASE_URL", "http://127.0.0.1:11434").rstrip("/")
    parsed = urlsplit(base_url)
    if (parsed.scheme != "http" or parsed.hostname != "127.0.0.1" or parsed.port != 11434
            or parsed.username or parsed.password or parsed.path or parsed.query):
        raise pg.HarnessSafetyError("live Ollama mode permits only the existing 127.0.0.1:11434 service")
    listener = pg.listener_signature(11434)
    if not listener or "n127.0.0.1:11434" not in listener:
        raise pg.HarnessSafetyError("the existing Ollama loopback listener identity could not be verified")
    tags = local_json(f"{base_url}/api/tags")
    models = tags.get("models")
    if not isinstance(models, list):
        raise pg.HarnessSafetyError("Ollama model inventory is unavailable")
    generation_model = os.environ.get("OLLAMA_MODEL", "qwen3.5:9b")
    embedding_model = os.environ.get("OLLAMA_EMBEDDING_MODEL", "nomic-embed-text:latest")
    generation = next((item for item in models if isinstance(item, dict) and item.get("name") == generation_model), None)
    embedding = next((item for item in models if isinstance(item, dict) and item.get("name") == embedding_model), None)
    if generation is None or embedding is None:
        raise pg.HarnessSafetyError("configured local generation and embedding models must both be installed")
    embedding_length = embedding.get("details", {}).get("embedding_length") if isinstance(embedding.get("details"), dict) else None
    if embedding_length != 768:
        raise pg.HarnessSafetyError("the configured embedding model does not match the application's 768-dimensional schema")
    loaded = local_json(f"{base_url}/api/ps")
    if not isinstance(loaded.get("models"), list):
        raise pg.HarnessSafetyError("Ollama loaded-model state is unavailable")
    return base_url, listener, {
        "generation_model": generation_model,
        "generation_digest": generation.get("digest"),
        "embedding_model": embedding_model,
        "embedding_digest": embedding.get("digest"),
        "embedding_dimension": embedding_length,
        "loaded_models_before": [item.get("name") for item in loaded["models"] if isinstance(item, dict)],
    }


def memory_snapshot() -> dict[str, str]:
    pressure = subprocess.run(["memory_pressure"], text=True, capture_output=True, check=False)
    swap = subprocess.run(["sysctl", "vm.swapusage"], text=True, capture_output=True, check=False)
    if pressure.returncode or swap.returncode:
        return {"status": "unavailable"}
    free_line = next((line.strip() for line in pressure.stdout.splitlines()
                      if "system-wide memory free percentage" in line.lower()), "unavailable")
    swap_line = next((line.strip() for line in swap.stdout.splitlines() if line.startswith("vm.swapusage:")), "unavailable")
    return {"free_percentage": free_line, "swap": swap_line}


def main() -> int:
    if sys.platform != "darwin":
        print("This runner supports the project's macOS PostgreSQL installation only.", file=sys.stderr)
        return 2
    if not os.environ.get("PERSONAL_DATABASE_NAME") or not os.environ.get("PERSONAL_DATA_DIR"):
        print("Trusted protected runtime identity is unavailable; no resources created.", file=sys.stderr)
        return 2
    pg_config_value = __import__("shutil").which("pg_config")
    if not pg_config_value:
        print("pg_config not found; no fallback PostgreSQL service is permitted.", file=sys.stderr)
        return 2
    pg_config = Path(pg_config_value).resolve()
    if not pg.run([str(pg_config), "--version"]).strip().startswith("PostgreSQL 17."):
        print("PostgreSQL 17 is required; no fallback service is permitted.", file=sys.stderr)
        return 2
    pg_bin = Path(pg.run([str(pg_config), "--bindir"]).strip()).resolve()
    sharedir = Path(pg.run([str(pg_config), "--sharedir"]).strip()).resolve()
    if not (sharedir / "extension" / "vector.control").is_file():
        print("Existing pgvector extension files are unavailable; no installation attempted.", file=sys.stderr)
        return 2

    live_ollama = os.environ.get("DOCUMIND_MEDICAL_LIVE_OLLAMA") == "1"
    ollama_base_url = ""
    ollama_listener_before: tuple[str, ...] = ()
    ollama_inventory: dict[str, Any] = {}
    if live_ollama:
        try:
            ollama_base_url, ollama_listener_before, ollama_inventory = ollama_live_preflight()
        except Exception as error:
            print(f"Live Ollama preflight failed; no disposable resources created: {type(error).__name__}: {error}", file=sys.stderr)
            return 2
        print(f"Verified live Ollama models: {json.dumps(ollama_inventory, sort_keys=True)}")
        print(f"Pre-inference memory: {json.dumps(memory_snapshot(), sort_keys=True)}")

    protected_before = {port: pg.listener_signature(port) for port in pg.PROTECTED_PORTS}
    run_id = uuid.uuid4().hex
    root = Path(tempfile.mkdtemp(prefix=f"documind-medical-browser-{run_id[:8]}-", dir=pg.REPORT_ROOT))
    root.chmod(0o700)
    root_stat = root.lstat()
    root_identity = (root_stat.st_dev, root_stat.st_ino)
    ports = set(pg.PROTECTED_PORTS)
    backend_port, frontend_port = (free_port(ports) for _ in range(2))
    frontend_copy = root / "frontend"
    frontend_dist = frontend_copy / f".next-medical-browser-{run_id[:8]}"
    owner_path = root / ".run-owner.json"
    pg.write_private(owner_path, json.dumps({
        "format": "documind-medical-browser-v1", "run_id": run_id, "run_root": str(root),
        "pgdata": str(root / "cluster"), "pg_bindir": str(pg_bin),
        "ports": [backend_port, frontend_port],
    }, sort_keys=True) + "\n")
    shutil.copytree(FRONTEND, frontend_copy, ignore=shutil.ignore_patterns(
        "node_modules", ".next*", ".env*", "playwright-report", "test-results", "coverage", "e2e",
    ))
    shutil.copytree(FRONTEND / "node_modules", frontend_copy / "node_modules", symlinks=True,
                    copy_function=hardlink_or_copy)
    frontend_dist.mkdir(mode=0o700)
    pg.write_private(frontend_dist / ".documind-browser-owner.json", json.dumps({
        "format": "documind-medical-browser-dist-v1", "run_id": run_id,
        "directory": str(frontend_dist),
    }, sort_keys=True) + "\n")
    children: list[tuple[str, subprocess.Popen[str]]] = []
    logs: dict[str, Any] = {}
    secrets: list[str] = []
    outcome = 2
    cleanup_errors: list[str] = []
    failure_evidence: Path | None = None
    try:
        port = free_port(ports)
        env_values, secrets = pg.provision(root, run_id, pg_bin, pg_config, port)
        target = pg.load_target(env_values)
        if target is None:
            raise pg.HarnessSafetyError("explicit disposable PostgreSQL target was not established")
        pg.validate_directory_marker(target)

        def start(label: str, argv: list[str], cwd: Path, env: dict[str, str]) -> subprocess.Popen[str]:
            log = open(root / f"{label}.log", "w", encoding="utf-8")
            logs[label] = log
            child = subprocess.Popen(argv, cwd=cwd, env=env, stdin=subprocess.DEVNULL,
                                     stdout=log, stderr=subprocess.STDOUT, text=True, start_new_session=True)
            children.append((label, child))
            return child

        api_url = f"http://127.0.0.1:{backend_port}"
        front_url = f"http://127.0.0.1:{frontend_port}"
        backend_env = os.environ.copy()
        rag_enabled = os.environ.get("DOCUMIND_MEDICAL_BROWSER_RAG_ENABLED", "true").strip().lower() == "true"
        backend_env.update(env_values)
        backend_env.update({"APP_RUNTIME_ENV": "testing", "APP_HOST": "127.0.0.1", "APP_PORT": str(backend_port),
                            "FRONTEND_ORIGINS": front_url, "MEDICAL_INGESTION_ENABLED": "true",
                            "RAG_ENABLED": "true" if rag_enabled else "false",
                            "PYTHONPATH": f"{REPO / 'backend'}:{REPO / 'backend' / 'tests'}"})
        if live_ollama:
            backend_env.update({
                "OLLAMA_BASE_URL": ollama_base_url,
                "OLLAMA_MODEL": str(ollama_inventory["generation_model"]),
                "OLLAMA_EMBEDDING_MODEL": str(ollama_inventory["embedding_model"]),
                "OLLAMA_CONTEXT_LENGTH": "4096",
                "OLLAMA_MAX_OUTPUT_TOKENS": "160",
                "OLLAMA_TIMEOUT_SECONDS": "120",
                "OLLAMA_THINKING": "false",
            })
        app_module = "medical_live_ollama_app:app" if live_ollama else "medical_browser_app:app"
        backend = start("backend", [sys.executable, "-m", "uvicorn", app_module,
                                     "--app-dir", str(REPO / "backend/tests"), "--host", "127.0.0.1",
                                     "--port", str(backend_port)], REPO, backend_env)
        if not wait_ready(f"{api_url}/api/runtime", backend, 60):
            raise RuntimeError("isolated backend did not become ready")
        runtime = json.loads(urllib.request.urlopen(f"{api_url}/api/runtime", timeout=3).read())
        if runtime.get("environment") != "testing" or runtime.get("isolated") is not True or runtime.get("rag_enabled") is not True:
            raise pg.HarnessSafetyError("backend runtime identity did not match isolated test configuration")

        frontend_env = os.environ.copy()
        frontend_env.update({"NEXT_PUBLIC_API_BASE_URL": api_url, "NEXT_PUBLIC_RUNTIME_ENV": "testing",
                             "NEXT_DIST_DIR": frontend_dist.name})
        frontend = start("frontend", ["npm", "run", "dev", "--", "--port", str(frontend_port)], frontend_copy, frontend_env)
        if not wait_ready(front_url, frontend, 120):
            raise RuntimeError("isolated frontend did not become ready")

        e2e_env = os.environ.copy()
        e2e_env.update({"PLAYWRIGHT_BASE_URL": front_url, "DOCUMIND_MEDICAL_API_URL": api_url,
                        "MEDICAL_BROWSER_EVIDENCE_ROOT": str(root / "browser-artifacts"),
                        "MEDICAL_BROWSER_OUTPUT_DIR": str(root / "playwright-output"),
                        "MEDICAL_EVIDENCE_ROOT": str(root / "evidence"),
                        "DOCUMIND_MEDICAL_TEST_DATA_DIR": str(env_values["DATA_DIR"]),
                        "DOCUMIND_SCREENSHOT_ROOT": str(root / "screenshots"),
                        "PERSONAL_DATABASE_NAME": str(env_values["PERSONAL_DATABASE_NAME"])})
        if live_ollama:
            e2e_env["DOCUMIND_LIVE_PROVIDER_URL"] = f"{api_url}/__test/live"
            config = "playwright.medical-live.config.ts"
        else:
            e2e_env["DOCUMIND_SYNTHETIC_PROVIDER_URL"] = f"{api_url}/__test/provider"
            config = "playwright.medical-isolated.config.ts"
        command = [str(FRONTEND / "node_modules/.bin/playwright"), "test", "--config", config, *sys.argv[1:]]
        browser_log = root / "playwright.log"
        completed = subprocess.run(command, cwd=FRONTEND, env=e2e_env, stdout=subprocess.PIPE,
                                    stderr=subprocess.STDOUT, text=True, check=False)
        browser_log.write_text(pg.redact(completed.stdout, secrets), encoding="utf-8")
        outcome = completed.returncode
        print(pg.redact(completed.stdout, secrets), end="" if completed.stdout.endswith("\n") else "\n")
        if outcome != 0:
            failure_evidence = pg.REPORT_ROOT / f"documind-medical-browser-failure-{run_id}"
            failure_evidence.mkdir(mode=0o700)
            pg.write_private(failure_evidence / ".documind-failure-owner.json", json.dumps({
                "format": "documind-medical-browser-failure-v1", "run_id": run_id,
                "directory": str(failure_evidence),
            }, sort_keys=True) + "\n")
            evidence_source = root / "playwright-output"
            if evidence_source.is_dir():
                shutil.copytree(evidence_source, failure_evidence / "playwright-output")
            service_logs = []
            for label in ("backend", "frontend", "playwright"):
                path = root / f"{label}.log"
                if path.is_file():
                    service_logs.append(f"--- {label} ---\n{pg.redact(path.read_text(encoding='utf-8', errors='replace'), secrets)}")
            pg.write_private(failure_evidence / "sanitized-service-logs.txt", "\n".join(service_logs))
            print(f"Private synthetic failure evidence retained: {failure_evidence}")
    except KeyboardInterrupt:
        outcome = 130
        print("Interrupted; cleanup will verify only this run's child groups and resources.")
    except Exception as error:
        outcome = 2
        detail = pg.redact(str(error), secrets)
        print(f"Isolated browser setup/test stopped safely: {type(error).__name__}: {detail}")
        for label in ("backend", "frontend", "playwright"):
            log_path = root / f"{label}.log"
            if log_path.is_file() and log_path.stat().st_size:
                lines = pg.redact(log_path.read_text(encoding="utf-8", errors="replace"), secrets).splitlines()
                print(f"Sanitized {label} log tail:")
                print("\n".join(lines[-25:]))
    finally:
        for label, child in reversed(children):
            error = stop_process_group(child, label)
            if error:
                cleanup_errors.append(error)
        for label, log in logs.items():
            log.close()
        for port in (backend_port, frontend_port):
            if pg.listener_signature(port):
                cleanup_errors.append(f"owned listener on {port} remains active")
        if not cleanup_errors and frontend_dist.exists():
            try:
                marker_path = frontend_dist / ".documind-browser-owner.json"
                marker = json.loads(marker_path.read_text(encoding="utf-8"))
                if (frontend_dist.parent != frontend_copy or frontend_dist.is_symlink()
                        or marker != {"format": "documind-medical-browser-dist-v1", "run_id": run_id,
                                     "directory": str(frontend_dist)}):
                    raise pg.HarnessSafetyError("frontend build cleanup refused: ownership marker mismatch")
                shutil.rmtree(frontend_dist)
            except Exception as error:
                cleanup_errors.append(f"isolated frontend build cleanup incomplete: {type(error).__name__}")
        if not cleanup_errors:
            try:
                if (root / "ownership.json").is_file():
                    pg.safe_cleanup(root, run_id, pg_bin)
                elif owner_path.is_file():
                    pg.cleanup_partial_run(root, run_id, pg_bin)
                else:
                    pg.remove_created_empty_root(root, run_id, root_identity)
            except Exception as error:
                cleanup_errors.append(f"owned resource cleanup incomplete: {type(error).__name__}")
        protected_after = {port: pg.listener_signature(port) for port in pg.PROTECTED_PORTS}
        if protected_after != protected_before:
            cleanup_errors.append("protected listener identities changed")
        if live_ollama:
            ollama_listener_after = pg.listener_signature(11434)
            if ollama_listener_after != ollama_listener_before:
                cleanup_errors.append("existing Ollama listener identity changed")
    if cleanup_errors:
        print("Cleanup incomplete: " + "; ".join(cleanup_errors), file=sys.stderr)
        print(f"Retained owned run root: {root}", file=sys.stderr)
        return outcome if outcome != 0 else 2
    print("Isolated test app and frontend listeners closed; disposable PostgreSQL identity-checked and cleaned.")
    print("Protected PostgreSQL listener identities unchanged.")
    if live_ollama:
        try:
            loaded_after = local_json(f"{ollama_base_url}/api/ps").get("models", [])
            print(f"Existing Ollama listener retained; loaded models after run: {json.dumps(loaded_after, sort_keys=True)}")
            print(f"Post-inference memory: {json.dumps(memory_snapshot(), sort_keys=True)}")
        except Exception as error:
            print(f"Ollama post-run metadata unavailable: {type(error).__name__}", file=sys.stderr)
    return outcome


if __name__ == "__main__":
    raise SystemExit(main())
