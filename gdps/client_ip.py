from __future__ import annotations

import ipaddress

from starlette.requests import Request

from gdps.legacy_helpers import ip_in_range

_CLOUDFLARE_RANGES = (
    "173.245.48.0/20",
    "103.21.244.0/22",
    "103.22.200.0/22",
    "103.31.4.0/22",
    "141.101.64.0/18",
    "108.162.192.0/18",
    "190.93.240.0/20",
    "188.114.96.0/20",
    "197.234.240.0/22",
    "198.41.128.0/17",
    "162.158.0.0/15",
    "104.16.0.0/13",
    "104.24.0.0/14",
    "172.64.0.0/13",
    "131.0.72.0/22",
)


def _valid_ip(value: str | None) -> str | None:
    if not value:
        return None
    try:
        return str(ipaddress.ip_address(value.strip()))
    except ValueError:
        return None


def get_client_ip(request: Request) -> str | None:
    client_ip = request.client.host if request.client else None
    if client_ip is None:
        return None
    client_ip = _valid_ip(client_ip)
    if client_ip is None:
        return None
    if any(ip_in_range(client_ip, network) for network in _CLOUDFLARE_RANGES):
        return _valid_ip(request.headers.get("cf-connecting-ip")) or client_ip
    if ip_in_range(client_ip, "127.0.0.0/8"):
        forwarded = request.headers.get("x-forwarded-for", "").split(",")
        if forwarded:
            return _valid_ip(forwarded[-1].strip()) or client_ip
    return client_ip

