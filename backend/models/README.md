# Model artifacts

This directory holds the serialized artifacts consumed at runtime. Artifacts are
**mounted into the containers at `/app/models` through the `model_data` volume**;
they are never trained or fitted on the request path.

## `threat_lens.joblib`

Unsupervised novelty detector for the Threat Lens pipeline.

| Property | Value |
|---|---|
| Loader | `shared_core.model.AnomalyDetector` |
| Payload keys | `forest`, `seed`, `train_decision` |
| Estimator | `sklearn.ensemble.IsolationForest`, 200 trees |
| Input contract | 15 `float64` features from `shared_core.features.extract_feature_vector()` |
| Calibration | 6 000 training anomaly scores (`train_decision`) |
| Seed | 7 |
| Output | continuous calibrated risk in `[0, 1]` |

### Loader contract

```python
from shared_core.model import AnomalyDetector

detector = AnomalyDetector("/app/models/threat_lens.joblib").load()
assert detector.is_loaded
risk = detector.score_risk(feature_vector_15)   # float in [0, 1]
```

The path comes from `settings.THREAT_LENS_MODEL_PATH`
(default `/app/models/threat_lens.joblib`). The Celery worker caches a single
`AnomalyDetector` per process in `app.worker.threat_tasks._get_detector()`: the
joblib is deserialized once and reused for every telemetry task, so there is no
per-request disk read or model fitting. Deserialization happens **once at worker
startup**, via the `worker_ready` signal handler in `app.worker.celery_app`, so
the first telemetry message does not pay the load latency. `_get_detector()`
keeps a self-healing lazy retry: a container that starts before the volume is
populated (or whose warm failed) recovers on a later call instead of locking the
process into an unloaded state. If the artifact still cannot be loaded, scoring
is skipped with `reason=model_unavailable` and traffic keeps flowing (fail-open).

The gateway's own `GET /health` reports `model_loaded` and `model_path` from a
cached, mtime-aware check of the same file. It is informational — a missing
artifact never marks the gateway degraded — but it tells an operator immediately
whether provisioning landed. The sidecar's `:9000/health` reports the live
detector state used for scoring.

The decision policy is **not** part of the artifact: the risk threshold and the
sliding window are read from settings by the worker. Changing them never
requires retraining.

### Reproducing the artifact offline

```powershell
# 1. Generate the two populations from the committed, seeded datasets
python scripts/export_datasets.py          # datasets/threat_lens/*.csv

# 2. Retrain deterministically (seed 7, ~4.5 s, CPU only)
docker compose exec -T backend threat-lens-train --out /app/models/threat_lens.joblib
```

CI provisions the same artifact from the committed seeded traffic before the
backend test job (`python -m shared_core.training --out models/threat_lens.joblib`),
so a fresh checkout never depends on a binary being committed in git.

`train.csv` contains only normal traffic; mixing attacks into it would teach the
detector that attacks are normal. The held-out files (`test_normal.csv`, generated
with seed 99, and `test_attack.csv`) are used only for evaluation. SHA-256
hashes of all four exports are pinned in `datasets/threat_lens/README.md`.

Expected evaluation figures at threshold `0.90`:

| Metric | Value |
|---|---|
| Recall | 0.917 |
| False positive rate | 0.1005 |
| Precision | 0.932 |
| F1 | 0.924 |

The binary file is not byte-stable across retrainings (scikit-learn pickle
serialization of floating-point reductions is not deterministic), but with the
same seed and hyperparameters the predictions agree to within `1e-16`. Do not
use the joblib SHA-256 as a reproducibility check — use the dataset hashes and
the metrics above.

Artifact and loader are covered by `backend/tests/test_threat_model.py` (7 tests).
