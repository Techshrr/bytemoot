from datetime import timedelta
from random import randint

from django.utils import timezone

MAX_ATTEMPTS = 5


def retry_at(attempts):
    delay = 30 * 2 ** (attempts - 1)
    jitter = randint(0, delay // 4)  # noqa: S311 - retry timing is not security-sensitive.
    return timezone.now() + timedelta(seconds=delay + jitter)
