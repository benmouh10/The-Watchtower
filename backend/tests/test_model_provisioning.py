"""Model artifact provisioning and its health-reporting contract (Sprint 2 #24).

The joblib is deliberately outside git. These tests pin that the loader reports
honestly whether it is usable, and that CI provisions the artifact so a fresh
checkout still has a meaningful health probe.
"""
from pathlib import Path

import httpx
import numpy as np
import pytest

from app.core.config import settings
from app.main import app as main_app
from app.services import threat_model_state
from app.services.cache_service import cache_service
from shared_core.model import AnomalyDetector


REPO_ROOT = Path(__file__).resolve().parents[2]
CI_WORKFLOW = REPO_ROOT / ".github" / "workflows" / "ci.yml"


@pytest.mark.asyncio
async def test_missing_artifact_reports_not_loaded(tmp_path, monkeypatch):
    monkeypatch.setattr(settings, "THREAT_LENS_MODEL_PATH", str(tmp_path / "absent.joblib"))
    assert threat_model_state.model_loaded() is False


@pytest.mark.asyncio
async def test_provisioned_artifact_reports_loaded(tmp_path, monkeypatch):
    path = tmp_path / "threat_lens.joblib"
    X = np.random.default_rng(7).normal(size=(300, 15))
    AnomalyDetector(str(path), seed=7).train(X).persist()

    monkeypatch.setattr(settings, "THREAT_LENS_MODEL_PATH", str(path))
    assert threat_model_state.model_loaded() is True


@pytest.mark.asyncio
async def test_corrupt_artifact_reports_not_loaded(tmp_path, monkeypatch):
    path = tmp_path / "broken.joblib"
    path.write_bytes(b"not a joblib")
    monkeypatch.setattr(settings, "THREAT_LENS_MODEL_PATH", str(path))
    assert threat_model_state.model_loaded() is False


def test_ci_provisions_the_artifact():
    # The Docker image mounts only app/ and tests/, not the repository's CI
    # folder; the check still runs in the host/CI checkout where it lives.
    if not CI_WORKFLOW.is_file():
        pytest.skip("CI workflow is not mounted in this container")
    source = CI_WORKFLOW.read_text(encoding="utf-8")
    assert "shared_core.training" in source or "threat-lens-train" in source
    assert "--out" in source


@pytest.mark.asyncio
async def test_health_exposes_model_and_tts_state(monkeypatch):
    """The gateway probe reports artifact/audio state without gating on either."""
    from app.core.database import get_db

    class _FakeDB:
        async def execute(self, statement):
            return None

    async def _fake_db():
        yield _FakeDB()

    class _FakeRedis:
        async def ping(self):
            return True

    class _FakeSearchRepo:
        def __init__(self):
            self._client = self

        async def ping(self):
            return True

        async def close(self):
            return None

    async def _get_client():
        return _FakeRedis()

    monkeypatch.setattr(cache_service, "_get_client", _get_client)
    monkeypatch.setattr(
        "app.repositories.search_repository.SearchRepository", _FakeSearchRepo
    )
    main_app.dependency_overrides[get_db] = _fake_db
    try:
        transport = httpx.ASGITransport(app=main_app)
        async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
            response = await client.get("/health")
    finally:
        main_app.dependency_overrides.clear()

    assert response.status_code == 200
    data = response.json()
    assert isinstance(data["model_loaded"], bool)
    assert data["model_path"] == settings.THREAT_LENS_MODEL_PATH
    assert set(data["tts"]) == {"provider", "configured"}
    assert isinstance(data["tts"]["configured"], bool)
