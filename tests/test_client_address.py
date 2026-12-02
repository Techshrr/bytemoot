from ipaddress import ip_network
from unittest.mock import patch

import pytest
from django.core.exceptions import ImproperlyConfigured

from apps.web.client_address import client_address, client_network_key
from common.rate_limit import auth_budget, get_redis_client, reset_rate_limit_pools


def test_rate_limit_client_address_only_trusts_configured_proxy(rf, settings):
    settings.TRUSTED_CLIENT_IP_PROXIES = (ip_network("192.0.2.10/32"),)
    settings.TRUSTED_EDGE_PROXIES = ()
    headers = {"HTTP_X_REAL_IP": "2001:0db8::12", "HTTP_X_FORWARDED_FOR": "198.51.100.5"}
    trusted = rf.get("/", REMOTE_ADDR="192.0.2.10", **headers)
    assert client_address(trusted) == "2001:db8::12"
    spoofed = rf.get("/", REMOTE_ADDR="198.51.100.27", **headers)
    assert client_address(spoofed) == "198.51.100.27"
    invalid = rf.get("/", REMOTE_ADDR="192.0.2.10", HTTP_X_REAL_IP="192.0.2.9, 192.0.2.8")
    assert client_address(invalid) == "192.0.2.10"


def test_cloudflare_edge_chain_rejects_spoofed_cf_connecting_ip(rf, settings):
    settings.TRUSTED_CLIENT_IP_PROXIES = (ip_network("172.18.0.0/16"),)
    settings.TRUSTED_EDGE_PROXIES = (ip_network("173.245.48.0/20"),)

    # Legitimate Cloudflare -> Nginx -> Django chain resolves real visitor IP.
    valid = rf.get(
        "/",
        REMOTE_ADDR="172.18.0.5",
        HTTP_X_REAL_IP="173.245.48.20",
        HTTP_CF_CONNECTING_IP="203.0.113.42",
        HTTP_X_FORWARDED_FOR="198.51.100.99",
    )
    assert client_address(valid) == "203.0.113.42"

    # Direct visitor hitting Nginx (not Cloudflare) cannot spoof CF-Connecting-IP.
    spoofed_cf = rf.get(
        "/",
        REMOTE_ADDR="172.18.0.5",
        HTTP_X_REAL_IP="198.51.100.77",
        HTTP_CF_CONNECTING_IP="203.0.113.42",
    )
    assert client_address(spoofed_cf) == "198.51.100.77"

    # Direct untrusted peer cannot spoof either X-Real-IP or CF-Connecting-IP.
    untrusted_peer = rf.get(
        "/",
        REMOTE_ADDR="198.51.100.88",
        HTTP_X_REAL_IP="173.245.48.20",
        HTTP_CF_CONNECTING_IP="203.0.113.42",
    )
    assert client_address(untrusted_peer) == "198.51.100.88"


def test_ipv6_normalized_to_slash_64_for_rate_limit_bucketing():
    assert client_network_key("2001:db8:abcd:1234::1") == "2001:db8:abcd:1234::/64"
    assert client_network_key("2001:db8:abcd:1234:ffff::99") == "2001:db8:abcd:1234::/64"
    assert client_network_key("2001:db8:abcd:1235::1") == "2001:db8:abcd:1235::/64"
    assert client_network_key("203.0.113.9") == "203.0.113.9"
    assert client_network_key("not-an-ip") == "unknown"


def test_auth_budget_combines_network_account_email_and_user_dimensions(rf, settings):
    settings.TRUSTED_CLIENT_IP_PROXIES = (ip_network("172.18.0.0/16"),)
    req_a = rf.post("/", REMOTE_ADDR="172.18.0.2", HTTP_X_REAL_IP="2001:db8:1:2::1")
    req_b = rf.post("/", REMOTE_ADDR="172.18.0.2", HTTP_X_REAL_IP="2001:db8:1:2::99")
    req_c = rf.post("/", REMOTE_ADDR="172.18.0.2", HTTP_X_REAL_IP="203.0.113.5")
    with patch("common.rate_limit.get_redis_client") as get_redis:
        get_redis.return_value.eval.return_value = 1
        auth_budget(req_a, "login", email="User@Example.TEST")
        auth_budget(req_b, "login", email="user@example.test")
        auth_budget(req_c, "login", email="user@example.test", user_id=7)
    calls = [c.args for c in get_redis.return_value.eval.call_args_list]
    # Same /64 IPv6 subnet and normalized email produce identical keys.
    assert calls[0][1] == 2
    assert calls[0][2] == calls[1][2]  # /64 network key identical
    assert calls[0][3] == calls[1][3]  # email HMAC key identical
    # Different visitor IP gets different network key, same email key, plus target-user key.
    assert calls[2][1] == 3
    assert calls[2][2] != calls[0][2]
    assert calls[2][4] == calls[0][3]


def test_rate_limit_reuses_redis_connection_pool(settings):
    reset_rate_limit_pools()
    settings.REDIS_URL = "redis://127.0.0.1:6379/0"
    settings.REDIS_PASSWORD = None
    c1 = get_redis_client()
    c2 = get_redis_client()
    assert c1.connection_pool is c2.connection_pool
    reset_rate_limit_pools()


def test_production_settings_requires_trusted_client_ip_proxies_when_trust_proxy(monkeypatch):
    import importlib
    import sys

    import config.settings.base as base_settings

    monkeypatch.setenv("DJANGO_SECRET_KEY", "x" * 64)
    monkeypatch.setenv("DB_PASSWORD", "test-only")
    monkeypatch.setenv("DJANGO_ALLOWED_HOSTS", "bytemoot.example")
    monkeypatch.setenv("DJANGO_TRUST_PROXY", "1")
    monkeypatch.delenv("DJANGO_TRUSTED_CLIENT_IP_PROXIES", raising=False)
    sys.modules.pop("config.settings.production", None)
    try:
        importlib.reload(base_settings)
        with pytest.raises(ImproperlyConfigured, match="DJANGO_TRUSTED_CLIENT_IP_PROXIES"):
            importlib.import_module("config.settings.production")
    finally:
        sys.modules.pop("config.settings.production", None)
        monkeypatch.delenv("DJANGO_TRUST_PROXY", raising=False)
        importlib.reload(base_settings)
