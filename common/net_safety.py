"""Pinned-IP outbound networking, SSRF/DNS-rebinding defense, and TLS hostname verification."""

from __future__ import annotations

import http.client
import ipaddress
import os
import smtplib
import socket
import ssl
import urllib.error
import urllib.parse
import urllib.request

from django.conf import settings
from django.core.mail.backends.smtp import EmailBackend as DjangoSmtpEmailBackend

ALLOWED_SMTP_PORTS = frozenset({25, 465, 587, 2525})
ALLOWED_HTTPS_PORTS = frozenset({443})
_FORBIDDEN_HOSTNAMES = frozenset(
    {
        "localhost",
        "localhost.localdomain",
        "metadata.google.internal",
        "metadata",
    }
)


def allow_local_diagnostics() -> bool:
    """Allow local test targets only when explicitly opted-in under DEBUG or pytest."""
    return os.environ.get("BYTEMOOT_ALLOW_LOCAL_DIAGNOSTICS") == "1" and (
        bool(getattr(settings, "DEBUG", False)) or bool(os.environ.get("PYTEST_CURRENT_TEST"))
    )


def is_forbidden_ip(ip_obj: ipaddress.IPv4Address | ipaddress.IPv6Address) -> bool:
    """Reject loopback, private, link-local, metadata, multicast, reserved, or non-global IPs."""
    if isinstance(ip_obj, ipaddress.IPv6Address) and ip_obj.ipv4_mapped is not None:
        return is_forbidden_ip(ip_obj.ipv4_mapped)
    if ip_obj.is_loopback or ip_obj.is_private or ip_obj.is_link_local:
        return True
    if ip_obj.is_multicast or ip_obj.is_reserved or ip_obj.is_unspecified:
        return True
    return not ip_obj.is_global


def is_clean_hostname(host: str) -> bool:
    raw = (host or "").strip()
    if not raw or len(raw) > 255:
        return False
    return not any(ch.isspace() or ord(ch) < 32 or ord(ch) == 127 for ch in raw)


def validate_outbound_target(
    host: str,
    port: int,
    *,
    allowed_ports: frozenset[int],
    allow_deploy_local: bool = False,
) -> tuple[bool, str, str | None]:
    """Validate target host/port and ensure resolved DNS records satisfy safety policy."""
    if not is_clean_hostname(host):
        return False, "目标主机为空、过长或包含非法控制字符。", None
    clean_host = host.strip().lower().rstrip(".")
    if not clean_host:
        return False, "目标主机不能为空。", None
    if not allow_deploy_local and port not in allowed_ports:
        return False, f"目标端口 {port} 不在安全白名单 {sorted(allowed_ports)} 内。", None
    allow_local = allow_deploy_local or allow_local_diagnostics()
    if clean_host in _FORBIDDEN_HOSTNAMES or clean_host.endswith(".localhost"):
        if not allow_local:
            return False, "安全策略拒绝访问本机或内部保留域名。", None

    try:
        literal = ipaddress.ip_address(clean_host.strip("[]"))
    except ValueError:
        literal = None

    if literal is not None:
        if is_forbidden_ip(literal) and not allow_local:
            return False, "安全策略拦截了对内网、回环或云元数据地址的访问。", None
        return True, "", str(literal)

    try:
        infos = socket.getaddrinfo(clean_host, port, type=socket.SOCK_STREAM)
    except OSError:
        return False, "目标域名 DNS 解析失败或无法可达。", None
    if not infos:
        return False, "目标域名未返回任何可用地址记录。", None

    first_ip: str | None = None
    for _, _, _, _, sockaddr in infos:
        raw_ip = str(sockaddr[0]).split("%")[0]
        try:
            parsed = ipaddress.ip_address(raw_ip)
        except ValueError:
            return False, "目标域名返回了非法 IP 地址。", None
        if is_forbidden_ip(parsed) and not allow_local:
            return False, "DNS 解析结果包含受禁内网或保留地址（已阻断 SSRF 风险）。", None
        if first_ip is None:
            first_ip = str(parsed)
    return True, "", first_ip


class PinnedSMTP(smtplib.SMTP):
    """smtplib.SMTP connecting strictly to a pre-validated IP while preserving TLS SNI."""

    def __init__(self, *args, pinned_ip: str, orig_host: str, **kwargs):
        self._pinned_ip = pinned_ip
        self._orig_host = orig_host
        super().__init__(*args, **kwargs)

    def _get_socket(self, host, port, timeout):
        return socket.create_connection((self._pinned_ip, port), timeout, self.source_address)

    def starttls(self, *args, context=None, **kwargs):
        ctx = context or ssl.create_default_context()
        self._host = self._orig_host
        return super().starttls(*args, context=ctx, **kwargs)


class PinnedSMTP_SSL(smtplib.SMTP_SSL):
    """smtplib.SMTP_SSL connecting strictly to a pre-validated IP with SNI/cert verification."""

    def __init__(self, *args, pinned_ip: str, orig_host: str, context=None, **kwargs):
        self._pinned_ip = pinned_ip
        self._orig_host = orig_host
        if context is None:
            context = ssl.create_default_context()
        super().__init__(*args, context=context, **kwargs)

    def _get_socket(self, host, port, timeout):
        new_sock = socket.create_connection((self._pinned_ip, port), timeout, self.source_address)
        return self.context.wrap_socket(new_sock, server_hostname=self._orig_host)


class PinnedSMTPEmailBackend(DjangoSmtpEmailBackend):
    """Django SMTP backend pinned to an already SSRF-validated IP to defeat DNS rebinding."""

    def __init__(self, *args, pinned_ip: str | None = None, **kwargs):
        self.pinned_ip = pinned_ip
        super().__init__(*args, **kwargs)

    def open(self):
        if self.connection:
            return False
        pinned = self.pinned_ip
        if not pinned:
            ok, err, resolved = validate_outbound_target(
                self.host, int(self.port), allowed_ports=ALLOWED_SMTP_PORTS
            )
            if not ok or not resolved:
                if not self.fail_silently:
                    raise OSError(err or "SMTP outbound target blocked by security policy.")
                return False
            pinned = resolved

        connection_params = {"local_hostname": socket.getfqdn()}
        if self.timeout is not None:
            connection_params["timeout"] = self.timeout

        ssl_ctx = getattr(self, "ssl_context", None) or ssl.create_default_context()
        try:
            if self.use_ssl:
                self.connection = PinnedSMTP_SSL(
                    self.host,
                    self.port,
                    pinned_ip=pinned,
                    orig_host=self.host,
                    context=ssl_ctx,
                    **connection_params,
                )
            else:
                self.connection = PinnedSMTP(
                    self.host,
                    self.port,
                    pinned_ip=pinned,
                    orig_host=self.host,
                    **connection_params,
                )
                if self.use_tls:
                    self.connection.starttls(context=ssl_ctx)
            if self.username and self.password:
                self.connection.login(self.username, self.password)
            return True
        except OSError:
            if not self.fail_silently:
                raise
            return False


class NoRedirectHandler(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        raise urllib.error.URLError("Outbound diagnostic/security probes forbid HTTP redirects.")


class PinnedHTTPSConnection(http.client.HTTPSConnection):
    """HTTPSConnection dialing pre-validated IP while verifying TLS against orig_host."""

    def __init__(self, host, *, pinned_ip: str, orig_host: str, **kwargs):
        self._pinned_ip = pinned_ip
        self._orig_host = orig_host
        super().__init__(host, **kwargs)

    def connect(self):
        raw_sock = socket.create_connection(
            (self._pinned_ip, self.port), self.timeout, self.source_address
        )
        if self._tunnel_host:
            self.sock = raw_sock
            self._tunnel()
            server_name = self._tunnel_host
        else:
            server_name = self._orig_host
        self.sock = self._context.wrap_socket(raw_sock, server_hostname=server_name)


class PinnedHTTPSHandler(urllib.request.HTTPSHandler):
    def __init__(self, *, pinned_ip: str, orig_host: str, context=None):
        super().__init__(context=context or ssl.create_default_context())
        self._pinned_ip = pinned_ip
        self._orig_host = orig_host

    def https_open(self, req):
        return self.do_open(
            lambda host, **kwargs: PinnedHTTPSConnection(
                host,
                pinned_ip=self._pinned_ip,
                orig_host=self._orig_host,
                context=self._context,
                **kwargs,
            ),
            req,
        )


def pinned_https_request(
    url: str,
    *,
    data: bytes | None = None,
    headers: dict[str, str] | None = None,
    method: str = "GET",
    timeout: int = 5,
    allowed_ports: frozenset[int] = ALLOWED_HTTPS_PORTS,
) -> tuple[int, bytes, str]:
    """Perform SSRF/rebinding-safe, redirect-disabled, TLS-verified HTTPS request."""
    parsed = urllib.parse.urlparse(url)
    if parsed.scheme != "https" or not parsed.hostname:
        raise ValueError("仅允许 HTTPS 目标地址。")
    port = parsed.port or 443
    ok, err, resolved_ip = validate_outbound_target(
        parsed.hostname, port, allowed_ports=allowed_ports
    )
    if not ok or not resolved_ip:
        raise PermissionError(err or "出站 HTTPS 请求被安全策略拒绝。")

    req = urllib.request.Request(
        url,
        data=data,
        headers=headers or {},
        method=method,
    )
    opener = urllib.request.build_opener(
        NoRedirectHandler(),
        PinnedHTTPSHandler(
            pinned_ip=resolved_ip,
            orig_host=parsed.hostname,
            context=ssl.create_default_context(),
        ),
    )
    with opener.open(req, timeout=timeout) as resp:
        return int(resp.status), resp.read(), resolved_ip
