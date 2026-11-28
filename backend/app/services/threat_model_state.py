"""Cheap, cached view of the Threat Lens artifact for the health probe.

The scoring sidecar already reports ``model_loaded`` from its live detector. The
gateway does not score traffic itself, so loading the joblib on every ``/health``
call would waste CPU; this module keeps one detector per artifact path+mtime and
re-reads only when the file changes (e.g. provisioning after boot). A missing or
corrupt artifact simply reports ``False`` — Threat Lens is fail-open.
"""
from __future__ import annotations

from pathlib import Path
from threading import Lock

from app.core.config import settings

_lock = Lock()
_state = {"path": None, "mtime": None, "detector": None}


def model_loaded() -> bool:
    """Whether the configured artifact is present and deserialisable."""
    raw_path = settings.THREAT_LENS_MODEL_PATH or ""
    if not raw_path:
        return False
    path = Path(raw_path)
    try:
        if not path.is_file():
            return False
        mtime = path.stat().st_mtime_ns
    except OSError:
        return False

    with _lock:
        if (
            _state["path"] == str(path)
            and _state["mtime"] == mtime
            and _state["detector"] is not None
        ):
            return bool(_state["detector"].is_loaded)

        from shared_core.model import AnomalyDetector

        detector = AnomalyDetector(str(path))
        try:
            detector.load()
        except Exception:
            return False
        _state.update(path=str(path), mtime=mtime, detector=detector)
        return bool(detector.is_loaded)


__all__ = ["model_loaded"]
