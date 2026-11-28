"""Resolve one stable client identity for rate limiting and Threat Lens.

Both systems must agree on who a request came from: a mismatch would let an
attacker spend one budget under one identity and be scored under another. The
rule is single-sourced here.

``X-Forwarded-For`` is only consulted when ``RATE_LIMIT_TRUST_FORWARDED`` is on
*and* the socket peer is listed in ``RATE_LIMIT_TRUSTED_PROXIES`` (exact address
or CIDR). With that flag off — the default — a client cannot spoof its way out
of a rate limit or a block by setting the header itself.

When the peer is trusted, the chain is walked from the right: trusted proxies
are skipped and the right-most untrusted, valid IP is the client. This also
handles a proxy that *appends* to the header instead of overwriting it, where a
left-most entry would still be attacker-controlled.
"""
from __future__ import annotations

import ipaddress
from typing import List

from starlette.requests import Request

from app.core.config import settings


def _is_valid_ip(value: str) -> bool:
    try:
        ipaddress.ip_address(value)
    except ValueError:
        return False
    return True


def _is_trusted(value: str, trusted: List[str]) -> bool:
    if value in trusted:
        return True
    if not _is_valid_ip(value):
        return False
    address = ipaddress.ip_address(value)
    for entry in trusted:
        try:
            network = ipaddress.ip_network(entry, strict=False)
        except ValueError:
            continue  # plain hostname / non-IP allowlist entry
        if address in network:
            return True
    return False


def client_identity(request: Request) -> str:
    """The client address a limit or block decision must be keyed on."""
    client = request.client
    peer = client.host if client and client.host else "unknown"

    trusted = settings.RATE_LIMIT_TRUSTED_PROXIES or []
    if not settings.RATE_LIMIT_TRUST_FORWARDED or not _is_trusted(peer, trusted):
        return peer

    forwarded = [
        item.strip()
        for item in (request.headers.get("x-forwarded-for") or "").split(",")
        if item.strip()
    ]
    for candidate in reversed(forwarded):
        if _is_trusted(candidate, trusted):
            continue
        if _is_valid_ip(candidate):
            return candidate

    real_ip = (request.headers.get("x-real-ip") or "").strip()
    if _is_valid_ip(real_ip):
        return real_ip
    return peer
