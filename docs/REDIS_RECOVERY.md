# Redis single-node recovery drill

The stack runs one Redis (`cache`, image `redis/redis-stack`) with a named
`redis_data` volume and `--save 60 1`. There is no replica or sentinel, so the
recovery objective is **availability of the API**, not preservation of every
ephemeral key. The services are deliberately fail-open: a Redis outage must not
take the gateway down.

## What is stored in Redis

| Key family | Used by | Lost on a flush? |
|---|---|---|
| `ratelimit:{category}:{identity}:{bucket}` | Rate limiter | Yes — limits reset, fail-open while down |
| `threat:blocked:{identity}`, `threat:window:*`, `threat:blocks`, `threat:scores` | Threat Lens | Yes — enforcement markers reset; `blocked_ips` rows survive in PostgreSQL |
| Narration audio cache | TTS | Yes — clips are re-synthesised on demand |
| `auth:revoked:<sha256>` | Logout revocation | **Yes** — a logged-out JWT is honoured again until it expires (30 min by default) |

Only the last row needs operator attention after data loss. If revocations were
lost, force a password change for affected accounts or wait out the token TTL.

## 1. Detect

```bash
curl -s http://localhost:8000/health
# "redis": "error: ..." while the rest stays "ok" → degraded, API still serves
docker compose ps cache
docker compose logs --tail=100 cache
```

## 2. Drill: process loss (safe, repeatable)

```bash
# Stop only Redis; the API keeps answering (rate limits and blocks fail open).
docker compose stop cache
curl -s -o /dev/null -w '%{http_code}\n' http://localhost:8000/api/v1/events
curl -s http://localhost:8000/health | grep redis

# Bring it back and wait for the healthcheck.
docker compose start cache
docker compose ps cache
docker compose exec -T cache redis-cli -a "$REDIS_PASSWORD" ping
docker compose exec -T cache redis-cli -a "$REDIS_PASSWORD" info persistence
```

Expected: `PONG`, `loading:0`, `rdb_bgsave_in_progress:0`, keys reloaded from
`redis_data`. Rate-limit counters that were mid-window may be absent; that is
acceptable.

## 3. Recreate a damaged volume (destructive — back up first)

Only do this when `redis-cli` cannot start or `info persistence` reports a failed
load. Stop writers first so they fail open rather than writing into a directory
that is about to be replaced:

```bash
docker compose stop backend worker beat threat cache
docker volume inspect globelens_aii_redis_data   # confirm the exact volume name
docker run --rm -v globelens_aii_redis_data:/data -v "$PWD":/backup alpine \
  sh -c 'cp -a /data/. /backup/redis-backup/'
docker volume rm globelens_aii_redis_data
docker compose up -d cache
docker compose exec -T cache redis-cli -a "$REDIS_PASSWORD" ping
docker compose up -d
```

Replace the volume name with the one from `docker compose ps`/`docker volume ls`
(the prefix is the project directory name). Removing the volume discards rate
buckets, block markers, score timelines and logout revocations; the PostgreSQL
`blocked_ips` audit rows remain and can be re-enforced through
`POST /api/v1/admin/threat/blocks`.

## 4. Verify recovery

```bash
curl -s http://localhost:8000/health
# "redis": "ok" and "status": "healthy"
docker compose exec -T cache redis-cli -a "$REDIS_PASSWORD" dbsize
```

Then confirm a rate limit is being applied again (the `X-RateLimit-Remaining`
header decreases across requests) and, if Threat Lens is enabled, that the
sidecar still reports `model_loaded: true`:

```bash
docker compose exec -T threat curl -s localhost:9000/health
```
