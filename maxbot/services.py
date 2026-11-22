import secrets
from dataclasses import dataclass
from datetime import timedelta
from decimal import Decimal

from asgiref.sync import sync_to_async
from django.conf import settings
from django.core.exceptions import ImproperlyConfigured
from django.db import transaction
from django.db.models import DecimalField, F, Sum, Value
from django.db.models.functions import Coalesce
from django.utils import timezone

from accounts.models import User
from billing.models import Accrual
from contracts.models import Contract, Tenant
from documents.models import ClosingDocument
from equipment.models import ContractEquipment

from .models import MaxAccount, MaxLinkToken

ROLE_GUEST = "guest"
ROLE_TENANT = "tenant"
ROLE_LANDLORD = "landlord"

LINK_TTL = timedelta(days=7)


@dataclass(frozen=True)
class Actor:
    account: MaxAccount
    user: User | None
    role: str
    display_name: str


class LinkError(Exception):
    """Ссылка недействительна. Текст показываем пользователю как есть."""


def _role_for(user: User | None) -> str:
    if user is None:
        return ROLE_GUEST
    if user.is_superuser or user.role == User.Role.LANDLORD:
        return ROLE_LANDLORD
    if user.role == User.Role.TENANT:
        return ROLE_TENANT
    return ROLE_GUEST


def _display_name(user: User | None) -> str:
    if user is None:
        return ""
    tenant = getattr(user, "tenant", None)
    if tenant is not None:
        return tenant.name
    return user.get_full_name() or user.username


def get_actor(max_user_id: int) -> Actor:
    """Синхронная функция: её вызываем из async-хендлеров через sync_to_async."""
    account, _ = MaxAccount.objects.update_or_create(
        max_user_id=max_user_id,
        defaults={"last_seen_at": timezone.now()},
    )
    user = account.user
    return Actor(
        account=account,
        user=user,
        role=_role_for(user),
        display_name=_display_name(user),
    )


def link_account(max_user_id: int, user: User) -> MaxAccount:
    account, _ = MaxAccount.objects.update_or_create(
        max_user_id=max_user_id,
        defaults={"user": user, "linked_at": timezone.now()},
    )
    return account


def link_url(token: str) -> str:
    username = settings.MAX_BOT_USERNAME
    if not username:
        raise ImproperlyConfigured("MAX_BOT_USERNAME не задан в окружении")
    return f"https://max.ru/{username}?start={token}"


def create_tenant_link(tenant: Tenant, *, created_by=None) -> MaxLinkToken:
    return MaxLinkToken.objects.create(
        token=secrets.token_urlsafe(16),
        kind=MaxLinkToken.Kind.TENANT,
        tenant=tenant,
        created_by=created_by,
        expires_at=timezone.now() + LINK_TTL,
    )


def create_user_link(user, *, kind=MaxLinkToken.Kind.LANDLORD, created_by=None) -> MaxLinkToken:
    return MaxLinkToken.objects.create(
        token=secrets.token_urlsafe(16),
        kind=kind,
        user=user,
        created_by=created_by,
        expires_at=timezone.now() + LINK_TTL,
    )


@transaction.atomic
def consume_link(token: str, max_user_id: int) -> MaxAccount:
    link = (
        MaxLinkToken.objects.select_for_update()
        .select_related("tenant__user", "user")
        .filter(token=token)
        .first()
    )
    if link is None:
        raise LinkError("Ссылка не найдена. Попросите новую.")
    if link.used_at is not None:
        raise LinkError("Эта ссылка уже использована.")
    if link.expires_at <= timezone.now():
        raise LinkError("Срок действия ссылки истёк. Попросите новую.")

    user = link.user or (link.tenant.user if link.tenant else None)
    if user is None:
        if link.tenant is None:
            raise LinkError("Ссылка ни к кому не привязана.")
        user = _ensure_tenant_user(link.tenant)

    existing = MaxAccount.objects.select_related("user").filter(max_user_id=max_user_id).first()
    if existing is not None and existing.user_id and existing.user_id != user.pk:
        raise LinkError("Этот MAX-аккаунт уже привязан к другому пользователю.")

    linked = getattr(user, "max_account", None)
    if linked is not None and linked.max_user_id != max_user_id:
        raise LinkError("Этот пользователь уже привязан к другому MAX-аккаунту.")

    account, _ = MaxAccount.objects.update_or_create(
        max_user_id=max_user_id,
        defaults={"user": user, "linked_at": timezone.now()},
    )
    link.used_at = timezone.now()
    link.used_by = max_user_id
    link.save(update_fields=["used_at", "used_by"])
    return account


def _ensure_tenant_user(tenant: Tenant) -> User:
    """Арендатору без учётной записи создаём её — пароль не нужен, вход через MAX."""
    if tenant.user_id:
        return tenant.user

    base = f"tenant{tenant.pk}"
    username = base
    suffix = 1
    while User.objects.filter(username=username).exists():
        username = f"{base}_{suffix}"
        suffix += 1

    user = User(username=username, role=User.Role.TENANT, first_name=tenant.name[:150])
    user.set_unusable_password()
    user.save()
    tenant.user = user
    tenant.save(update_fields=["user"])
    return user


@sync_to_async
def tenant_contracts(user):
    return list(
        Contract.objects.filter(tenant__user=user)
        .select_related("premises__building")
        .order_by("-starts_on")
    )


@sync_to_async
def tenant_accruals(user, limit=6):
    return list(
        Accrual.objects.filter(contract__tenant__user=user)
        .select_related("contract", "contract__premises")
        .order_by("-period")[:limit]
    )

def _paid_total():
    return Coalesce(
        Sum("payments__amount"),
        Value(Decimal("0")),
        output_field=DecimalField(max_digits=14, decimal_places=2),
    )


def _equipment_totals(user: User) -> dict[int, Decimal]:
    rows = (
        ContractEquipment.objects.filter(contract__tenant__user=user, is_active=True)
        .values("contract_id")
        .annotate(
            total=Sum(
                F("quantity") * F("monthly_rate"),
                output_field=DecimalField(max_digits=14, decimal_places=2),
            )
        )
    )
    return {row["contract_id"]: row["total"] for row in rows}


@sync_to_async
def tenant_contracts(user: User) -> list[Contract]:
    contracts = list(
        Contract.objects.filter(tenant__user=user)
        .select_related("premises__building", "tenant")
        .order_by("-starts_on")
    )
    totals = _equipment_totals(user)
    for contract in contracts:
        contract.equipment_total_cached = totals.get(contract.pk, Decimal("0"))
    return contracts


@sync_to_async
def tenant_accruals(user: User, limit: int = 6) -> list[Accrual]:
    return list(
        Accrual.objects.filter(contract__tenant__user=user)
        .select_related("contract", "contract__premises")
        .annotate(paid_total=_paid_total())
        .prefetch_related("lines")
        .order_by("-period", "-id")[:limit]
    )


@sync_to_async
def tenant_documents(user: User, limit: int = 20) -> list[ClosingDocument]:
    return list(
        ClosingDocument.objects.filter(accrual__contract__tenant__user=user)
        .select_related("accrual", "accrual__contract")
        .order_by("-doc_date", "-id")[:limit]
    )
