# Dataset Threat Lens (synthetique)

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
| `train.csv` | 6000 | Trafic **normal uniquement**. Seules lignes utilisees pour l'entrainement. |
| `test_normal.csv` | 2000 | Trafic normal **disjoint** (graine 99), jamais utilise pour l'entrainement ni la calibration. |
| `test_attack.csv` | 3000 | Attaques synthetiques etiquetees `label=1`, avec leur profil. |
| `test.csv` | 5000 | Melange des deux populations de test, ordre melange (graine 1234). |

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

| id | Profil | Lignes | Rappel a 0.90 |
|---|---|---|---|
| 0 | credential stuffing | 510 | 1.000 |
| 1 | upload abuse | 501 | 1.000 |
| 2 | spoofed proxy chain | 509 | 0.548 |
| 3 | path traversal | 500 | 0.970 |
| 4 | no UA / low-entropy headers | 473 | 0.992 |
| 5 | credential theft / odd payload | 507 | 1.000 |

## Evaluation tenue a l'ecart

Modele reentraine sur `train.csv` seul, puis score sur `test.csv` :

| Metrique | Valeur |
|---|---|
| Lignes d'entrainement | 6000 |
| Lignes de test | 5000 (2000 normales + 3000 attaques) |
| Rappel (attaques >= seuil) | 0.9170 |
| Taux de faux positifs (normal >= seuil) | 0.1005 |
| Risque median des attaques | 0.9847 |
| Seuil | 0.90 |

Le taux de faux positifs ci-dessus est mesure sur des lignes normales **jamais
vues** : c'est une estimation tenue a l'ecart, pas la propriete de calibration
(≈ 1 - seuil) obtenue quand on remesure sur les lignes d'entrainement.

## Integrite

| Fichier | SHA-256 |
|---|---|
| `train.csv` | `9cb0e6812d659d8e5ca1d3b88fd597efdca9316882b55e913babfc773b5f14dd` |
| `test_normal.csv` | `0390fe12f5ac702850b9222eccfca696465fd8355e99113c8c3416b93ce08919` |
| `test_attack.csv` | `be6e065463d627776df93f6a6b0da8c1d87f88240db04ef3f5f9a08e1a165e80` |
| `test.csv` | `b83375375ff0b3039333ff5d6b42591f1ed5731640060447efcf46cc3d5d9e00` |

## Reproduire

```powershell
python scripts/export_datasets.py
```

Parametres par defaut : 6000 lignes normales d'entrainement
(graine 7), 2000 lignes normales de test
(graine 99), 3000 attaques (memes lignes que la
population d'evaluation du Sprint 1), seuil 0.9.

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
