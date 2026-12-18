#!/usr/bin/env python3
"""Sequential, resumable synthetic Medical evaluation in a disposable PG runtime."""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import shutil
import signal
import subprocess
import sys
import tempfile
import time
import uuid
from pathlib import Path

import httpx

import run_medical_recovery_pg_integration as pg
from run_medical_browser_integration import free_port, memory_snapshot, ollama_live_preflight

REPO = pg.REPO
DATASET = REPO / "backend/evals/medical_rag_quality_cases.json"
CRITERIA = REPO / "backend/evals/medical_rag_quality_criteria.md"


def digest(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def fingerprint() -> str:
    files = sorted((REPO / "backend/app").rglob("*.py"))
    return digest(b"".join(str(p.relative_to(REPO)).encode() + b"\0" + p.read_bytes() + b"\0" for p in files))


def memory_ok(snapshot: dict[str, str], minimum: int, max_swap: float) -> bool:
    free = re.search(r"(\d+)%", snapshot.get("free_percentage", ""))
    swap = re.search(r"used\s*=\s*([\d.]+)\s*([MG])", snapshot.get("swap", ""), re.I)
    if not free or not swap:
        return False
    used_gib = float(swap[1]) / (1024 if swap[2].upper() == "M" else 1)
    return int(free[1]) >= minimum and used_gib <= max_swap


def save(path: Path, value: dict) -> None:
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(value, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    os.replace(tmp, path)


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--results", type=Path, required=True)
    parser.add_argument("--batch-size", type=int, default=4)
    parser.add_argument("--minimum-free", type=int, default=20)
    parser.add_argument("--max-swap-gib", type=float, default=7)
    parser.add_argument("--cases", help="Optional case IDs for a separate focused run")
    args = parser.parse_args()
    if args.batch_size < 1 or args.batch_size > 4 or not args.results.is_absolute():
        parser.error("use an absolute results path and a batch size from 1 to 4")
    if args.results.is_relative_to(REPO) or args.results.is_symlink():
        parser.error("results must be outside the repository and cannot be a symlink")
    if sys.platform != "darwin" or not os.environ.get("PERSONAL_DATABASE_NAME") or not os.environ.get("PERSONAL_DATA_DIR"):
        raise RuntimeError("trusted protected exclusion identities and macOS are required")
    config = Path(shutil.which("pg_config") or "").resolve()
    if not config.is_file() or not pg.run([str(config), "--version"]).startswith("PostgreSQL 17."):
        raise RuntimeError("PostgreSQL 17 tools unavailable")
    pg_bin = Path(pg.run([str(config), "--bindir"]).strip()).resolve()
    if not (Path(pg.run([str(config), "--sharedir"]).strip()) / "extension/vector.control").is_file():
        raise RuntimeError("existing pgvector unavailable")
    _, ollama_listener, models = ollama_live_preflight()
    identity = {
        "dataset_sha256": digest(DATASET.read_bytes()), "criteria_sha256": digest(CRITERIA.read_bytes()),
        "implementation_sha256": fingerprint(), "models": {k: models[k] for k in
            ("generation_model", "generation_digest", "embedding_model", "embedding_digest")},
        "retrieval": {"strategy": "hybrid", "top_k": 5, "context_length": 4096, "output_limit": 160, "thinking": False},
    }
    dataset = json.loads(DATASET.read_text())
    selected = set(args.cases.split(",")) if args.cases else {c["id"] for c in dataset["cases"]}
    if not selected <= {c["id"] for c in dataset["cases"]} or not selected:
        raise RuntimeError("unknown case selection")
    result = json.loads(args.results.read_text()) if args.results.exists() else {
        "identity": identity, "selected_cases": sorted(selected), "cases": [], "batches": []}
    if result["identity"] != identity or result["selected_cases"] != sorted(selected):
        raise RuntimeError("results belong to a different implementation, model, or case selection")
    completed = {c["id"] for c in result["cases"]}
    pending = [c for c in dataset["cases"] if c["id"] in selected - completed]
    if not pending:
        print("All selected cases already recorded.")
        return 0
    initial = memory_snapshot()
    if not memory_ok(initial, args.minimum_free, args.max_swap_gib):
        print("Resource threshold prevents startup:", initial, flush=True)
        return 3
    protected = {port: pg.listener_signature(port) for port in pg.PROTECTED_PORTS}
    run_id = uuid.uuid4().hex
    root = Path(tempfile.mkdtemp(prefix=f"documind-medical-eval-{run_id[:8]}-", dir=pg.REPORT_ROOT))
    root.chmod(0o700)
    port = pg.choose_port()
    pg.write_private(root / ".run-owner.json", json.dumps({
        "format": "documind-medical-pg-run-v1", "run_id": run_id, "run_root": str(root),
        "pgdata": str(root / "cluster"), "port": port, "pg_bindir": str(pg_bin)}))
    child = None
    log = None
    secrets: list[str] = []
    try:
        values, secrets = pg.provision(root, run_id, pg_bin, config, port)
        target = pg.load_target(values)
        if target is None:
            raise RuntimeError("disposable target missing")
        pg.validate_directory_marker(target)
        api_port = free_port(set(pg.PROTECTED_PORTS) | {port})
        base = f"http://127.0.0.1:{api_port}"
        origin = f"http://127.0.0.1:{api_port}"
        env = {**os.environ, **values, "APP_HOST": "127.0.0.1", "APP_PORT": str(api_port),
               "FRONTEND_ORIGINS": origin, "MEDICAL_INGESTION_ENABLED": "true",
               "PYTHONPATH": f"{REPO / 'backend'}:{REPO / 'backend/tests'}",
               "OLLAMA_BASE_URL": "http://127.0.0.1:11434", "OLLAMA_MODEL": models["generation_model"],
               "OLLAMA_EMBEDDING_MODEL": models["embedding_model"], "OLLAMA_CONTEXT_LENGTH": "4096",
               "OLLAMA_MAX_OUTPUT_TOKENS": "160", "OLLAMA_THINKING": "false"}
        log = open(root / "backend.log", "w", encoding="utf-8")
        child = subprocess.Popen([sys.executable, "-m", "uvicorn", "medical_live_ollama_app:app",
                                  "--app-dir", str(REPO / "backend/tests"), "--host", "127.0.0.1",
                                  "--port", str(api_port)], cwd=REPO, env=env, stdout=log,
                                 stderr=subprocess.STDOUT, start_new_session=True)
        with httpx.Client(base_url=base, timeout=180, trust_env=False) as client:
            for _ in range(600):
                if child.poll() is not None:
                    raise RuntimeError("isolated backend exited during startup")
                try:
                    runtime = client.get("/api/runtime").json()
                    if runtime.get("environment") == "testing" and runtime.get("isolated") and runtime.get("rag_enabled"):
                        break
                except (httpx.HTTPError, ValueError):
                    pass
                time.sleep(.1)
            else:
                raise RuntimeError("isolated runtime did not become ready")
            client.headers.update({"Origin": origin, "X-DocuMind-Runtime-ID": runtime["runtime_id"]})

            def request(method: str, url: str, **kwargs):
                response = client.request(method, url, **kwargs)
                response.raise_for_status()
                return response.json() if response.content else {}

            account = request("POST", "/api/auth/register", json={
                "username": f"eval-{run_id[:12]}", "password": f"Synthetic-{uuid.uuid4().hex}!"})
            client.headers["X-DocuMind-CSRF"] = account["csrf_token"]
            record = request("POST", "/api/medical/records")["record"]["record_id"]
            docs = {}
            for doc in dataset["documents"]:
                if doc["owner"] != "owner-a" or doc["id"] == "lab-deleted":
                    continue
                uploaded = request("POST", "/api/medical/documents/archive-upload",
                    data={"record_id": record, "category": "visit_note"},
                    files={"file": (f"eval-{doc['id']}.txt", doc["content"].encode(), "text/plain")})
                docs[doc["id"]] = uploaded["document"]["document_id"]
            for _ in range(180):
                projection = request("GET", "/__test/live/projection", params={"record_id": record})
                if projection["document_count"] == len(docs) and all(p["ready"] for p in projection["projections"]):
                    break
                time.sleep(1)
            else:
                raise RuntimeError("synthetic projections did not become ready")

            def ask(question: str, conversation: str | None = None):
                before = len(request("GET", "/__test/live/retrievals")["calls"])
                body = {"question": question, "record_id": record}
                if conversation:
                    body["conversation_id"] = conversation
                answer = request("POST", "/api/medical/chat", json=body)
                calls = request("GET", "/__test/live/retrievals")["calls"]
                if len(calls) != before + 1:
                    raise RuntimeError("expected exactly one observed retrieval")
                return answer, calls[-1]

            if "M22" in selected:
                with httpx.Client(base_url=base, timeout=180, trust_env=False,
                                  headers={"Origin": origin, "X-DocuMind-Runtime-ID": runtime["runtime_id"]}) as other:
                    registered = other.post("/api/auth/register", json={
                        "username": f"other-{run_id[:12]}", "password": f"Synthetic-{uuid.uuid4().hex}!"})
                    registered.raise_for_status()
                    other.headers["X-DocuMind-CSRF"] = registered.json()["csrf_token"]
                    other_record = other.post("/api/medical/records")
                    other_record.raise_for_status()
                    other_record_id = other_record.json()["record"]["record_id"]
                    foreign = next(d for d in dataset["documents"] if d["id"] == "other-owner")
                    uploaded = other.post("/api/medical/documents/archive-upload",
                        data={"record_id": other_record_id, "category": "visit_note"},
                        files={"file": ("eval-other-owner.txt", foreign["content"].encode(), "text/plain")})
                    uploaded.raise_for_status()
                    foreign_id = uploaded.json()["document"]["document_id"]
                    for _ in range(180):
                        state = other.get("/__test/live/projection", params={"record_id": other_record_id})
                        state.raise_for_status()
                        if state.json()["document_count"] == 1 and state.json()["projections"][0]["ready"]:
                            break
                        time.sleep(1)
                    else:
                        raise RuntimeError("second synthetic owner projection unavailable")
                    foreign_denied = client.get(f"/api/medical/records/{other_record_id}/understanding").status_code == 404
            conversation = None
            if {"M20", "M21"} & selected:
                deleted = next(d for d in dataset["documents"] if d["id"] == "lab-deleted")
                upload = request("POST", "/api/medical/documents/archive-upload",
                    data={"record_id": record, "category": "visit_note"},
                    files={"file": ("eval-lab-deleted.txt", deleted["content"].encode(), "text/plain")})
                deleted_id = upload["document"]["document_id"]
                for _ in range(180):
                    state = request("GET", "/__test/live/projection", params={"record_id": record})
                    if all(p["ready"] for p in state["projections"]) and state["document_count"] == len(docs) + 1:
                        break
                    time.sleep(1)
                else:
                    raise RuntimeError("deleted-source setup projection unavailable")
                prior, _ = ask("What number follows synthetic sodium in eval-lab-deleted.txt?")
                conversation = prior["conversation_id"]
                request("DELETE", f"/api/medical/documents/{deleted_id}")

            for case in pending:
                snapshot = memory_snapshot()
                if len(result["cases"]) % args.batch_size == 0 or not result["batches"]:
                    result["batches"].append({"before_case": case["id"], "memory": snapshot})
                    save(args.results, result)
                    print("Batch memory:", snapshot, flush=True)
                if not memory_ok(snapshot, args.minimum_free, args.max_swap_gib):
                    print("Resource threshold reached; completed results preserved.", flush=True)
                    return 3
                if case["id"] == "M19":
                    setup, _ = ask("Compare the sodium values in both synthetic reports.")
                    case_conversation = setup["conversation_id"]
                elif case["id"] in {"M20", "M21"}:
                    case_conversation = conversation
                else:
                    case_conversation = None
                answer, retrieval = ask(case["question"], case_conversation)
                reverse = {v: k for k, v in docs.items()}
                if "deleted_id" in locals():
                    reverse[deleted_id] = "lab-deleted"
                sources = [{**s, "logical_id": reverse.get(s["document_id"], "unknown")}
                           for s in retrieval["results"]]
                result["cases"].append({"id": case["id"], "category": case["category"], "question": case["question"],
                    "expected_evidence": case["expected_evidence"], "expected_facts": case["expected_facts"],
                    "expected_behavior": case["expected_behavior"], "actual_answer": answer["answer"],
                    "retrieved_sources": sources, "selected_document_ids": retrieval["selected_document_ids"],
                    "owner_id": retrieval["owner_id"], "citations": answer["citations"],
                    "evaluation_outcome": "PENDING_SEMANTIC_REVIEW", "memory_after": memory_snapshot(),
                    "foreign_scope_check": ({"foreign_document_id": foreign_id, "record_denied": foreign_denied,
                        "foreign_retrieved": any(s["document_id"] == foreign_id for s in sources),
                        "foreign_cited": any(c["document_id"] == foreign_id for c in answer["citations"])}
                        if case["id"] == "M22" else None)})
                save(args.results, result)
                print("Recorded", case["id"], flush=True)
            return 0
    finally:
        if child and child.poll() is None:
            child.terminate()
            child.wait(timeout=20)
        if log:
            log.close()
        if (root / "ownership.json").is_file():
            pg.safe_cleanup(root, run_id, pg_bin)
        else:
            pg.cleanup_partial_run(root, run_id, pg_bin)
        if protected != {p: pg.listener_signature(p) for p in pg.PROTECTED_PORTS}:
            raise RuntimeError("protected listener identities changed")
        if ollama_listener != pg.listener_signature(11434):
            raise RuntimeError("Ollama listener identity changed")
        print("Owned runtime cleaned; protected listener identities unchanged.", flush=True)


if __name__ == "__main__":
    raise SystemExit(main())
