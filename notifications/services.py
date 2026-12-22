"""Уведомления и письма для личного кабинета арендатора."""

import logging
from decimal import Decimal

from django.conf import settings
from django.contrib.auth import get_user_model
from django.core import mail
from django.db import IntegrityError
from django.urls import reverse
from django.utils import timezone

from billing.receivables import contract_receivables
from billing.services import active_contracts_for
from metering.models import Meter

from .models import Notification

logger = logging.getLogger(__name__)
ZERO = Decimal("0.00")


def absolute_url(url: str) -> str:
    if not url:
        return ""
    if url.startswith(("http://", "https://")):
        return url
    base = getattr(settings, "APP_BASE_URL", "").rstrip("/")
    return f"{base}/{url.lstrip('/')}" if base else url


def send_email(to_email: str, subject: str, message: str) -> bool:
    """Отправить письмо, не роняя основной сценарий при ошибке SMTP."""
    if not to_email:
        return False
    try:
        sent = mail.send_mail(
            subject,
            message,
            settings.DEFAULT_FROM_EMAIL,
            [to_email],
            fail_silently=False,
        )
    except Exception:  # noqa: BLE001 - почта не должна ломать действие пользователя
        logger.exception("Не удалось отправить письмо на %s", to_email)
        return False
    return bool(sent)


def tenant_users(tenant):
    """Все активные пользователи арендатора, включая старый Tenant.user."""
    User = get_user_model()
    users = list(
        User.objects.filter(
            tenant_membership__tenant=tenant, is_active=True
        ).order_by("username")
    )
    if tenant.user_id:
        legacy = tenant.user
        if legacy.is_active and legacy not in users:
            users.append(legacy)
    return users


def _notification_message(notification: Notification) -> str:
    lines = [notification.title, "", notification.message]
    if notification.url:
        lines.extend(["", f"Открыть: {absolute_url(notification.url)}"])
    return "\n".join(lines)


def notify_users(
    users,
    *,
    kind: str,
    title: str,
    message: str,
    url: str = "",
    key: str = "",
    send_email_notification: bool = True,
):
    """Создать уведомление в кабинете и попробовать отправить его на email."""
    created = []
    seen = set()
    for user in users:
        if not user.is_active or user.pk in seen:
            continue
        seen.add(user.pk)
        if key and Notification.objects.filter(user=user, key=key).exists():
            continue
        try:
            notification = Notification.objects.create(
                user=user,
                kind=kind,
                title=title,
                message=message,
                url=url,
                key=key,
            )
        except IntegrityError:
            # Уведомление уже создано параллельным запросом/процессом.
            continue
        if send_email_notification and send_email(
            user.email,
            f"Арендометр: {title}",
            _notification_message(notification),
        ):
            notification.email_sent_at = timezone.now()
            notification.save(update_fields=["email_sent_at"])
        try:
            from maxbot.delivery import send_text_to_user

            if send_text_to_user(user, _notification_message(notification)):
                notification.max_sent_at = timezone.now()
                notification.save(update_fields=["max_sent_at"])
        except Exception:  # noqa: BLE001 - MAX не должен ломать создание уведомления
            logger.exception("Не удалось отправить уведомление в MAX user=%s", user.pk)
        created.append(notification)
    return created


def notify_tenant(tenant, **kwargs):
    return notify_users(tenant_users(tenant), **kwargs)


def notify_accrual_issued(accrual, documents=None):
    """Сообщить арендатору о выставленном начислении и документах."""
    title = f"Начисление за {accrual.period:%m.%Y}"
    parts = [
        f"Договор № {accrual.contract.number}: начислено {accrual.total_amount} ₽.",
        f"Срок оплаты — {accrual.due_date:%d.%m.%Y}.",
    ]
    if documents:
        parts.append(
            "Документы: "
            + ", ".join(
                f"{document.get_kind_display()} № {document.number}"
                for document in documents
            )
            + "."
        )
    return notify_tenant(
        accrual.contract.tenant,
        kind=Notification.Kind.ACCRUAL,
        title=title,
        message=" ".join(parts),
        url=reverse("portal:accrual_detail", args=[accrual.pk]),
        key=f"accrual-issued:{accrual.pk}",
    )


def notify_payment_request_created(payment_request) -> int:
    """Сообщить собственникам с правом финансов, что пришла заявка на оплату."""
    from accounts.models import OwnerMembership
    from maxbot.delivery import send_text_to_user

    contract = payment_request.contract
    landlord = contract.premises.building.landlord
    accrual_text = (
        f"начисление {payment_request.accrual.period:%m.%Y}"
        if payment_request.accrual_id
        else "без привязки к начислению"
    )
    text = "\n".join(
        [
            "Новая заявка на оплату",
            "",
            f"{payment_request.tenant.display_name}: {_money(payment_request.amount)} ₽",
            f"Договор № {contract.number}, {accrual_text}.",
            f"Дата внесения: {payment_request.reported_on:%d.%m.%Y}.",
            "",
            "Откройте «Платежи» в боте, чтобы подтвердить получение.",
        ]
    )
    sent = 0
    for membership in OwnerMembership.objects.filter(owner=landlord).select_related("user"):
        if not membership.user.is_active or not membership.has_permission("finance"):
            continue
        if send_text_to_user(membership.user, text):
            sent += 1
    return sent


def notify_payment_confirmed(payment_request):
    """Сообщить арендатору, что собственник подтвердил оплату."""
    payment = payment_request.payment
    if payment is None:
        return []
    message = (
        f"Оплата {_money(payment.amount)} ₽ подтверждена. "
        f"Дата внесения: {payment_request.reported_on:%d.%m.%Y}."
    )
    url = (
        reverse("portal:accrual_detail", args=[payment_request.accrual_id])
        if payment_request.accrual_id
        else reverse("portal:accruals")
    )
    return notify_tenant(
        payment_request.tenant,
        kind=Notification.Kind.PAYMENT,
        title="Оплата подтверждена",
        message=message,
        url=url,
        key=f"payment-confirmed:{payment_request.pk}",
    )


def notify_payment_rejected(payment_request):
    """Сообщить арендатору, что собственник отклонил заявку на оплату."""
    url = (
        reverse("portal:accrual_detail", args=[payment_request.accrual_id])
        if payment_request.accrual_id
        else reverse("portal:accruals")
    )
    return notify_tenant(
        payment_request.tenant,
        kind=Notification.Kind.PAYMENT,
        title="Оплата не подтверждена",
        message=(
            f"Собственник отклонил заявку на оплату {_money(payment_request.amount)} ₽ "
            f"от {payment_request.reported_on:%d.%m.%Y}."
        ),
        url=url,
        key=f"payment-rejected:{payment_request.pk}",
    )


def send_invitation_email(user, password: str, *, context_label: str, login_url: str) -> bool:
    """Письмо с логином и одноразовым паролем для нового сотрудника."""
    name = user.get_full_name() or user.username
    body = "\n".join(
        [
            f"Здравствуйте, {name}!",
            "",
            f"Для вас создан доступ: {context_label}.",
            f"Логин: {user.username}",
            f"Пароль: {password}",
            "",
            f"Войти: {login_url}",
            "",
            "Пароль показывается один раз — сохраните его.",
        ]
    )
    return send_email(
        user.email,
        f"Доступ в Арендометр — {context_label}",
        body,
    )


def _money(value) -> str:
    return f"{value:,.2f}".replace(",", " ").replace(".", ",")


def _supplier_managers_for_building(building):
    from accounts.models import OwnerMembership

    memberships = (
        OwnerMembership.objects.filter(
            owner_id=building.landlord_id, user__is_active=True
        )
        .select_related("user")
        .prefetch_related("buildings")
    )
    for membership in memberships:
        if membership.is_owner or not membership.has_permission("metering"):
            continue
        if any(item.pk == building.pk for item in membership.buildings.all()):
            yield membership.user


def send_supplier_reading_reminders(today=None) -> int:
    """С 25-го числа напомнить управляющим передать показания поставщикам.

    Отправляется один раз за месяц и только если в MAX доставлено хотя бы
    одно сообщение. До 25-го числа функция ничего не делает.
    """
    from maxbot import ui
    from maxbot.delivery import send_text_with_keyboard_to_user
    from metering.models import SupplierReadingSubmission
    from metering.services import supplier_reading_buildings

    today = today or timezone.localdate()
    if today.day < 25:
        return 0
    period = today.replace(day=1)
    sent = 0
    for building in supplier_reading_buildings():
        submission = SupplierReadingSubmission.objects.filter(
            building=building, period=period
        ).first()
        if submission is not None and (
            submission.submitted_at or submission.reminder_sent_at
        ):
            continue
        text = ui.supplier_reminder_text(building, period)
        keyboard = ui.supplier_reminder_menu(building, period)
        delivered = 0
        for user in _supplier_managers_for_building(building):
            if send_text_with_keyboard_to_user(user, text, keyboard):
                delivered += 1
        if not delivered:
            continue
        if submission is None:
            submission = SupplierReadingSubmission.objects.create(
                building=building, period=period
            )
        submission.reminder_sent_at = timezone.now()
        submission.save(update_fields=["reminder_sent_at"])
        sent += delivered
    return sent


def notify_supplier_readings_submitted(submission) -> int:
    """Сообщить собственникам, что управляющий передал показания поставщикам."""
    from accounts.models import OwnerMembership
    from maxbot.delivery import send_text_to_user

    building = submission.building
    url = absolute_url(
        reverse("manage:readings") + f"?period={submission.period:%Y-%m}"
    )
    text = "\n".join(
        [
            "Показания поставщикам энергоносителей переданы",
            "",
            f"{building.name}, {submission.period:%m.%Y}.",
            f"Отметил: {submission.submitted_by.get_full_name() if submission.submitted_by else '—'}.",
            f"Открыть показания: {url}",
        ]
    )
    sent = 0
    for membership in (
        OwnerMembership.objects.filter(
            owner_id=building.landlord_id,
            role=OwnerMembership.Role.OWNER,
            user__is_active=True,
        )
        .select_related("user")
    ):
        if send_text_to_user(membership.user, text):
            sent += 1
    return sent


def send_reminders(today=None):
    """Создать напоминания о показаниях и просроченной оплате.

    Вызывается планировщиком раз в день. Повторные запуски безопасны:
    ключи уведомлений не дают создать дубликат за тот же период.
    """
    today = today or timezone.localdate()
    period = today.replace(day=1)
    contracts = list(
        active_contracts_for(period)
        .select_related("tenant")
        .prefetch_related("accruals", "payments")
    )
    created = []

    if today.day >= 20 and contracts:
        tenants = {}
        contract_ids_by_tenant = {}
        for contract in contracts:
            tenants[contract.tenant_id] = contract.tenant
            contract_ids_by_tenant.setdefault(contract.tenant_id, []).append(contract.pk)
        for tenant_id, tenant in tenants.items():
            meters = Meter.objects.filter(
                is_active=True,
                premises__contracts__id__in=contract_ids_by_tenant[tenant_id],
            ).distinct()
            if not meters.exists():
                continue
            missing = meters.exclude(readings__period=period)
            if not missing.exists():
                continue
            created.extend(
                notify_tenant(
                    tenant,
                    kind=Notification.Kind.READING,
                    title=f"Показания за {period:%m.%Y}",
                    message=(
                        f"Напоминаем передать показания счётчиков за {period:%m.%Y}. "
                        "Если показания уже переданы, просто проигнорируйте уведомление."
                    ),
                    url=reverse("portal:readings"),
                    key=f"reading-reminder:{tenant.pk}:{period:%Y-%m}",
                )
            )

    for row in contract_receivables(contracts, as_of=today):
        if row.overdue <= ZERO:
            continue
        contract = row.contract
        message = (
            f"По договору № {contract.number} просроченная задолженность "
            f"{_money(row.overdue)} ₽ (всего к оплате {_money(row.debt)} ₽)."
        )
        if row.oldest_due:
            message += f" Самый ранний срок оплаты — {row.oldest_due:%d.%m.%Y}."
        created.extend(
            notify_tenant(
                contract.tenant,
                kind=Notification.Kind.PAYMENT,
                title="Напоминание об оплате",
                message=message,
                url=reverse("portal:accruals"),
                key=f"payment-reminder:{contract.pk}:{period:%Y-%m}",
            )
        )
    send_supplier_reading_reminders(today)
    return created
