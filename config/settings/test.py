import os

if not os.environ.get('DJANGO_SECRET_KEY_FILE'):
    os.environ.setdefault('DJANGO_SECRET_KEY', 'test-only-not-for-deployment-' * 3)
if not os.environ.get('DB_PASSWORD_FILE'):
    os.environ.setdefault('DB_PASSWORD', 'test-only')

from .base import *  # noqa: E402,F403

ALLOWED_HOSTS = ['testserver', 'localhost', '127.0.0.1']
PASSWORD_HASHERS = ['django.contrib.auth.hashers.MD5PasswordHasher']
EMAIL_BACKEND = 'django.core.mail.backends.locmem.EmailBackend'
CHECK_SITE_MAINTENANCE = False

