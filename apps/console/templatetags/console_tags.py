from django import template

register = template.Library()

_SUCCESS_CODES = {
    "READY",
    "ACTIVE",
    "PUBLISHED",
    "COMPLETED",
    "DONE",
    "RESOLVED",
    "DRAWN",
    "TRUE",
    "FUNCTIONAL_VERIFIED",
    "CREDENTIAL_VERIFIED",
}
_WARN_CODES = {
    "PENDING_ACCEPT",
    "AWAITING_DEPOSIT",
    "FUNDED",
    "DELIVERED",
    "PENDING",
    "PROCESSING",
    "OPEN",
    "TRIAGED",
    "READ_ONLY",
    "UNCONFIGURED",
    "CONFIG_PRESENT",
    "ENDPOINT_REACHABLE",
}
_DANGER_CODES = {
    "DISPUTED",
    "SUSPENDED",
    "REVOKED",
    "FAILED",
    "MISCONFIGURED",
    "UNAVAILABLE",
    "HIDDEN",
    "REJECTED",
    "CANCELLED",
    "CLOSED",
    "BLOCKED",
}


@register.filter
def fmt_bytes(value: int | None) -> str:
    size = int(value or 0)
    if size < 1024:
        return f"{size} B"
    if size < 1024 * 1024:
        return f"{size / 1024:.1f} KB"
    return f"{size / (1024 * 1024):.2f} MB"


@register.filter
def status_tone(status: str | None) -> str:
    code = (status or "").upper()
    if code in _SUCCESS_CODES:
        return "success"
    if code in _WARN_CODES:
        return "warn"
    if code in _DANGER_CODES:
        return "danger"
    return "neutral"
