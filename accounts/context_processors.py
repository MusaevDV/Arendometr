from .access import get_membership, get_tenant_membership, tenant_for_user
from .permissions import PERMISSION_CODES
from notifications.models import Notification


def manage_context(request):
    """Права сотрудника для шаблонов панели."""
    membership = getattr(request, "owner_membership", None)
    if membership is None:
        membership = get_membership(getattr(request, "user", None))
    if membership is None:
        return {}
    effective = membership.effective_permissions()
    permissions = {code: code in effective for code in PERMISSION_CODES}
    permissions["team"] = membership.is_owner
    return {
        "owner_membership": membership,
        "owner": membership.owner,
        "owner_perms": permissions,
        "is_owner": membership.is_owner,
    }


def portal_context(request):
    user = getattr(request, "user", None)
    tenant = tenant_for_user(user)
    if tenant is None:
        return {}
    membership = get_tenant_membership(user)
    return {
        "portal_tenant": tenant,
        "portal_membership": membership,
        "portal_can_manage_team": membership.is_director if membership else True,
        "portal_unread_notifications": Notification.objects.filter(
            user=user, read_at__isnull=True
        ).count(),
    }
