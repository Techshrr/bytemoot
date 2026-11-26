from ipaddress import ip_network

from apps.web.client_address import client_address


def test_rate_limit_client_address_only_trusts_configured_proxy(rf, settings):
    settings.TRUSTED_CLIENT_IP_PROXIES = (ip_network("192.0.2.10/32"),)
    headers = {"HTTP_X_REAL_IP": "2001:0db8::12", "HTTP_X_FORWARDED_FOR": "198.51.100.5"}
    trusted = rf.get("/", REMOTE_ADDR="192.0.2.10", **headers)
    assert client_address(trusted) == "2001:db8::12"
    spoofed = rf.get("/", REMOTE_ADDR="198.51.100.27", **headers)
    assert client_address(spoofed) == "198.51.100.27"
    invalid = rf.get("/", REMOTE_ADDR="192.0.2.10", HTTP_X_REAL_IP="192.0.2.9, 192.0.2.8")
    assert client_address(invalid) == "192.0.2.10"
