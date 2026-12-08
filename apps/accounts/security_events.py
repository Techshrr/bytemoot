from datetime import timedelta
from ipaddress import ip_network

from django.utils import timezone

from .models import SecurityEvent


def record_security_event(user_id, kind, *, address=None, metadata=None):
    masked = None
    if address and address != "unknown":
        network = ip_network(address, strict=False)
        prefix = 24 if network.version == 4 else 48
        masked = str(network.supernet(new_prefix=prefix))
    return SecurityEvent.objects.create(
        user_id=user_id, kind=kind, ip_net_masked=masked,
        metadata=metadata or {},
        expires_at=timezone.now() + timedelta(days=90),
    )
