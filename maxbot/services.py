import secrets
from dataclasses import dataclass
from datetime import date, timedelta
from decimal import Decimal, InvalidOperation

from asgiref.sync import sync_to_async
from accounts.access import accessible_buildings
from django.conf import settings
from django.core.exceptions import ImproperlyConfigured
from django.db import IntegrityError, transaction
from django.db.models import DecimalField, F, Q, Sum, Value
from django.db.models.functions import Coalesce
from django.utils import timezone

from accounts.models import User
from billing.models import Accrual, Payment, PaymentRequest
from billing.services import (
    PaymentRequestError,
    confirm_payment_request as confirm_payment_request_core,
    create_payment_request as create_payment_request_core,
    reject_payment_request as reject_payment_request_core,
)
from contracts.models import Contract, Tenant, TenantMembership
from documents.models import ClosingDocument
from equipment.models import ContractEquipment
from metering.models import Meter, MeterReading
from metering.services import SupplierReadingError, previous_value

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


def _month_shift(month: date, delta: int) -> date:
    index = month.year * 12 + month.month - 1 + delta
    return date(index // 12, index % 12 + 1, 1)


def statement_window(today: date | None = None, months: int = 12) -> tuple[date, date]:
    """Начало и начало последнего месяца окна (включительно)."""
    current = (today or timezone.localdate()).replace(day=1)
    return _month_shift(current, -(months - 1)), current


@dataclass(frozen=True)
class ReconciliationRow:
    month: date
    accrued: Decimal
    paid: Decimal
    balance: Decimal


@dataclass(frozen=True)
class Reconciliation:
    contract: Contract
    start: date
    end: date
    opening_balance: Decimal
    rows: tuple[ReconciliationRow, ...]
    accrued: Decimal
    paid: Decimal
    closing_balance: Decimal


@sync_to_async
def tenant_accruals_12(user: User) -> list[Accrual]:
    start, end = statement_window()
    return list(
        Accrual.objects.filter(
            contract__tenant_id__in=_tenant_ids_for_user(user),
            period__gte=start,
            period__lte=end,
        )
        .select_related("contract")
        .order_by("-period", "-id")
    )


@sync_to_async
def tenant_payments_12(user: User) -> list[Payment]:
    start, end = statement_window()
    return list(
        Payment.objects.filter(
            contract__tenant_id__in=_tenant_ids_for_user(user),
            paid_on__gte=start,
            paid_on__lt=_month_shift(end, 1),
        )
        .select_related("contract", "accrual")
        .order_by("-paid_on", "-id")
    )


@sync_to_async
def tenant_reconciliation(user: User, contract_id: int) -> Reconciliation | None:
    contract = (
        Contract.objects.filter(
            pk=contract_id, tenant_id__in=_tenant_ids_for_user(user)
        )
        .select_related("tenant", "premises__building__landlord")
        .first()
    )
    if contract is None:
        return None
    start, end = statement_window()
    accrued_by_month: dict[date, Decimal] = {}
    paid_by_month: dict[date, Decimal] = {}
    for period, total in contract.accruals.values_list("period", "total_amount"):
        month = period.replace(day=1)
        accrued_by_month[month] = accrued_by_month.get(month, Decimal("0.00")) + total
    for paid_on, amount in contract.payments.values_list("paid_on", "amount"):
        month = paid_on.replace(day=1)
        paid_by_month[month] = paid_by_month.get(month, Decimal("0.00")) + amount
    opening = sum(
        (amount for month, amount in accrued_by_month.items() if month < start),
        Decimal("0.00"),
    ) - sum(
        (amount for month, amount in paid_by_month.items() if month < start),
        Decimal("0.00"),
    )
    rows: list[ReconciliationRow] = []
    balance = opening
    accrued_total = Decimal("0.00")
    paid_total = Decimal("0.00")
    month = start
    while month <= end:
        accrued = accrued_by_month.get(month, Decimal("0.00"))
        paid = paid_by_month.get(month, Decimal("0.00"))
        balance += accrued - paid
        accrued_total += accrued
        paid_total += paid
        rows.append(ReconciliationRow(month, accrued, paid, balance))
        month = _month_shift(month, 1)
    return Reconciliation(
        contract=contract,
        start=start,
        end=end,
        opening_balance=opening,
        rows=tuple(rows),
        accrued=accrued_total,
        paid=paid_total,
        closing_balance=balance,
    )


def _tenant_can_pay(user: User) -> bool:
    membership = getattr(user, "tenant_membership", None)
    if membership is not None:
        return membership.has_permission("payments")
    return getattr(user, "tenant", None) is not None


@sync_to_async
def tenant_create_payment_request(
    user: User, accrual_id: int, amount: Decimal, *, reported_on: date | None = None
) -> PaymentRequest:
    if not _tenant_can_pay(user):
        raise PaymentRequestError("Нет прав на сообщение об оплате.")
    accrual = (
        Accrual.objects.filter(
            pk=accrual_id, contract__tenant_id__in=_tenant_ids_for_user(user)
        )
        .select_related("contract__tenant")
        .first()
    )
    if accrual is None:
        raise PaymentRequestError("Начисление не найдено.")
    return create_payment_request_core(
        accrual,
        amount,
        user=user,
        comment="Оплата по договору (сообщено арендатором)",
        reported_on=reported_on,
    )


@sync_to_async
def tenant_pending_payment_requests(user: User) -> list[PaymentRequest]:
    return list(
        PaymentRequest.objects.filter(
            tenant_id__in=_tenant_ids_for_user(user),
            status=PaymentRequest.Status.PENDING,
        )
        .select_related("contract", "accrual")
        .order_by("-created_at", "-pk")[:10]
    )


def _owner_finance_membership(user: User):
    membership = getattr(user, "owner_membership", None)
    if membership is None or not membership.has_permission("finance"):
        raise PaymentRequestError("Нет прав на подтверждение оплат.")
    return membership


@sync_to_async
def owner_pending_payment_requests(user: User) -> list[PaymentRequest]:
    membership = _owner_finance_membership(user)
    building_ids = accessible_buildings(membership).values_list("pk", flat=True)
    return list(
        PaymentRequest.objects.filter(
            status=PaymentRequest.Status.PENDING,
            contract__premises__building_id__in=building_ids,
        )
        .select_related("tenant", "contract", "accrual", "created_by")
        .order_by("reported_on", "pk")
    )


@sync_to_async
def owner_confirm_payment_request(user: User, request_id: int) -> PaymentRequest:
    return confirm_payment_request_core(request_id, user)


@sync_to_async
def owner_reject_payment_request(user: User, request_id: int) -> PaymentRequest:
    return reject_payment_request_core(request_id, user)


@dataclass(frozen=True)
class SupplierReadingStatus:
    building: object
    submission: object | None

    @property
    def submitted(self) -> bool:
        return bool(self.submission and self.submission.submitted_at)

    @property
    def submitted_at(self):
        return self.submission.submitted_at if self.submission else None

    @property
    def submitted_by(self):
        return self.submission.submitted_by if self.submission else None


@sync_to_async
def owner_supplier_reading_status(user: User, period: date | None = None):
    from metering.services import supplier_reading_buildings, supplier_submission_map

    membership = getattr(user, "owner_membership", None)
    if membership is None:
        return []
    period = (period or timezone.localdate()).replace(day=1)
    buildings = list(accessible_buildings(membership).order_by("name"))
    relevant = {
        row.pk
        for row in supplier_reading_buildings([building.pk for building in buildings])
    }
    submissions = supplier_submission_map(period, relevant)
    return [
        SupplierReadingStatus(building, submissions.get(building.pk))
        for building in buildings
        if building.pk in relevant
    ]


@sync_to_async
def owner_submit_supplier_readings(user: User, building_id: int, period: date):
    from buildings.models import Building
    from metering.services import mark_supplier_readings_submitted

    building = Building.objects.filter(pk=building_id).first()
    if building is None:
        raise SupplierReadingError("Здание не найдено.")
    return mark_supplier_readings_submitted(building, period, user)


STATE_READING_VALUE = "reading:awaiting_value"
STATE_READING_CONFIRM = "reading:confirm"
STATE_PAYMENT_AMOUNT = "payment:awaiting_amount"
STATE_PAYMENT_CONFIRM = "payment:confirm"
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


def parse_payment_amount(raw: str) -> Decimal:
    text = (raw or "").strip().replace(" ", "").replace(",", ".")
    if not text:
        raise PaymentRequestError("Пришлите сумму числом, например 50000")
    try:
        value = Decimal(text)
    except InvalidOperation as exc:
        raise PaymentRequestError("Не понял сумму. Пример: 50000 или 50000,50") from exc
    if value <= 0:
        raise PaymentRequestError("Сумма должна быть больше нуля.")
    if value.as_tuple().exponent < -2:
        raise PaymentRequestError("Не больше двух знаков после запятой.")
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
