"""Доступ сотрудников к контуру собственника."""

from functools import wraps

from django.core.exceptions import PermissionDenied

from buildings.models import Building


def get_membership(user):
    if not getattr(user, "is_authenticated", False):
        return None
    return getattr(user, "owner_membership", None)


def get_tenant_membership(user):
    """Членство пользователя в команде арендатора (если есть)."""
    if not getattr(user, "is_authenticated", False):
        return None
    return getattr(user, "tenant_membership", None)


def tenant_for_user(user):
    """Текущий арендатор пользователя: membership или legacy Tenant.user."""
    membership = get_tenant_membership(user)
    if membership is not None:
        return membership.tenant
    return getattr(user, "tenant", None)


def accessible_buildings(membership):
    """Здания, доступные участнику контура (для владельца — все здания)."""
    if membership is None:
        return Building.objects.none()
    queryset = Building.objects.filter(landlord_id=membership.owner_id)
    if membership.is_owner:
        return queryset
    return queryset.filter(pk__in=membership.buildings.values("pk"))


def owner_permission_required(permission):
    """Требовать право на действие у сотрудника собственника."""

    def decorator(view):
        @wraps(view)
        def wrapper(request, *args, **kwargs):
            membership = getattr(request, "owner_membership", None)
            if membership is None or not membership.has_permission(permission):
                raise PermissionDenied
            return view(request, *args, **kwargs)

        return wrapper

    return decorator


def owner_role_required(view):
    """Только владелец контура (управление командой)."""

    @wraps(view)
    def wrapper(request, *args, **kwargs):
        membership = getattr(request, "owner_membership", None)
        if membership is None or not membership.is_owner:
            raise PermissionDenied
        return view(request, *args, **kwargs)

    return wrapper
