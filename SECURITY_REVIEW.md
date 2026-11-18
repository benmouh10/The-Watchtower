# Dossier de revue — The Watchtower

**Version** 2.0 — synthèse pour la revue avec un expert en sécurité système
**Date** 4 novembre 2026
**Commit** `4ec097a` — branche `newFrontend`
**Objet** présenter la démarche sécurité du projet, puis l'innovation **Sprint 1 : Threat Lens**
et le **modèle de prédiction** qui la porte.

> Ce document est une synthèse. Il décrit les standards respectés, l'architecture de
> détection et les garanties du modèle, sans entrer dans le détail des configurations.

---

## 1. Démarche sécurité

Le projet applique une approche **defense in depth** : chaque requête traverse plusieurs
couches indépendantes, et une erreur dans une couche ne suffit pas à compromettre le système.

```
Navigateur
   │
   ▼
[1] Frontend Next.js        garde d'interface /admin
   │
   ▼
[2] Middleware edge         Threat Lens : 403 si identité bloquée
   │
   ▼
[3] Rate limiting           Redis, paliers auth / authentifié / invité
   │
   ▼
[4] Authentification        JWT + révocation + compte bloqué
   │
   ▼
[5] Autorisation RBAC       GUEST < AUTH_USER < JOURNALIST < ADMIN
   │
   ▼
[6] Contrôleurs / services  validation Pydantic, ORM, règles métier
   │
   ▼
[7] Données                 PostgreSQL, Redis, Elasticsearch
```

### 1.1 Standards et principes de référence

Le projet s'aligne sur les principes suivants, sans revendiquer une certification formelle.

| Référence | Principe appliqué | Mise en œuvre dans The Watchtower |
|---|---|---|
| **OWASP Top 10 — A01** | Contrôle d'accès | RBAC hiérarchique, garde `ADMIN` au niveau du routeur, test « deny-by-default » qui recense toute route anonyme |
| **OWASP Top 10 — A02** | Cryptographie | bcrypt pour les mots de passe, JWT HS256 à durée courte, HSTS en production, aucun secret versionné |
| **OWASP Top 10 — A03** | Injection | Schémas Pydantic, ORM SQLAlchemy, pas de SQL dynamique dans les routes, features bornées |
| **OWASP Top 10 — A04** | Conception sûre | Modèle de menace, décisions fail-open explicites, blocage réversible et auditable |
| **OWASP Top 10 — A05** | Mauvaise configuration | Configuration par environnement, validateurs de production, en-têtes de sécurité, images non-root |
| **OWASP Top 10 — A06** | Composants vulnérables | Dépendances épinglées, `npm audit` exécuté, mise à jour Next.js planifiée |
| **OWASP Top 10 — A07** | Authentification | Politique de mot de passe, rate-limit dédié à l'authentification, expiration et révocation des jetons |
| **OWASP Top 10 — A09** | Journalisation | Logs structurés, rédaction des secrets, feed de blocages et timeline |
| **OWASP Top 10 — A10** | SSRF | Surface identifiée (fact-check) ; filtrage des URL sortantes prévu au durcissement |
| **OWASP ASVS 4.0** | Vérification applicative | Contrôles V2 (auth), V3 (session), V4 (accès), V5 (validation), V7 (logs), V9 (communication), V14 (configuration) |
| **OWASP API Security Top 10** | Sécurité API | Authentification par jeton, autorisation par rôle, limitation de débit, inventaire des routes |
| **NIST SP 800-63B** | Mots de passe | Longueur minimale, limite de 72 octets (bcrypt), denylist des mots de passe courants |
| **CIS Docker Benchmark** | Conteneurs | Images de production non-root, pas de mode privilégié, réseau dédié, healthchecks |
| **12-factor** | Configuration et logs | Configuration par variables d'environnement, logs vers stdout, processus sans état |

### 1.2 Contrôles en place

**Authentification et sessions**
- Mots de passe hachés avec bcrypt ; politique de robustesse centralisée (8 caractères minimum,
  72 octets maximum, 3 classes de caractères, denylist).
- JWT signé HS256, expiration 30 minutes, claim `sub` vérifié, rôle relu en base à chaque
  requête (le rôle du jeton n'est pas fait confiance).
- Déconnexion réelle : le jeton est révoqué dans Redis jusqu'à son expiration.
- Comptes bloqués refusés à l'authentification et sur les routes protégées.

**Autorisation**
- Hiérarchie unique `GUEST < AUTH_USER < JOURNALIST < ADMIN`, réutilisée par tous les
  contrôleurs.
- Routes `/api/v1/admin/*` protégées au niveau du routeur, pas seulement au cas par cas.
- Test d'inventaire : toute route accessible anonymement doit être explicitement allowlistée,
  sinon la CI échoue.
- Le frontend ne décide pas des droits : il masque l'interface, le backend tranche.

**Protection des entrées et des ressources**
- Validation des payloads par Pydantic (types, longueurs, formats).
- Limitation de débit Redis à trois paliers : authentification (10/min), utilisateur
  authentifié (120/min), invité (30/min).
- Features du modèle bornées et clipées : une valeur aberrante ne peut pas faire déborder le
  calcul.
- Réponses d'erreur génériques côté authentification (pas de distinction e-mail / mot de passe).

**Transport et en-têtes**
- En-têtes de sécurité sur l'API : `X-Content-Type-Options`, `X-Frame-Options`,
  `Referrer-Policy`, `Permissions-Policy`, `Cross-Origin-*`, CSP `frame-ancestors 'none'`.
- HSTS uniquement en production, pour ne pas casser le développement local en HTTP.
- CORS restreint aux origines configurées.

**Secrets et journalisation**
- `.env` ignoré par Git et exclu du build Docker ; aucun secret d'API ou clé privée trouvé
  dans les fichiers suivis.
- Validation au démarrage : refus d'une `SECRET_KEY` vide, égale au placeholder ou trop courte
  en production ; refus d'un SMTP de test en production.
- Logs structurés (structlog) avec rédaction des secrets et des identifiants d'URL.
- Aucun mot de passe, jeton ou clé d'API écrit dans les logs.

**Infrastructure et chaîne CI**
- Réseau Docker dédié, healthchecks, depends_on conditionnels.
- Images de production non-root (`globelens`, `nextjs`), builds multi-étages.
- CI : tests backend, `tsc`, lint (non bloquant), build frontend, publication d'images GHCR.
- Aucun `dangerouslySetInnerHTML`, `eval` ou `new Function` dans le frontend.

**Threat Lens**
- Fail-open assumé : une panne de Redis ou l'absence du modèle désactive la détection, elle
  ne coupe pas l'API.
- Buffers bornés (feed de 500 entrées, timeline de 1000 scores) pour éviter la croissance
  illimitée.
- Whitelist opérateur honorée par le middleware, l'authentification, le worker et la fonction
  de blocage.
- Blocage réversible : marqueur Redis avec TTL, ligne durable `blocked_ips`, entrée de feed,
  API d'unblock.

### 1.3 Arbitrages assumés

- **Fail-open** sur le rate-limit et Threat Lens : la disponibilité prime sur la sécurité en
  cas de panne. C'est un choix explicite, à valider avec l'expert.
- **IP privées en watch-only** : le trafic local n'est jamais bloqué pour ne pas verrouiller
  l'opérateur hors de son propre stack.
- **Blocage par identité réseau** : le modèle décide par IP ; derrière un proxy, l'attribution
  dépend de la configuration de `X-Forwarded-For`.
- **Modèle non supervisé** : pas de corpus réel d'attaques, donc pas de métrique de précision
  « terrain » ; la validation se fait sur des attaques synthétiques.

---

## 2. Sprint 1 — Threat Lens

### 2.1 Objectif

Détecter un client abusif **au niveau de l'edge**, le bloquer après plusieurs anomalies dans
une fenêtre courte, et rendre ce blocage **visible, auditable et réversible**, sans impacter
les clients légitimes.

### 2.2 Flux d'une requête

```
Requête
  │
  ├─► [edge] Threat Lens vérifie Redis : threat:blocked:<ip>
  │        └─ marqueur présent → 403 immédiat
  │
  └─► sinon, la requête passe et une télémétrie est publiée
           │
           ▼
     file Celery dédiée « threat »
           │
           ▼
     worker : reconstruit l'événement, calcule le débit,
              extrait 15 features, score le modèle
           │
           ├─ risque < seuil → événement normal, score enregistré
           └─ risque >= seuil → anomalie ajoutée à la fenêtre (5)
                    │
                    └─ 2 anomalies dans la fenêtre → blocage
                             ├─ marqueur Redis TTL 1 h
                             ├─ ligne blocked_ips (audit)
                             └─ entrée de feed opérateur
```

### 2.3 Garanties

| Garantie | Mise en œuvre |
|---|---|
| Blocage effectif | 403 renvoyé par le middleware avant le contrôleur |
| Pas de faux blocage d'un client honnête | Vérifié dans la démo : client honnête 200 pendant que l'attaquant reçoit 403 |
| Décision hors du chemin de requête | File Celery dédiée, le scoring ne bloque pas la réponse |
| Blocage temporaire | TTL Redis de 1 h, ligne `blocked_ips` datée |
| Blocage réversible | `POST /admin/threat/blocks/{ip}/unblock` : marqueur, fenêtre et compteur de débit supprimés |
| Blocage manuel | `POST /admin/threat/blocks` pour une IP que le modèle n'a pas flaggée |
| Allow-list | Une IP whitelistée n'est jamais bloquée, même si le modèle la flagge |
| Traçabilité | Feed opérateur, timeline des scores, ligne durable en base |
| Résilience | Fail-open si le modèle ou Redis est indisponible |
| Respect de la vie privée locale | IP privées en watch-only, jamais bloquées |

### 2.4 Preuves de validation

Le document `SPRINT1_PROOF.md` contient les commandes et les sorties observées :

- modèle réellement chargé : **200 arbres, 15 features, 6000 échantillons de calibration** ;
- client honnête : **HTTP 200** ;
- attaquant : **HTTP 401** puis **HTTP 403** après deux anomalies ;
- blocage live observé en **0,7 s**, avec un risque de **0,9842** ;
- ligne `blocked_ips` avec `source=THREAT_LENS` et le score ;
- déblocage vérifié : retour immédiat à **HTTP 200** ;
- suite de tests Threat Lens verte (107 tests dédiés au moment de Sprint 1 ; 137 avec les
  tests transverses auth/RBAC/JWT/headers).

### 2.5 Les trois scripts de validation, un par un

Trois scripts couvrent trois niveaux de preuve différents. Ils se complètent : le premier
valide la logique sans infrastructure, le deuxième la vraie stack, le troisième produit la
démonstration visuelle attendue par un opérateur.

| Script | Ce qu'il prouve | Prérequis | Durée |
|---|---|---|---|
| `validate_threat_lens_e2e.py` | la logique complète : middleware → worker → seuil → marqueur Redis → 403 | Python + modèle local | ~10 s |
| `validate_threat_lens_e2e.py --live` | la même chaîne contre les conteneurs réels (Redis, Celery, base, scorer) | stack Docker démarrée | ~15 s |
| `demo_attack.py` | le blocage **visible dans le dashboard** en quelques secondes, et sa réversibilité | stack Docker + compte admin | ~5 s |

Dans les trois cas, le code de sortie est `0` si toutes les assertions passent, `1` sinon.
Les scripts sont donc utilisables tels quels dans une CI ou une revue.

---

#### 2.5.1 `python scripts/validate_threat_lens_e2e.py` — mode intégré

**Ce qu'il fait.** Il monte en un seul processus une application Starlette minimale avec deux
routes (`/api/v1/articles`, `/api/v1/auth/login`), y branche le vrai `ThreatLensMiddleware`,
puis remplace les dépendances externes par des doubles :

- Redis → `FakeRedis` en mémoire ;
- persistance `blocked_ips` → dictionnaire en mémoire ;
- file Celery → exécution synchrone de la tâche de scoring.

Le modèle est chargé depuis `backend/models/threat_lens.joblib`. S'il est absent, le script en
entraîne un à la volée (2 000 échantillons normaux, 1 000 attaques) — volontairement plus petit
que l'artefact de production, pour rester rapide.

**Ce qu'il vérifie, étape par étape :**

1. le modèle est chargé, le seuil et la fenêtre sont affichés ;
2. trois requêtes d'un client honnête (`198.51.100.15`) retournent `200` et **aucun** marqueur
   de blocage n'est écrit ;
3. deux requêtes d'attaque (`203.0.113.99`, sans User-Agent ni Authorization, corps énorme)
   déclenchent la fenêtre : marqueur Redis posé et ligne `blocked_ips` insérée ;
4. la troisième requête de l'attaquant reçoit `403`, tandis que le client honnête reste à `200` ;
5. l'endpoint de diagnostic `/score` renvoie le risque calibré et les 15 features, en `GET`
   comme en `POST`.

**Sortie attendue (extrait réel) :**

```
======================================================================
  1. Initializing Threat Lens Integrated Environment
======================================================================
  [OK] Model loaded from: ...\backend\models\threat_lens.joblib
  [OK] Risk threshold: 0.9
  [OK] Min anomalies to block: 2

======================================================================
  2. Normal Traffic Verification
======================================================================
  Request 1 from normal IP 198.51.100.15 -> HTTP 200
  Request 2 from normal IP 198.51.100.15 -> HTTP 200
  Request 3 from normal IP 198.51.100.15 -> HTTP 200
  [OK] Normal IP 198.51.100.15 is NOT blocked (status: allowed)

======================================================================
  3. Synthetic Attack Traffic & Anomaly Blocking
======================================================================
  Attack Request 1 from 203.0.113.99 -> HTTP 200 (telemetry enqueued & scored)
  Attack Request 2 from 203.0.113.99 -> HTTP 200 (anomalies >= 2)
  [OK] Redis marker SET: threat:blocked:203.0.113.99 = 1
  [OK] blocked_ips row inserted: IP=203.0.113.99, risk=0.9xxx, blocked_by=auto
  Attack Request 3 from 203.0.113.99 -> HTTP 403 Forbidden (Edge Dropped!)
  [OK] Edge block verified: 403 Forbidden returned instantly
  [OK] Legitimate client unaffected: HTTP 200 OK

======================================================================
  4. Scoring Diagnostic Endpoint (/score)
======================================================================
  GET /score -> identity: 203.0.113.99, risk: 0.9xxx, violates: True
  POST /score -> identity: 203.0.113.99, risk: 0.9xxx, violates: True
  Features evaluated (15 total): [...]

======================================================================
  SPRINT 1 VALIDATION SUCCESSFUL: ALL CHECKS PASSED!
======================================================================
```

**Comment le lire.** Les deux premières requêtes d'attaque répondent `200` : c'est normal, le
blocage n'est pas encore décidé. La troisième est la preuve : le middleware refuse **avant** le
contrôleur. Les lignes `[OK]` sont des assertions : si l'une échoue, le script s'arrête sur une
trace et renvoie `1`.

**Sa limite.** Rien n'est réel : ni Redis, ni Celery, ni PostgreSQL. Ce mode prouve la logique et
le modèle, pas le câblage. D'où le mode suivant.

---

#### 2.5.2 `python scripts/validate_threat_lens_e2e.py --live` — vraie stack Docker

**Ce qu'il fait.** Mêmes intentions, zéro mock. Le script parle HTTP au gateway
(`http://localhost:8000`) et au scorer (`http://localhost:9000`), comme le ferait un client.
Le gateway publie la télémétrie sur Redis, le worker Celery la consomme et score avec le modèle
monté depuis le volume partagé.

Deux précautions rendent le résultat fiable :

- il commence par `GET /health` sur le scorer et **échoue** si `model_loaded` est faux — sinon un
  succès ne prouverait rien ;
- il tire une adresse **TEST-NET** aléatoire à chaque exécution (`198.51.100.0/24` pour l'honnête,
  `203.0.113.0/24` pour l'attaquant), pour qu'un blocage résiduel d'une démo précédente ne fasse
  pas passer un test. Les options `--normal-ip` et `--attack-ip` figent les adresses.

**Déroulé :**

| Étape | Vérification |
|---|---|
| `[1]` | scorer joignable et modèle chargé |
| `[2]` | client honnête : 3 × `200` avec en-têtes de navigateur réalistes |
| `[3]` | attaquant : jusqu'à 8 requêtes espacées de 0,4 s, jusqu'au `403` |
| `[4]` | le client honnête est toujours à `200` après le blocage |
| `[5]` | rappel des commandes d'inspection (Redis, base, API admin, unblock) |

**Sortie attendue (extrait réel) :**

```
======================================================================
  LIVE validation against the running stack
======================================================================
  gateway: http://localhost:8000
  scorer : http://localhost:9000
  honest : 198.51.100.137   attacker: 203.0.113.84

[1] GET /health -> 200 {'status': 'ok', 'model_loaded': True, ...}
    [OK] model loaded from the shared volume

[2] Honest client 198.51.100.137 -> GET /api/v1/events/latest
    request 1: HTTP 200
    request 2: HTTP 200
    request 3: HTTP 200
    [OK] honest client served 200, three times

[3] Attacker 203.0.113.84 -> POST /api/v1/auth/login (<= 8 hits)
    hit 1: HTTP 401
    hit 2: HTTP 401
    hit 3: HTTP 403
    [OK] edge drop: HTTP 403 'This client is temporarily blocked because it was
    flagged as abusive traffic. Try again later.'

[4] Honest client after the block -> HTTP 200
    [OK] honest client still served 200

[5] Operator evidence
    redis:  docker compose exec -T cache redis-cli ... KEYS 'threat:blocked:203.0.113.84'
    audit:  docker compose exec -T db psql ... SELECT ... FROM blocked_ips WHERE ip = '...'
    admin:  GET http://localhost:8000/api/v1/admin/threat/blocks  (as an admin bearer token)
    undo :  POST http://localhost:8000/api/v1/admin/threat/blocks/203.0.113.84/unblock
    [OK] block is live for 203.0.113.84; unblock is one API call away

======================================================================
  LIVE VALIDATION PASSED: telemetry -> model -> block -> 403
======================================================================
```

**Comment le lire.** Les `401` sont la réponse normale de `/auth/login` à des identifiants
invalides : l'attaque atteint bien l'application. Le `403` qui suit est la seule preuve qui
compte, et le script vérifie son **corps** (`temporarily blocked`) pour être sûr qu'il vient de
Threat Lens et pas d'une autre règle.

**Échecs explicites.** Le script nomme la cause plutôt que d'afficher un `FAIL` muet :
modèle non chargé, client honnête déjà bloqué, `429` du rate-limit arrivé avant le `403`, ou
worker qui ne consomme pas la file `threat`.

---

#### 2.5.3 `python scripts/demo_attack.py` — la démo Sprint 2, visible dans l'interface

**Ce qu'il fait.** C'est le script de démonstration, pas de validation : il produit un blocage
réel, puis **laisse volontairement l'attaquant bloqué** pour que l'opérateur ouvre le dashboard
et clique lui-même sur **Unblock**. Le blocage est ainsi observé des deux côtés : API et interface.

**Déroulé :**

1. `GET /health` — le gateway doit répondre ;
2. trois requêtes honnêtes (User-Agent Chrome, `Accept-Language`) doivent rester à `200` ;
3. rafale d'attaques : jusqu'à 10 requêtes espacées de 0,35 s, plafonnées à 30 s, jusqu'au `403` ;
4. connexion admin, puis lecture de `GET /admin/threat/blocks` pour afficher **ce que le
   dashboard va rendre** : source, risque, état actif, motif, et verdict du feed
   (`BLOCKED` si `enforced=true`, `WATCH` sinon) ;
5. le client honnête est encore à `200` : pas de dommage collatéral ;
6. rappel de l'URL du dashboard et de la commande de déblocage.

**Sortie attendue (extrait de la démo réelle) :**

```
======================================================================
  Threat Lens - Sprint 2 live demo
======================================================================
  gateway   : http://localhost:8000
  dashboard : http://localhost:3000/admin/dashboard
  honest    : 198.51.100.212
  attacker  : 203.0.113.152

[1] GET /health -> HTTP 200
    [OK] gateway healthy

[2] Honest client 198.51.100.212 -> GET /api/v1/events/latest
    request 1: HTTP 200
    request 2: HTTP 200
    request 3: HTTP 200
    [OK] honest client served 200 three times

[3] Attacker 203.0.113.152 -> POST /api/v1/auth/login (<= 10 hits, 0.35s apart)
    hit 1: HTTP 401
    hit 2: HTTP 403
    [OK] blocked after 0.7s with the Threat Lens 403

[4] What the dashboard shows
    block: source=THREAT_LENS risk_score=0.9842 active=True reason=anomalous_x2_risk_0.98
    feed : verdict=BLOCKED reason=anomalous_x2_risk_0.98
    [OK] admin API already exposes the decision

[5] Honest client after the block -> HTTP 200
    [OK] honest client still served 200

[6] Next step
    Open http://localhost:3000/admin/dashboard and look at the Threat Intelligence panel.
    The attacker row is BLOCKED; click Unblock and the next request is 200.
```

**Comment le lire.** `blocked after 0.7s` est le délai entre la première requête et le `403` —
c'est la réactivité annoncée. `risk_score=0.9842` est le risque calibré qui a déclenché la
décision. `active=True` indique que le marqueur Redis est encore posé : c'est exactement la ligne
que l'interface affiche en rouge, avec le bouton **Unblock**.

**Options utiles.**

```powershell
python scripts/demo_attack.py --attack-ip 203.0.113.42   # adresse fixe et reproductible
python scripts/demo_attack.py --unblock                    # libère l'IP à la fin
python scripts/threat_ops.ps1 -List                        # état courant côté admin
python scripts/threat_ops.ps1 -Unblock 203.0.113.42        # déblocage hors interface
```

Sans `--unblock`, l'IP reste bloquée une heure au maximum (TTL Redis) ; c'est le comportement
voulu pour la démo, et `--unblock` ou le bouton du dashboard la libèrent immédiatement.

---

## 3. Le modèle de prédiction

### 3.1 Problème

Nous n'avons pas de corpus réel étiqueté « attaque » / « normal ». Un modèle supervisé
classique est donc impossible à entraîner sérieusement. Nous avons choisi une **détection
d'anomalies non supervisée** : le modèle apprend à quoi ressemble un trafic normal, et
signale tout ce qui s'en éloigne.

### 3.2 Données d'entraînement

| Population | Taille | Usage |
|---|---|---|
| Trafic **normal** synthétique | 6000 échantillons | Entraînement du modèle |
| Trafic **d'attaque** synthétique | 3000 échantillons | Validation uniquement |

Les attaques synthétiques couvrent des formes réalistes : credential stuffing sur les
endpoints d'authentification, corps de requête surdimensionnés, User-Agent absent ou
anormal, `X-Forwarded-For` spoofé, chemins anormalement profonds.

Point important : **le modèle est entraîné uniquement sur le trafic normal**. Les attaques ne
servent qu'à mesurer si elles tombent bien au-delà de la population normale. C'est le principe
de la novelty detection.

Les deux populations sont exportables en CSV, de façon reproductible :

```powershell
python scripts/export_datasets.py     # -> datasets/threat_lens/
```

| Fichier | Lignes | Rôle |
|---|---|---|
| `train.csv` | 6 000 | trafic normal, **seules** lignes d'entraînement |
| `test_normal.csv` | 2 000 | trafic normal **disjoint** (graine 99), jamais vu à l'entraînement |
| `test_attack.csv` | 3 000 | attaques étiquetées `label=1`, avec leur profil |
| `test.csv` | 5 000 | mélange des deux populations de test |

Le `train.csv` exporté reproduit **exactement** l'artefact livré : mêmes lignes, mêmes 200
arbres, même vecteur de calibration. Un `README.md` accompagne les fichiers (colonnes, SHA-256,
métriques mesurées).

### 3.3 Features

Les 15 features sont toutes **bornées, peu coûteuses et robustes aux entrées malformées**.
La même fonction `extract_feature_vector` est utilisée à l'entraînement et en production,
ce qui évite le décalage train/serve.

| Famille | Features |
|---|---|
| Débit | `request_rate` (requêtes / 60 s) |
| Taille | `payload_bytes_log` (log1p de la taille du corps) |
| En-têtes | `header_count`, `header_entropy`, `user_agent_present`, `user_agent_length_log` |
| Contexte | `content_type_is_json`, `has_authorization`, `has_forwarded` |
| URL | `path_depth`, `is_api_path`, `endpoint_sensitivity` |
| Temps | `time_of_day_sin`, `time_of_day_cos` |
| Méthode | `method_num` (GET=0 … DELETE=4, autre=5) |

### 3.4 Modèle

- **IsolationForest** de scikit-learn, **200 arbres**.
- Entraîné sur les 6000 échantillons normaux uniquement.
- `contamination="auto"`, graine fixe (`seed=7`) pour la reproductibilité.
- Le modèle et les scores de calibration sont sérialisés dans un artefact `joblib`, chargé une
  fois par processus worker.

### 3.5 Calibration du risque

Un IsolationForest produit un score d'isolement brut, difficile à interpréter. Nous le
transformons en **risque 0..1** :

> risque = proportion d'échantillons normaux de calibration qui sont **moins anormaux** que
> l'échantillon courant.

Conséquences :
- risque proche de 0 → comportement typique ;
- risque proche de 1 → comportement aussi extrême que les cas les plus isolés du normal ;
- le seuil de blocage est **0,90** par défaut, et il est exposé par l'API pour que l'UI ne le
  code pas en dur.

### 3.6 Décision de blocage

Le modèle ne bloque pas une requête isolée. La décision est **fenêtrée** :

- chaque requête reçoit un score et un flag « anomalie » si `risque >= 0,90` ;
- les 5 derniers flags sont conservés par identité ;
- un blocage est déclenché à partir de **2 anomalies dans la fenêtre** ;
- le blocage écrit un marqueur Redis (TTL 1 h), une ligne `blocked_ips` et une entrée de feed ;
- une IP whitelistée est downgradée en watch-only ;
- une IP privée est watch-only si le mode démo local est actif.

Ce découplage est volontaire : le modèle fournit un **signal**, la couche de décision fournit
une **politique**. On peut changer le seuil ou la fenêtre sans réentraîner le modèle.

### 3.7 Évaluation

L'évaluation mesure deux choses sur les données synthétiques :

- **rappel** : proportion d'attaques synthétiques au-dessus du seuil ;
- **taux de faux positifs** : mesuré sur les 2 000 lignes normales **tenues à l'écart**, jamais
  utilisées pour l'entraînement ni la calibration.

Mesures obtenues sur le split exporté, seuil 0,90 :

| Métrique | Valeur |
|---|---|
| Rappel sur 3 000 attaques | **0,917** |
| Taux de faux positifs sur 2 000 normales disjointes | **0,1005** |
| Risque médian des attaques | **0,9847** |

Le rappel n'est pas uniforme selon le profil d'attaque, ce qui est précisément l'intérêt de
l'exercice :

| Profil | Rappel |
|---|---|
| credential stuffing, upload abusif, vol d'identifiants | 1,000 |
| en-têtes sans User-Agent / faible entropie | 0,992 |
| path traversal | 0,970 |
| **proxy spoofé (`X-Forwarded-For`)** | **0,548** |

Le profil « proxy spoofé » imite volontairement un GET légitime (User-Agent normal, en-tête
d'autorisation, débit modéré) : seul `has_forwarded` le distingue, et il passe sous le seuil une
fois sur deux. C'est une faiblesse connue, atténuée mais non annulée par la fenêtre « 2 anomalies
sur 5 ».

Le taux de faux positifs par requête (≈ 10 %) n'est pas le taux de faux blocages : la fenêtre
« 2 anomalies sur 5 » et le TTL court limitent l'impact d'une requête normale aberrante. La
démo Sprint 1 vérifie explicitement qu'un client honnête reste à 200 pendant le blocage.

### 3.8 Limites du modèle

- **Données synthétiques** : pas de benchmark réel ; les chiffres de rappel sont indicatifs.
- **Concept drift** : si le trafic légitime change, le modèle doit être réentraîné.
- **Évasion** : un attaquant qui imite le trafic normal peut passer ; les features de débit et
  d'entropie rendent l'imitation coûteuse, mais ce n'est pas une garantie absolue.
- **Identité réseau** : le modèle décide par IP ; derrière un proxy, l'attribution dépend de la
  configuration de l'en-tête transféré.
- **Artefact `joblib`** : le chargement d'un pickle doit être protégé par une vérification
  d'intégrité en production.
- **Fail-open** : une panne de Redis ou l'absence du modèle désactive la détection.

### 3.9 Pourquoi cette approche est défendable

- **Unsupervised** : adaptée à un contexte où aucun corpus d'attaques réel n'est disponible.
- **Pipeline unique** : les mêmes features servent à l'entraînement et au service.
- **Features bornées** : pas de dérive numérique sur des entrées adversariales.
- **Décision séparée** : le modèle reste simple ; la politique de blocage est explicite,
  réversible et auditable.
- **Défense en profondeur** : même si le modèle se trompe, le rate-limit, l'authentification et
  le RBAC restent en place.
- **Observabilité** : chaque score et chaque blocage est visible dans le feed et la timeline.

---

## 4. Ce que l'expert peut vérifier

```powershell
# 1. Authentification et révocation
#    login -> JWT, /auth/me, logout, puis le même jeton doit être refusé

# 2. RBAC
#    anonyme / invité / journaliste / admin sur /api/v1/admin/*

# 3. Rate limiting
#    11e tentative de login dans la même minute -> 429

# 4. En-têtes de sécurité
curl.exe -I http://localhost:8000/health
curl.exe -I http://localhost:3000/admin/dashboard

# 5. Threat Lens de bout en bout (détail des sorties en section 2.5)
python scripts/validate_threat_lens_e2e.py
python scripts/validate_threat_lens_e2e.py --live
python scripts/demo_attack.py

# 6. Modèle
docker compose exec -T threat curl -s localhost:9000/health
docker compose exec -T threat curl -s localhost:9000/score

# 7. Tests
cd backend
python -m pytest -q
cd ../frontend
npx tsc --noEmit
npm run build
```

---

## 5. Points de vigilance avant un déploiement réel

Ces points sont volontairement présentés de façon générale ; ils feront l'objet du plan de
durcissement.

1. **Secrets de démonstration** : les identifiants admin et les mots de passe de base de
   données utilisés pour la démo doivent être remplacés avant tout déploiement.
2. **Ports de debug** : PostgreSQL, Redis, Elasticsearch, Mailpit et l'API de scoring doivent
   être limités à la boucle locale ou au réseau Docker.
3. **Identité réseau** : derrière un reverse proxy, `X-Forwarded-For` doit être écrasé par le
   proxy et lu de façon fiable ; sinon Threat Lens dépend d'une valeur fournie par le client.
4. **Audit des actions admin** : les blocages, déblocages et ajouts à la whitelist gagneraient
   une table d'audit durable (acteur, cible, date, motif).
5. **Dépendances** : mettre à jour Next.js et activer un scan de vulnérabilités dans la CI.
6. **Artefact modèle** : vérifier l'intégrité du fichier `joblib` au chargement et le monter en
   lecture seule pour les consommateurs.

---

## 6. Conclusion

The Watchtower applique les principes de sécurité attendus pour une application web moderne :
authentification robuste, autorisation hiérarchique, validation des entrées, limitation de
débit, en-têtes de sécurité, secrets hors du dépôt, images non-root et journalisation
maîtrisée.

Sprint 1 ajoute une brique de détection originale : un **IsolationForest entraîné sur du
trafic normal synthétique**, calibré en percentile, intégré à une **décision fenêtrée** qui
bloque à l'edge, de façon temporaire, visible et réversible. Le modèle est simple, reproductible
et séparé de la politique de blocage, ce qui permet de l'auditer et de le faire évoluer sans
réentraînement.

Les limites sont connues et documentées : données synthétiques, dérive du trafic, évasion
possible, dépendance à l'identité réseau et fail-open. Elles constituent les axes naturels du
durcissement et de la revue avec l'expert.
