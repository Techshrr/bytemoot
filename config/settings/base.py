import os
from ipaddress import ip_network
from pathlib import Path

from django.core.exceptions import ImproperlyConfigured

BASE_DIR = Path(__file__).resolve().parents[2]


def secret(name):
    value = os.environ.get(name, '')
    filename = os.environ.get(name + '_FILE', '')
    if value and filename:
        raise ImproperlyConfigured(f'Set only {name} or {name}_FILE')
    if filename:
        try:
            value = Path(filename).read_text(encoding='utf-8').strip()
        except OSError:
            raise ImproperlyConfigured(f'Cannot read {name}_FILE') from None
    if not value:
        raise ImproperlyConfigured(f'{name} or {name}_FILE is required')
    return value


def env_list(name):
    return [item.strip() for item in os.environ.get(name, '').split(',') if item.strip()]


SECRET_KEY = secret('DJANGO_SECRET_KEY')
DEBUG = False
ALLOWED_HOSTS = env_list('DJANGO_ALLOWED_HOSTS')
try:
    TRUSTED_CLIENT_IP_PROXIES = tuple(
        ip_network(value) for value in env_list('DJANGO_TRUSTED_CLIENT_IP_PROXIES')
    )
except ValueError:
    raise ImproperlyConfigured('Invalid DJANGO_TRUSTED_CLIENT_IP_PROXIES CIDR') from None
if any(network.prefixlen == 0 for network in TRUSTED_CLIENT_IP_PROXIES):
    raise ImproperlyConfigured('Client IP proxy trust cannot include every address')
try:
    TRUSTED_EDGE_PROXIES = tuple(
        ip_network(value) for value in env_list('DJANGO_TRUSTED_EDGE_PROXIES')
    )
except ValueError:
    raise ImproperlyConfigured('Invalid DJANGO_TRUSTED_EDGE_PROXIES CIDR') from None
if any(network.prefixlen == 0 for network in TRUSTED_EDGE_PROXIES):
    raise ImproperlyConfigured('Edge proxy trust cannot include every address')
CSRF_TRUSTED_ORIGINS = env_list('DJANGO_CSRF_TRUSTED_ORIGINS')
INSTALLED_APPS = [
    'django.contrib.auth', 'django.contrib.contenttypes', 'django.contrib.sessions',
    'django.contrib.staticfiles', 'django.contrib.sitemaps', 'apps.accounts', 'apps.web',
    'allauth', 'allauth.account', 'allauth.socialaccount',
    'allauth.socialaccount.providers.google', 'allauth.socialaccount.providers.github',
    'apps.siteconfig', 'apps.invitations', 'apps.notifications',
    'apps.nodes', 'apps.discussions', 'apps.interactions', 'apps.moderation', 'apps.media',
    'apps.economy', 'apps.lotteries', 'apps.escrow', 'apps.console',
]
MIDDLEWARE = [
    'django.middleware.security.SecurityMiddleware',
    'django.contrib.sessions.middleware.SessionMiddleware',
    'django.middleware.common.CommonMiddleware',
    'django.middleware.csrf.CsrfViewMiddleware',
    'django.contrib.auth.middleware.AuthenticationMiddleware',
    'allauth.account.middleware.AccountMiddleware',
    'django.middleware.clickjacking.XFrameOptionsMiddleware',
    'apps.web.middleware.SecurityHeadersMiddleware',
    'apps.web.middleware.MaintenanceMiddleware',
]
ROOT_URLCONF = 'config.urls'
WSGI_APPLICATION = 'config.wsgi.application'
TEMPLATES = [{
    'BACKEND': 'django.template.backends.django.DjangoTemplates',
    'DIRS': [], 'APP_DIRS': True,
    'OPTIONS': {
        'context_processors': [
            'django.template.context_processors.request',
            'apps.web.context_processors.site_settings',
        ],
    },
}]
DATABASES = {'default': {
    'ENGINE': 'django.db.backends.postgresql',
    'NAME': os.environ.get('DB_NAME', 'bytemoot'),
    'USER': os.environ.get('DB_USER', 'bytemoot'),
    'PASSWORD': secret('DB_PASSWORD'),
    'HOST': os.environ.get('DB_HOST', '127.0.0.1'),
    'PORT': os.environ.get('DB_PORT', '54328'),
    'CONN_MAX_AGE': 60,
    'OPTIONS': {'connect_timeout': 5},
}}
REDIS_URL = os.environ.get('REDIS_URL', 'redis://127.0.0.1:6379/0')
REDIS_PASSWORD = (
    secret('REDIS_PASSWORD')
    if os.environ.get('REDIS_PASSWORD') or os.environ.get('REDIS_PASSWORD_FILE')
    else None
)
CACHES = {'default': {
    'BACKEND': 'django.core.cache.backends.redis.RedisCache',
    'LOCATION': REDIS_URL,
    'OPTIONS': {'socket_connect_timeout': 2, 'socket_timeout': 2, 'password': REDIS_PASSWORD},
}}
AUTH_USER_MODEL = 'accounts.User'
AUTH_PASSWORD_VALIDATORS = [
    {'NAME': 'django.contrib.auth.password_validation.' + name}
    for name in ['UserAttributeSimilarityValidator', 'MinimumLengthValidator',
                 'CommonPasswordValidator', 'NumericPasswordValidator']
]
DEFAULT_AUTO_FIELD = 'django.db.models.BigAutoField'
LANGUAGE_CODE = 'zh-hans'
TIME_ZONE = 'UTC'
USE_I18N = True
USE_TZ = True
STATIC_URL = '/static/'
STATIC_ROOT = BASE_DIR / 'staticfiles'
PRIVATE_MEDIA_ROOT = BASE_DIR / 'private' / 'media'
MEDIA_STORAGE_BACKEND = os.environ.get(
    'MEDIA_STORAGE_BACKEND', 'apps.media.storage.PrivateLocalStorage',
)
R2_ENDPOINT_URL = os.environ.get('R2_ENDPOINT_URL', '')
R2_BUCKET = os.environ.get('R2_BUCKET', '')
R2_ACCESS_KEY_ID = (
    secret('R2_ACCESS_KEY_ID') if (
        MEDIA_STORAGE_BACKEND == 'apps.media.r2.PrivateR2Storage'
        or os.environ.get('R2_ACCESS_KEY_ID') or os.environ.get('R2_ACCESS_KEY_ID_FILE')
    )
    else ''
)
R2_SECRET_ACCESS_KEY = (
    secret('R2_SECRET_ACCESS_KEY') if (
        MEDIA_STORAGE_BACKEND == 'apps.media.r2.PrivateR2Storage'
        or os.environ.get('R2_SECRET_ACCESS_KEY') or os.environ.get('R2_SECRET_ACCESS_KEY_FILE')
    )
    else ''
)
SESSION_COOKIE_HTTPONLY = True
SESSION_COOKIE_SAMESITE = 'Lax'
CSRF_COOKIE_HTTPONLY = True
X_FRAME_OPTIONS = 'DENY'
ACCOUNT_ADAPTER = 'apps.accounts.adapters.ClosedAccountAdapter'
ACCOUNT_EMAIL_VERIFICATION = 'mandatory'
EMAIL_HOST = os.environ.get('SMTP_HOST', 'localhost')
EMAIL_PORT = int(os.environ.get('SMTP_PORT', '587'))
EMAIL_HOST_USER = os.environ.get('SMTP_USER', '')
EMAIL_HOST_PASSWORD = (
    secret('SMTP_PASSWORD') if os.environ.get('SMTP_PASSWORD')
    or os.environ.get('SMTP_PASSWORD_FILE') else ''
)
EMAIL_USE_SSL = EMAIL_PORT == 465 or os.environ.get('SMTP_USE_SSL') == '1'
EMAIL_USE_TLS = not EMAIL_USE_SSL
EMAIL_TIMEOUT = 30
SMTP_ALLOWED_HOSTS = tuple(h.lower() for h in env_list('SMTP_ALLOWED_HOSTS'))
ESCROW_CUSTODY_ENABLED = (
    os.environ.get('BYTEMOOT_ESCROW_CUSTODY_ENABLED', '').strip().lower() in ('1', 'true', 'yes')
)
PASSWORD_RESET_TIMEOUT = 1800
SEARCH_PROVIDER = 'apps.search.providers.PostgreSQLSearchProvider'
ALLOW_ROBOTS_INDEXING = False
CHECK_SITE_MAINTENANCE = True
DEFAULT_FROM_EMAIL = os.environ.get('SMTP_FROM_EMAIL', 'ByteMoot <noreply@bytemoot.local>')
ACCOUNT_LOGIN_METHODS = {'email'}
ACCOUNT_SIGNUP_FIELDS = ['username*', 'email*', 'password1*', 'password2*']
ACCOUNT_UNIQUE_EMAIL = True
ACCOUNT_PREVENT_ENUMERATION = True
SOCIALACCOUNT_AUTO_SIGNUP = False
SOCIALACCOUNT_ADAPTER = 'apps.accounts.social_adapter.ClosedSocialAccountAdapter'
SOCIALACCOUNT_EMAIL_AUTHENTICATION = False
SOCIALACCOUNT_EMAIL_AUTHENTICATION_AUTO_CONNECT = False
SOCIALACCOUNT_STORE_TOKENS = False
SOCIALACCOUNT_PROVIDERS = {}
for provider, scope in (('google', ['openid', 'email', 'profile']), ('github', ['user:email'])):
    prefix = provider.upper() + '_OAUTH'
    if client_id := os.environ.get(prefix + '_CLIENT_ID'):
        SOCIALACCOUNT_PROVIDERS[provider] = {
            'SCOPE': scope,
            'OAUTH_PKCE_ENABLED': provider == 'google',
            'APP': {'client_id': client_id, 'secret': secret(prefix + '_CLIENT_SECRET')},
        }
# ByteMoot owns the registration and OAuth callback entry points.
INVITATION_CURRENT_KEY_VERSION = 1
INVITATION_CODE_KEYS = {}
INVITATION_EMAIL_KEYS = {}
if os.environ.get('INVITATION_CODE_KEY') or os.environ.get('INVITATION_CODE_KEY_FILE'):
    INVITATION_CODE_KEYS[1] = secret('INVITATION_CODE_KEY')
if os.environ.get('INVITATION_EMAIL_KEY') or os.environ.get('INVITATION_EMAIL_KEY_FILE'):
    INVITATION_EMAIL_KEYS[1] = secret('INVITATION_EMAIL_KEY')

TURNSTILE_SITE_KEY = os.environ.get('TURNSTILE_SITE_KEY', '').strip()
TURNSTILE_SECRET_KEY = (
    secret('TURNSTILE_SECRET_KEY')
    if (os.environ.get('TURNSTILE_SECRET_KEY') or os.environ.get('TURNSTILE_SECRET_KEY_FILE'))
    else ''
)
TURNSTILE_HOSTNAMES = tuple(env_list('TURNSTILE_HOSTNAMES'))
TURNSTILE_VERIFY_URL = 'https://challenges.cloudflare.com/turnstile/v0/siteverify'
TURNSTILE_TIMEOUT_SECONDS = 8
_raw_turnstile_enabled = os.environ.get('TURNSTILE_ENABLED', '').strip().lower()
if _raw_turnstile_enabled in ('0', 'false', 'no', 'off'):
    TURNSTILE_ENABLED = False
elif _raw_turnstile_enabled in ('1', 'true', 'yes', 'on'):
    TURNSTILE_ENABLED = True
elif TURNSTILE_SITE_KEY and TURNSTILE_SECRET_KEY:
    TURNSTILE_ENABLED = True
else:
    TURNSTILE_ENABLED = None
