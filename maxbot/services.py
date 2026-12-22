import secrets
from dataclasses import dataclass
from datetime import timedelta
from decimal import Decimal, InvalidOperation

from asgiref.sync import sync_to_async
from django.conf import settings
from django.core.exceptions import ImproperlyConfigured
from django.db import IntegrityError, transaction
from django.db.models import DecimalField, F, Q, Sum, Value
from django.db.models.functions import Coalesce
from django.utils import timezone

from accounts.models import User
from billing.models import Accrual
from contracts.models import Contract, Tenant, TenantMembership
from documents.models import ClosingDocument
from equipment.models import ContractEquipment
from metering.models import Meter, MeterReading
from metering.services import previous_value

from .models import MaxAccount, MaxLinkToken, MaxState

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
    if not user.is_active:
        return ROLE_GUEST
    if getattr(user, "owner_membership", None) is not None:
        return ROLE_LANDLORD
    if user.is_superuser:
        return ROLE_LANDLORD
    if getattr(user, "tenant_membership", None) is not None:
        return ROLE_TENANT
    if user.role == User.Role.TENANT:
        return ROLE_TENANT
    return ROLE_GUEST


def _display_name(user: User | None) -> str:
    if user is None:
        return ""
    membership = getattr(user, "tenant_membership", None)
    if membership is not None:
        return membership.tenant.display_name
    tenant = getattr(user, "tenant", None)
    if tenant is not None:
        return tenant.display_name
    return user.get_full_name() or user.username


def _tenant_ids_for_user(user: User):
    """Все арендаторы пользователя: membership и legacy Tenant.user."""
    return Tenant.objects.filter(
        Q(memberships__user=user) | Q(user=user)
    ).values_list("pk", flat=True)


def _ensure_tenant_membership(user: User, tenant: Tenant):
    TenantMembership.objects.get_or_create(
        user=user,
        defaults={
            "tenant": tenant,
            "role": TenantMembership.Role.DIRECTOR,
            "is_primary": tenant.user_id == user.pk,
            "phone": tenant.phone,
        },
    )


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
    # Не делаем select_related здесь: PostgreSQL не разрешает FOR UPDATE по
    # nullable-сторонам outer join (tenant/user у ссылки необязательны).
    link = (
        MaxLinkToken.objects.select_for_update()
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
    if link.tenant is not None:
        _ensure_tenant_membership(user, link.tenant)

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
        _ensure_tenant_membership(tenant.user, tenant)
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
    _ensure_tenant_membership(user, tenant)
    return user


def _paid_total():
    return Coalesce(
        Sum("payments__amount"),
        Value(Decimal("0")),
        output_field=DecimalField(max_digits=14, decimal_places=2),
    )


def _equipment_totals(user: User) -> dict[int, Decimal]:
    tenant_ids = _tenant_ids_for_user(user)
    rows = (
        ContractEquipment.objects.filter(contract__tenant_id__in=tenant_ids, is_active=True)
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
    tenant_ids = _tenant_ids_for_user(user)
    contracts = list(
        Contract.objects.filter(tenant_id__in=tenant_ids)
        .select_related("premises__building", "tenant")
        .order_by("-starts_on")
    )
    totals = _equipment_totals(user)
    for contract in contracts:
        contract.equipment_total_cached = totals.get(contract.pk, Decimal("0"))
    return contracts


@sync_to_async
def tenant_accruals(user: User, limit: int = 6) -> list[Accrual]:
    tenant_ids = _tenant_ids_for_user(user)
    return list(
        Accrual.objects.filter(contract__tenant_id__in=tenant_ids)
        .select_related("contract", "contract__premises")
        .annotate(paid_total=_paid_total())
        .prefetch_related("lines")
        .order_by("-period", "-id")[:limit]
    )


@sync_to_async
def tenant_documents(user: User, limit: int = 20) -> list[ClosingDocument]:
    tenant_ids = _tenant_ids_for_user(user)
    return list(
        ClosingDocument.objects.filter(accrual__contract__tenant_id__in=tenant_ids)
        .select_related("accrual", "accrual__contract")
        .order_by("-doc_date", "-id")[:limit]
    )


STATE_READING_VALUE = "reading:awaiting_value"
STATE_READING_CONFIRM = "reading:confirm"
STATE_TTL = timedelta(minutes=30)

MAX_CONSUMPTION = Decimal("100000")


class ReadingError(Exception):
    """Показание не принято. Текст показываем пользователю как есть."""


def get_state(max_user_id: int) -> MaxState | None:
    state = MaxState.objects.filter(max_user_id=max_user_id).first()
    if state is None:
        return None
    if state.updated_at < timezone.now() - STATE_TTL:
        state.state = ""
        state.data = {}
        state.save(update_fields=["state", "data", "updated_at"])
        return None
    return state


def set_state(max_user_id: int, state: str, **data) -> MaxState:
    obj, _ = MaxState.objects.update_or_create(
        max_user_id=max_user_id,
        defaults={"state": state, "data": data},
    )
    return obj


def clear_state(max_user_id: int) -> None:
    MaxState.objects.filter(max_user_id=max_user_id).update(state="", data={})


def mark_document_sent_to_max(document, max_user_id: int) -> None:
    document.max_sent_at = timezone.now()
    document.max_sent_to = str(max_user_id)[:500]
    document.save(update_fields=["max_sent_at", "max_sent_to"])


@dataclass(frozen=True)
class MeterInfo:
    meter: Meter
    last: MeterReading | None
    base: Decimal


def _tenant_meters_sync(user: User) -> list[MeterInfo]:
    tenant_ids = _tenant_ids_for_user(user)
    meters = list(
        Meter.objects.filter(premises__contracts__tenant_id__in=tenant_ids, is_active=True)
        .select_related("premises__building", "service")
        .distinct()
    )
    last_readings: dict[int, MeterReading] = {}
    for reading in MeterReading.objects.filter(meter__in=meters).order_by("meter_id", "-period"):
        last_readings.setdefault(reading.meter_id, reading)

    infos = []
    for meter in meters:
        last = last_readings.get(meter.pk)
        base = last.value if last is not None else meter.initial_value
        infos.append(MeterInfo(meter=meter, last=last, base=base))
    return infos


@sync_to_async
def tenant_meters(user: User) -> list[MeterInfo]:
    return _tenant_meters_sync(user)


def parse_reading_value(raw: str) -> Decimal:
    text = (raw or "").strip().replace(" ", "").replace(",", ".")
    if not text:
        raise ReadingError("Пришлите показание числом, например 1234,5")
    try:
        value = Decimal(text)
    except InvalidOperation as exc:
        raise ReadingError("Не понял число. Пример: 1234,5") from exc
    if value < 0:
        raise ReadingError("Показание не может быть отрицательным.")
    if value.as_tuple().exponent < -3:
        raise ReadingError("Не больше трёх знаков после запятой.")
    return value


def check_reading_value(value: Decimal, base: Decimal) -> None:
    if value < base:
        raise ReadingError(f"Показание не может быть меньше предыдущего ({base}).")
    if value - base > MAX_CONSUMPTION:
        raise ReadingError("Слишком большой расход — проверьте цифры.")


@sync_to_async
def save_reading(user: User, meter_id: int, value: Decimal) -> MeterReading:
    info = next(
        (item for item in _tenant_meters_sync(user) if item.meter.pk == meter_id),
        None,
    )
    if info is None:
        raise ReadingError("Счётчик не найден.")

    period = timezone.localdate().replace(day=1)
    if MeterReading.objects.filter(meter=info.meter, period=period).exists():
        raise ReadingError("За этот месяц показания уже переданы.")
    check_reading_value(value, previous_value(info.meter, period))

    try:
        return MeterReading.objects.create(
            meter=info.meter,
            period=period,
            value=value,
            submitted_by=user,
        )
    except IntegrityError as exc:
        raise ReadingError("Показание за этот месяц уже появилось. Откройте список заново.") from exc
