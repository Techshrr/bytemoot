from django.db.models import Q

from .models import Report, RoleGrant


def active_grants(user):
    return RoleGrant.objects.filter(user_id=user.pk, revoked_at__isnull=True)


def can_review(user):
    return user.is_active and (user.is_superuser or active_grants(user).exists())


def can_moderate_node(user, node_id, *, lock=False):
    if not user.is_active:
        return False
    if user.is_superuser:
        return True
    grants = active_grants(user).filter(
        Q(scope_type="SITE") | Q(scope_type="NODE", node_id=node_id),
    )
    if lock:
        grants = grants.select_for_update()
    return grants.exists()


def accessible_reports(user, *, lock_grants=False):
    if not user.is_active:
        return Report.objects.none()
    if user.is_superuser:
        return Report.objects.all()
    grants = active_grants(user)
    if lock_grants:
        grants = grants.select_for_update()
    scopes = list(grants.order_by("pk").values_list("scope_type", "node_id", "role"))
    content = Q(topic__isnull=False) | Q(reply__isnull=False)
    if ("SITE", None, "ADMIN") in scopes:
        return Report.objects.all()
    if ("SITE", None, "MODERATOR") in scopes:
        return Report.objects.filter(content)
    nodes = [node_id for scope, node_id, _ in scopes if scope == "NODE"]
    return Report.objects.filter(Q(topic__node_id__in=nodes) | Q(reply__topic__node_id__in=nodes))
