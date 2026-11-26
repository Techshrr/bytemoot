from ipaddress import ip_address

from django.conf import settings


def _parse_address(value):
    if not value or "%" in value:
        return None
    try:
        address = ip_address(value)
    except ValueError:
        return None
    return getattr(address, "ipv4_mapped", None) or address


def client_address(request):
    peer = _parse_address(request.META.get("REMOTE_ADDR"))
    if peer is None:
        return "unknown"
    if any(peer in network for network in settings.TRUSTED_CLIENT_IP_PROXIES):
        forwarded = _parse_address(request.META.get("HTTP_X_REAL_IP"))
        if forwarded is not None:
            return str(forwarded)
    return str(peer)
