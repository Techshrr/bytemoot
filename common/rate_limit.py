"""Shared Redis-backed multi-dimensional rate limiter with pooled connections."""

from threading import Lock

from django.conf import settings
from django.utils.crypto import salted_hmac
from redis import ConnectionPool, Redis

from .client_address import client_address, client_network_key

_POOL_LOCK = Lock()
_POOLS: dict[tuple[str, str | None], ConnectionPool] = {}

_RATE_LIMIT_LUA = (
    "local allowed = 1; "
    "for _, key in ipairs(KEYS) do "
    "local n = redis.call('INCR', key); "
    "if n == 1 then redis.call('EXPIRE', key, tonumber(ARGV[2])) end; "
    "if n > tonumber(ARGV[1]) then allowed = 0 end; "
    "end; return allowed"
)


def _get_pool(redis_url: str, password: str | None) -> ConnectionPool:
    pool_key = (redis_url, password)
    pool = _POOLS.get(pool_key)
    if pool is not None:
        return pool
    with _POOL_LOCK:
        pool = _POOLS.get(pool_key)
        if pool is None:
            pool = ConnectionPool.from_url(
                redis_url,
                password=password,
                socket_timeout=2,
                socket_connect_timeout=2,
                max_connections=32,
            )
            _POOLS[pool_key] = pool
        return pool


def get_redis_client() -> Redis:
    pool = _get_pool(settings.REDIS_URL, settings.REDIS_PASSWORD)
    return Redis(connection_pool=pool)


def reset_rate_limit_pools() -> None:
    """Disconnect and clear cached Redis pools (primarily for tests)."""
    with _POOL_LOCK:
        for pool in _POOLS.values():
            pool.disconnect()
        _POOLS.clear()


def normalize_email_subject(email: str | None) -> str | None:
    if not isinstance(email, str):
        return None
    cleaned = email.strip().lower()
    if not cleaned or len(cleaned) > 254 or "\x00" in cleaned:
        return None
    return f"email:{cleaned}"


def request_budget(action: str, subjects, *, limit: int = 10, window_seconds: int = 60) -> bool:
    deduped = list(dict.fromkeys(str(subject) for subject in subjects if subject))
    if not deduped:
        deduped = ["unknown"]
    keys = [
        f"bytemoot:{action}:" + salted_hmac(f"{action}-budget", subject).hexdigest()
        for subject in deduped
    ]
    client = get_redis_client()
    return bool(client.eval(_RATE_LIMIT_LUA, len(keys), *keys, limit, window_seconds))


def auth_budget(
    request,
    action: str,
    *,
    limit: int = 10,
    window_seconds: int = 60,
    email: str | None = None,
    user_id: int | None = None,
    extra_subjects: tuple[str, ...] = (),
) -> bool:
    subjects = [f"net:{client_network_key(client_address(request))}"]
    user = getattr(request, "user", None)
    if user is not None and getattr(user, "is_authenticated", False) and user.pk:
        subjects.append(f"account:{user.pk}")
    if user_id is not None:
        subjects.append(f"target-user:{user_id}")
    email_subject = normalize_email_subject(email)
    if email_subject:
        subjects.append(email_subject)
    subjects.extend(extra_subjects)
    return request_budget(action, subjects, limit=limit, window_seconds=window_seconds)
