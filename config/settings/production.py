import os

from django.core.exceptions import ImproperlyConfigured

from .base import *  # noqa: F403

if not ALLOWED_HOSTS or '*' in ALLOWED_HOSTS:  # noqa: F405
    raise ImproperlyConfigured('Explicit DJANGO_ALLOWED_HOSTS required')
if len(SECRET_KEY) < 50:  # noqa: F405
    raise ImproperlyConfigured('DJANGO_SECRET_KEY must have at least 50 characters')
SESSION_COOKIE_SECURE = True
CSRF_COOKIE_SECURE = True
SECURE_SSL_REDIRECT = True
SECURE_HSTS_SECONDS = 31536000
SECURE_HSTS_INCLUDE_SUBDOMAINS = True
ALLOW_ROBOTS_INDEXING = os.environ.get("DJANGO_ALLOW_ROBOTS_INDEXING") == "1"
STORAGES = {
    "default": {"BACKEND": "django.core.files.storage.FileSystemStorage"},
    "staticfiles": {
        "BACKEND": "django.contrib.staticfiles.storage.ManifestStaticFilesStorage",
    },
}
# Enable only behind an isolated proxy which overwrites this header.
if os.environ.get('DJANGO_TRUST_PROXY') == '1':
    if not TRUSTED_CLIENT_IP_PROXIES:  # noqa: F405
        raise ImproperlyConfigured(
            'DJANGO_TRUSTED_CLIENT_IP_PROXIES is required when DJANGO_TRUST_PROXY=1'
        )
    SECURE_PROXY_SSL_HEADER = ('HTTP_X_FORWARDED_PROTO', 'https')
if TURNSTILE_ENABLED:  # noqa: F405
    if not TURNSTILE_HOSTNAMES or any(  # noqa: F405
        h.lower() in ('localhost', '127.0.0.1') for h in TURNSTILE_HOSTNAMES  # noqa: F405
    ):
        raise ImproperlyConfigured(
            'Production TURNSTILE_HOSTNAMES must be set and cannot include localhost or 127.0.0.1'
        )
