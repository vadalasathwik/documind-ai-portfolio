"""Synthetic-only settings factory for unit and integration tests."""

import uuid
from pathlib import Path

from app.config import Settings

TEST_OWNER_ID = "00000000-0000-4000-8000-000000000001"


def make_test_settings(data_dir: Path | None = None, **overrides: object) -> Settings:
    suffix = uuid.uuid4().hex
    defaults: dict[str, object] = {
        "_env_file": None,
        "runtime_environment": "testing",
        "data_dir": data_dir or Path("/private/tmp") / f"documind-test-{suffix}",
        "personal_data_dir": Path("/private/tmp") / f"documind-protected-{suffix}",
        "personal_database_name": "documind_personal",
        "rag_enabled": False,
    }
    defaults.update(overrides)
    return Settings(**defaults)


async def authenticate_test_client(client: object, app: object, username: str = "synthetic-user") -> dict[str, str]:
    runtime = app.state.runtime_id
    headers = {"Origin": "http://127.0.0.1:3000", "X-DocuMind-Runtime-ID": runtime}
    response = await client.post("/api/auth/register", headers=headers,
                                 json={"username": username, "password": "synthetic-password-123"})
    assert response.status_code == 200, response.text
    return {**headers, "X-DocuMind-CSRF": response.json()["csrf_token"]}
