#!/usr/bin/env python3
"""
Sprint 2 live demo: make an attack visible on the Threat Intelligence dashboard.

What it does, against the *running* stack (no mocks):

1. Picks a fresh TEST-NET attacker address so a leftover block never fakes a pass.
2. Sends a few honest requests (realistic browser headers) and checks they are 200.
3. Sends a burst of credential-stuffing requests (no User-Agent, huge JSON body)
   from the attacker identity until the edge answers 403.
4. Logs into the admin API and prints the recorded block (reason, risk, feed
   entry) so you can see exactly what the dashboard is about to render.
5. Confirms the honest client is still served (no collateral damage).

Then it leaves the attacker blocked on purpose: open the admin dashboard
(http://localhost:3000/admin/dashboard), watch the Threat Intelligence panel,
and click **Unblock** there. Pass ``--unblock`` to release it from the script.

Usage:
    python scripts/demo_attack.py
    python scripts/demo_attack.py --attack-ip 203.0.113.42
    python scripts/demo_attack.py --unblock --rounds 2

Requires httpx (already used by scripts/validate_threat_lens_e2e.py).
"""
from __future__ import annotations

import argparse
import random
import sys
import time

try:
    import httpx
except ImportError:  # pragma: no cover - operator-facing guard
    print("[FAIL] httpx is not installed. Run: pip install httpx")
    sys.exit(2)

TEST_NET_ATTACKER = "203.0.113.{}"
TEST_NET_HONEST = "198.51.100.{}"

BROWSER_UA = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36"
)


def banner(title: str) -> None:
    print("\n" + "=" * 72)
    print(f"  {title}")
    print("=" * 72)


def admin_token(client: httpx.Client, gateway: str, email: str, password: str) -> str | None:
    try:
        response = client.post(
            f"{gateway}/api/v1/auth/login",
            json={"email": email, "password": password},
        )
        if response.status_code == 200:
            return response.json().get("access_token")
        print(f"    [!] admin login -> HTTP {response.status_code}")
    except Exception as exc:  # noqa: BLE001 - diagnostics only
        print(f"    [!] admin login failed: {exc}")
    return None


def find_block(
    client: httpx.Client, gateway: str, token: str, ip: str
) -> dict | None:
    try:
        response = client.get(
            f"{gateway}/api/v1/admin/threat/blocks?limit=100",
            headers={"Authorization": f"Bearer {token}"},
        )
        if response.status_code != 200:
            return None
        for block in response.json().get("blocks", []):
            if block.get("ip") == ip:
                return block
    except Exception:  # noqa: BLE001 - diagnostics only
        return None
    return None


def feed_entry_for(
    client: httpx.Client, gateway: str, token: str, ip: str
) -> dict | None:
    try:
        response = client.get(
            f"{gateway}/api/v1/admin/threat/blocks?limit=100",
            headers={"Authorization": f"Bearer {token}"},
        )
        if response.status_code != 200:
            return None
        for entry in response.json().get("recent_feed", []):
            if entry.get("ip") == ip:
                return entry
    except Exception:  # noqa: BLE001 - diagnostics only
        return None
    return None


def unblock(client: httpx.Client, gateway: str, token: str, ip: str) -> bool:
    try:
        response = client.post(
            f"{gateway}/api/v1/admin/threat/blocks/{ip}/unblock",
            headers={"Authorization": f"Bearer {token}"},
        )
        return response.status_code == 200
    except Exception:  # noqa: BLE001 - diagnostics only
        return False


def main() -> int:
    parser = argparse.ArgumentParser(
        description="Drive a visible Threat Lens block end to end."
    )
    parser.add_argument("--gateway", default="http://localhost:8000")
    parser.add_argument("--dashboard", default="http://localhost:3000/admin/dashboard")
    parser.add_argument(
        "--attack-ip",
        default=TEST_NET_ATTACKER.format(random.randint(10, 250)),
        help="attacker identity (default: a random 203.0.113.0/24 address)",
    )
    parser.add_argument(
        "--normal-ip",
        default=TEST_NET_HONEST.format(random.randint(10, 250)),
        help="honest client identity (default: a random 198.51.100.0/24 address)",
    )
    parser.add_argument("--attempts", type=int, default=10)
    parser.add_argument("--delay", type=float, default=0.35)
    parser.add_argument("--timeout", type=float, default=30.0, help="seconds to wait for the 403")
    parser.add_argument(
        "--unblock",
        action="store_true",
        help="release the attacker at the end (default: leave it for the dashboard)",
    )
    parser.add_argument("--email", default="admin@globelens.ai")
    parser.add_argument("--password", default="adminpass123")
    args = parser.parse_args()

    gateway = args.gateway.rstrip("/")

    banner("Threat Lens - Sprint 2 live demo")
    print(f"  gateway   : {gateway}")
    print(f"  dashboard : {args.dashboard}")
    print(f"  honest    : {args.normal_ip}")
    print(f"  attacker  : {args.attack_ip}")

    honest_headers = {
        "X-Forwarded-For": args.normal_ip,
        "User-Agent": BROWSER_UA,
        "Accept": "application/json",
        "Accept-Language": "en-US,en;q=0.9",
    }
    attack_headers = {
        "X-Forwarded-For": args.attack_ip,
        "Content-Type": "application/json",
        "Accept": "*/*",
    }
    attack_payload = {
        "email": "admin@example.com",
        "password": "credential_stuffing_" * 4000,
    }

    with httpx.Client(timeout=20.0) as client:
        # 1. The API has to be up before anything else is meaningful.
        try:
            health = client.get(f"{gateway}/health")
        except Exception as exc:  # noqa: BLE001 - diagnostics only
            print(f"\n[FAIL] cannot reach {gateway}: {exc}")
            print("       Start the stack with: docker compose up -d")
            return 1
        print(f"\n[1] GET /health -> HTTP {health.status_code}")
        if health.status_code != 200:
            print("[FAIL] the gateway is not healthy; start the stack first.")
            return 1
        print("    [OK] gateway healthy")

        # 2. Baseline: honest traffic is served.
        print(f"\n[2] Honest client {args.normal_ip} -> GET /api/v1/events/latest")
        for i in range(1, 4):
            response = client.get(
                f"{gateway}/api/v1/events/latest", headers=honest_headers
            )
            print(f"    request {i}: HTTP {response.status_code}")
            if response.status_code != 200:
                print(
                    f"    [FAIL] honest traffic was refused ({response.status_code})."
                )
                print("           Pass a fresh --normal-ip and retry.")
                return 1
        print("    [OK] honest client served 200 three times")

        # 3. Attack burst: the worker needs ~2 anomalies in its rolling window.
        print(
            f"\n[3] Attacker {args.attack_ip} -> POST /api/v1/auth/login "
            f"(<= {args.attempts} hits, {args.delay}s apart)"
        )
        started = time.monotonic()
        blocked = False
        saw_rate_limit = False
        dead_line = started + args.timeout
        for hit in range(1, args.attempts + 1):
            response = client.post(
                f"{gateway}/api/v1/auth/login",
                headers=attack_headers,
                json=attack_payload,
            )
            print(f"    hit {hit}: HTTP {response.status_code}")
            if response.status_code == 403:
                detail = ""
                try:
                    detail = (response.json() or {}).get("detail", "")
                except Exception:  # noqa: BLE001 - body may not be JSON
                    pass
                if "temporarily blocked" in detail:
                    blocked = True
                    break
                print(f"    [!] 403 but not a Threat Lens block: {detail!r}")
            if response.status_code == 429:
                saw_rate_limit = True
            if time.monotonic() >= dead_line:
                break
            time.sleep(args.delay)

        if not blocked:
            print("\n[FAIL] no Threat Lens 403 observed.")
            if saw_rate_limit:
                print("       The rate limiter answered 429 first; keep the demo path")
                print("       below the quota or raise the limit for the demo window.")
            print("       Check that THREAT_LENS_ENABLED=true and the worker consumes")
            print("       the 'threat' queue: docker compose logs --tail=50 worker")
            return 1

        elapsed = time.monotonic() - started
        print(f"    [OK] blocked after {elapsed:.1f}s with the Threat Lens 403")

        # 4. Operator evidence: what the dashboard will show.
        token = admin_token(client, gateway, args.email, args.password)
        print("\n[4] What the dashboard shows")
        if not token:
            print("    [!] no admin token; skipping the recorded-block details.")
        else:
            block = find_block(client, gateway, token, args.attack_ip)
            feed = feed_entry_for(client, gateway, token, args.attack_ip)
            if block:
                print(
                    "    block: "
                    f"source={block.get('source')} "
                    f"risk={block.get('risk_score')} "
                    f"active={block.get('active')} "
                    f"reason={block.get('reason')}"
                )
            if feed:
                print(
                    "    feed : "
                    f"verdict={'BLOCKED' if feed.get('enforced') else 'WATCH'} "
                    f"reason={feed.get('reason')}"
                )
            if block or feed:
                print("    [OK] admin API already exposes the decision")
            else:
                print("    [!] no row/feed entry yet; the worker may still be flushing.")

        # 5. No collateral damage.
        response = client.get(f"{gateway}/api/v1/events/latest", headers=honest_headers)
        print(f"\n[5] Honest client after the block -> HTTP {response.status_code}")
        if response.status_code != 200:
            print("[FAIL] collateral damage: the honest client is not served.")
            return 1
        print("    [OK] honest client still served 200")

        # 6. Hand over to the dashboard, or release from here.
        print("\n[6] Next step")
        print(f"    Open {args.dashboard} and look at the Threat Intelligence panel.")
        print("    The attacker row is BLOCKED; click Unblock and the next request is 200.")
        if args.unblock and token:
            released = unblock(client, gateway, token, args.attack_ip)
            print(
                f"    [{'OK' if released else 'FAIL'}] --unblock requested for "
                f"{args.attack_ip}"
            )
            if not released:
                return 1
        else:
            print(f"    Unblock later: .\\scripts\\threat_ops.ps1 -Unblock {args.attack_ip}")

    return 0


if __name__ == "__main__":
    sys.exit(main())
