#!/usr/bin/env python3
"""Export reproducible train/test CSV datasets for the Threat Lens model.

The model is unsupervised: it is fitted on NORMAL traffic only. So the export
is not a classic X/y split, it is:

    train.csv          6 000 normal requests      -> the only rows used to fit
    test_normal.csv    2 000 normal requests      -> held out, never fitted
    test_attack.csv    3 000 attack requests      -> labeled 1, never fitted
    test.csv           5 000 mixed rows           -> the file to evaluate on

Key methodological point: the normal rows used for calibration must not be the
same rows used to measure the false-positive rate. The 2 000 test-normal rows
come from a DIFFERENT seed (99) and therefore give an honest FPR estimate.

The attack rows and the train rows are drawn with the same generator stream as
``build_synthetic_traffic`` (seed 7), so a model trained on train.csv is
bit-identical to the one shipped in the model volume.

Usage:
    python scripts/export_datasets.py
    python scripts/export_datasets.py --out-dir datasets/threat_lens
    python scripts/export_datasets.py --n-test-normal 5000 --threshold 0.95

The export also writes a dataset card (README.md) with row counts, SHA-256
hashes and the measured held-out metrics.
"""
from __future__ import annotations

import argparse
import csv
import hashlib
import sys
from pathlib import Path

import numpy as np

REPO_ROOT = Path(__file__).resolve().parent.parent
SHARED_CORE_DIR = REPO_ROOT / "shared_core"
if str(SHARED_CORE_DIR) not in sys.path:
    sys.path.insert(0, str(SHARED_CORE_DIR))

from shared_core.features import FEATURE_NAMES
from shared_core.model import AnomalyDetector
from shared_core.training import (
    build_normal_traffic,
    build_synthetic_traffic_with_profiles,
)

PROFILE_LABELS = {
    0: "credential stuffing",
    1: "upload abuse",
    2: "spoofed proxy chain",
    3: "path traversal",
    4: "no UA / low-entropy headers",
    5: "credential theft / odd payload",
}


def write_csv(
    path: Path,
    X: np.ndarray,
    labels: np.ndarray,
    profiles: np.ndarray | None = None,
) -> None:
    header = list(FEATURE_NAMES) + ["label"]
    if profiles is not None:
        header.append("attack_profile")
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", newline="", encoding="utf-8") as fh:
        writer = csv.writer(fh)
        writer.writerow(header)
        for index, row in enumerate(X):
            record = [repr(float(value)) for value in row]
            record.append(int(labels[index]))
            if profiles is not None:
                profile = int(profiles[index])
                record.append(profile if profile >= 0 else "")
            writer.writerow(record)


def read_csv(path: Path) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
    """Read an exported CSV back, validating the feature contract."""
    with path.open("r", newline="", encoding="utf-8") as fh:
        reader = csv.reader(fh)
        header = next(reader)
        missing = [name for name in FEATURE_NAMES if name not in header]
        if missing:
            raise SystemExit(f"{path}: missing feature columns {missing}")
        positions = [header.index(name) for name in FEATURE_NAMES]
        label_at = header.index("label")
        profile_at = header.index("attack_profile") if "attack_profile" in header else None
        rows: list[list[float]] = []
        labels: list[int] = []
        profiles: list[int] = []
        for row in reader:
            rows.append([float(row[pos]) for pos in positions])
            labels.append(int(row[label_at]))
            profile = row[profile_at] if profile_at is not None else ""
            profiles.append(int(profile) if profile not in ("", None) else -1)
    return (
        np.asarray(rows, dtype=np.float64),
        np.asarray(labels, dtype=np.int64),
        np.asarray(profiles, dtype=np.int64),
    )


def sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as fh:
        for chunk in iter(lambda: fh.read(1 << 20), b""):
            digest.update(chunk)
    return digest.hexdigest()


def evaluate_export(
    out_dir: Path, train_rows: int, threshold: float
) -> dict[str, object]:
    """Fit on train.csv, score test.csv, and break recall down per profile."""
    X_train, _, _ = read_csv(out_dir / "train.csv")
    X_test, y_test, _ = read_csv(out_dir / "test.csv")
    X_attack, _, profiles = read_csv(out_dir / "test_attack.csv")

    detector = AnomalyDetector(str(out_dir / "_eval_only.joblib"), seed=7)
    detector.train(X_train)
    risk = detector.risk(X_test)
    attack_risk = detector.risk(X_attack)

    is_attack = y_test == 1
    metrics = {
        "n_train": int(len(X_train)),
        "n_test": int(len(X_test)),
        "n_test_normal": int((~is_attack).sum()),
        "n_test_attack": int(is_attack.sum()),
        "threshold": float(threshold),
        "recall": float(np.mean(risk[is_attack] >= threshold)),
        "false_positive_rate": float(np.mean(risk[~is_attack] >= threshold)),
        "median_attack_risk": float(np.median(attack_risk)),
        "per_profile": [],
    }
    for profile, label in PROFILE_LABELS.items():
        mask = profiles == profile
        if not mask.any():
            continue
        metrics["per_profile"].append(
            (
                profile,
                label,
                int(mask.sum()),
                float(np.mean(attack_risk[mask] >= threshold)),
            )
        )
    metrics["train_rows_match"] = metrics["n_train"] == train_rows
    return metrics


def write_card(out_dir: Path, args, metrics: dict[str, object], hashes: dict[str, str]) -> None:
    profiles = "\n".join(
        f"| {pid} | {label} | {count} | {recall:.3f} |"
        for pid, label, count, recall in metrics["per_profile"]
    )
    card = f"""# Dataset Threat Lens (synthetique)

Jeu de donnees **entierement synthetique**, genere par le code du projet pour
entrainer et evaluer le modele de detection d'anomalies du Sprint 1. Aucune
donnee reelle, aucun utilisateur, aucune adresse IP reelle n'est presente.

**Genere le** : via `python scripts/export_datasets.py`
**Generateur** : `shared_core/shared_core/training.py`
**Contrat de features** : `shared_core/shared_core/features.py` (`FEATURE_NAMES`, 15 colonnes)
**Modele** : IsolationForest, 200 arbres, graine 7

## Fichiers

| Fichier | Lignes | Role |
|---|---|---|
| `train.csv` | {metrics['n_train']} | Trafic **normal uniquement**. Seules lignes utilisees pour l'entrainement. |
| `test_normal.csv` | {metrics['n_test_normal']} | Trafic normal **disjoint** (graine {args.test_seed}), jamais utilise pour l'entrainement ni la calibration. |
| `test_attack.csv` | {metrics['n_test_attack']} | Attaques synthetiques etiquetees `label=1`, avec leur profil. |
| `test.csv` | {metrics['n_test']} | Melange des deux populations de test, ordre melange (graine 1234). |

## Colonnes

Les 15 premieres colonnes sont exactement `FEATURE_NAMES`, dans l'ordre, calculees
par la meme fonction que le service en production (`extract_feature_vector`) :

`request_rate`, `payload_bytes_log`, `header_count`, `header_entropy`,
`user_agent_present`, `user_agent_length_log`, `content_type_is_json`,
`has_authorization`, `has_forwarded`, `path_depth`, `is_api_path`,
`time_of_day_sin`, `time_of_day_cos`, `endpoint_sensitivity`, `method_num`.

Transformations a connaitre : `payload_bytes_log = log1p(octets du corps)` et
`user_agent_length_log = log1p(longueur du User-Agent)` ; `time_of_day` est
projete en `sin`/`cos` ; `method_num` vaut GET=0, POST=1, PUT=2, PATCH=3,
DELETE=4, autre=5. Toutes les valeurs sont bornees par le code.

Colonnes additionnelles :

| Colonne | Sens |
|---|---|
| `label` | `0` = normal, `1` = attaque |
| `attack_profile` | `0..5` pour les attaques, vide pour le normal |

## Profils d'attaque (`test_attack.csv`)

| id | Profil | Lignes | Rappel a {metrics['threshold']:.2f} |
|---|---|---|---|
{profiles}

## Evaluation tenue a l'ecart

Modele reentraine sur `train.csv` seul, puis score sur `test.csv` :

| Metrique | Valeur |
|---|---|
| Lignes d'entrainement | {metrics['n_train']} |
| Lignes de test | {metrics['n_test']} ({metrics['n_test_normal']} normales + {metrics['n_test_attack']} attaques) |
| Rappel (attaques >= seuil) | {metrics['recall']:.4f} |
| Taux de faux positifs (normal >= seuil) | {metrics['false_positive_rate']:.4f} |
| Risque median des attaques | {metrics['median_attack_risk']:.4f} |
| Seuil | {metrics['threshold']:.2f} |

Le taux de faux positifs ci-dessus est mesure sur des lignes normales **jamais
vues** : c'est une estimation tenue a l'ecart, pas la propriete de calibration
(≈ 1 - seuil) obtenue quand on remesure sur les lignes d'entrainement.

## Integrite

| Fichier | SHA-256 |
|---|---|
| `train.csv` | `{hashes['train.csv']}` |
| `test_normal.csv` | `{hashes['test_normal.csv']}` |
| `test_attack.csv` | `{hashes['test_attack.csv']}` |
| `test.csv` | `{hashes['test.csv']}` |

## Reproduire

```powershell
python scripts/export_datasets.py
```

Parametres par defaut : {args.n_train_normal} lignes normales d'entrainement
(graine {args.train_seed}), {args.n_test_normal} lignes normales de test
(graine {args.test_seed}), {args.n_test_attack} attaques (memes lignes que la
population d'evaluation du Sprint 1), seuil {args.threshold}.

## Limites

- **Synthetique** : les profils d'attaque sont ecrits a la main ; le rappel mesure
  la separation vis-a-vis de ce generateur, pas la detection d'attaques reelles.
- **Pas de validation croisee** : un seul decoupage, graine fixe, pour rester
  reproductible.
- **Pas de precision/accuracy** : sans corpus reel etiquete, ces chiffres
  seraient trompeurs.
- **Les lignes d'attaque sont celles de l'evaluation Sprint 1** : elles n'ont
  jamais servi a l'entrainement, mais elles ont guide le choix du seuil. Les
  lignes normales de test, elles, n'ont jamais ete vues.
"""
    (out_dir / "README.md").write_text(card, encoding="utf-8")


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--out-dir", default=str(REPO_ROOT / "datasets" / "threat_lens"))
    parser.add_argument("--n-train-normal", type=int, default=6000)
    parser.add_argument("--train-seed", type=int, default=7)
    parser.add_argument("--n-test-normal", type=int, default=2000)
    parser.add_argument("--test-seed", type=int, default=99)
    parser.add_argument("--n-test-attack", type=int, default=3000)
    parser.add_argument("--threshold", type=float, default=0.90)
    args = parser.parse_args()

    out_dir = Path(args.out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)

    print(f"[1] Generating train population (normal, seed {args.train_seed})")
    X_train, X_attack, attack_profiles = build_synthetic_traffic_with_profiles(
        n_normal=args.n_train_normal,
        n_attack=args.n_test_attack,
        seed=args.train_seed,
    )
    print(f"    {len(X_train)} normal rows, {len(X_attack)} attack rows")

    print(f"[2] Generating held-out normal population (seed {args.test_seed})")
    X_test_normal = build_normal_traffic(args.n_test_normal, seed=args.test_seed)
    print(f"    {len(X_test_normal)} rows (disjoint from training)")

    print("[3] Writing CSVs")
    zeros_train = np.zeros(len(X_train), dtype=np.int64)
    zeros_test = np.zeros(len(X_test_normal), dtype=np.int64)
    ones_attack = np.ones(len(X_attack), dtype=np.int64)

    write_csv(out_dir / "train.csv", X_train, zeros_train)
    write_csv(out_dir / "test_normal.csv", X_test_normal, zeros_test)
    write_csv(out_dir / "test_attack.csv", X_attack, ones_attack, attack_profiles)

    mixed_X = np.vstack([X_test_normal, X_attack])
    mixed_y = np.concatenate([zeros_test, ones_attack])
    mixed_profiles = np.concatenate([
        np.full(len(X_test_normal), -1, dtype=np.int64),
        attack_profiles,
    ])
    order = np.random.default_rng(1234).permutation(len(mixed_X))
    write_csv(
        out_dir / "test.csv",
        mixed_X[order],
        mixed_y[order],
        mixed_profiles[order],
    )
    print(f"    -> {out_dir}")

    print("[4] Evaluating on the held-out split")
    metrics = evaluate_export(out_dir, len(X_train), args.threshold)
    (out_dir / "_eval_only.joblib").unlink(missing_ok=True)
    print(f"    recall={metrics['recall']:.4f}  "
          f"fpr={metrics['false_positive_rate']:.4f}  "
          f"median_attack_risk={metrics['median_attack_risk']:.4f}")
    for pid, label, count, recall in metrics["per_profile"]:
        print(f"      profile {pid} {label:<32} n={count:<4} recall={recall:.3f}")

    print("[5] Writing dataset card")
    hashes = {
        name: sha256(out_dir / name)
        for name in ("train.csv", "test_normal.csv", "test_attack.csv", "test.csv")
    }
    write_card(out_dir, args, metrics, hashes)

    total = sum((out_dir / name).stat().st_size for name in hashes)
    print(f"[OK] {len(hashes)} CSVs + README.md, {total / 1024 / 1024:.2f} MB")
    if not metrics["train_rows_match"]:
        print("[FAIL] train.csv does not have the expected row count")
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
