"""Trusted proxy chain parsing and client network normalization.

Proxy chain trust contract:
  Client -> (optional Cloudflare / Edge Proxy) -> Nginx -> Gunicorn -> Django

Rules:
1. Never unconditionally trust user-supplied X-Forwarded-For, X-Real-IP, or CF-Connecting-IP.
2. Only read X-Real-IP (overwritten by Nginx with $remote_addr) when REMOTE_ADDR belongs to
   settings.TRUSTED_CLIENT_IP_PROXIES.
3. Only read CF-Connecting-IP when X-Real-IP itself belongs to settings.TRUSTED_EDGE_PROXIES
   (for setups where Nginx forwards Cloudflare edge IPs without ngx_http_realip_module).
4. Normalize IPv6 addresses to their /64 prefix for rate-limit bucketing to prevent single-subnet
   rotation bypass.
"""

from ipaddress import IPv6Address, ip_address, ip_network

from django.conf import settings


def _parse_address(value):
    if not value or not isinstance(value, str) or "%" in value:
        return None
    cleaned = value.strip()
    if not cleaned:
        return None
    try:
        address = ip_address(cleaned)
    except ValueError:
        return None
    return getattr(address, "ipv4_mapped", None) or address


def client_address(request):
    peer = _parse_address(request.META.get("REMOTE_ADDR"))
    if peer is None:
        return "unknown"
    trusted_proxies = getattr(settings, "TRUSTED_CLIENT_IP_PROXIES", ())
    if not any(peer in network for network in trusted_proxies):
        return str(peer)
    forwarded = _parse_address(request.META.get("HTTP_X_REAL_IP"))
    if forwarded is None:
        return str(peer)
    trusted_edges = getattr(settings, "TRUSTED_EDGE_PROXIES", ())
    if trusted_edges and any(forwarded in network for network in trusted_edges):
        edge_client = _parse_address(request.META.get("HTTP_CF_CONNECTING_IP"))
        if edge_client is not None:
            return str(edge_client)
    return str(forwarded)


def client_network_key(address):
    parsed = _parse_address(address)
    if parsed is None:
        return "unknown"
    if isinstance(parsed, IPv6Address):
        return str(ip_network(f"{parsed}/64", strict=False))
    return str(parsed)
