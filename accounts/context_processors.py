from .access import get_membership
from .permissions import PERMISSION_CODES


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
