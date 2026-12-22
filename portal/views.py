from functools import wraps
from decimal import Decimal

from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.core.exceptions import PermissionDenied
from django.db.models import Sum
from django.http import FileResponse, Http404
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.utils import timezone
from django.views.decorators.http import require_POST

from accounts.access import (
    get_membership,
    get_tenant_membership,
    tenant_for_user,
)
from billing.models import Accrual, Payment, PaymentRequest
from billing.receivables import contract_receivables
from contracts.models import Contract, TenantMembership
from documents.models import ClosingDocument
from metering.models import Meter
from maxbot.models import MaxLinkToken
from notifications.models import Notification
from notifications.services import (
    absolute_url,
    notify_payment_request_created,
    send_invitation_email,
)

from .forms import MeterReadingForm, TenantMembershipForm, TenantTeamCreateForm
from maxbot.services import create_user_link, link_url

def _tenant(request):
    return tenant_for_user(request.user)


def _tenant_can(request, code):
    membership = get_tenant_membership(request.user)
    if membership is not None:
        return membership.has_permission(code)
    return _tenant(request) is not None


def tenant_permission_required(code):
    def decorator(view):
        @wraps(view)
        def wrapper(request, *args, **kwargs):
            if not _tenant_can(request, code):
                raise PermissionDenied
            return view(request, *args, **kwargs)

        return wrapper

    return decorator


def tenant_required(view):
    """Доступ только арендатору; арендодателя отправляем в админку."""

    @wraps(view)
    @login_required
    def wrapper(request, *args, **kwargs):
        tenant = _tenant(request)
        if tenant is None:
            if get_membership(request.user) is not None:
                messages.info(
                    request,
                    "Личный кабинет доступен арендаторам. Арендодателю — панель управления.",
                )
                return redirect("manage:dashboard")
            raise PermissionDenied
        return view(request, *args, **kwargs)

    return wrapper


@tenant_required
def notifications(request):
    queryset = Notification.objects.filter(user=request.user).order_by(
        "-created_at", "-pk"
    )
    unread_count = queryset.filter(read_at__isnull=True).count()
    items = list(queryset[:200])
    if unread_count:
        queryset.filter(read_at__isnull=True).update(read_at=timezone.now())
    return render(
        request,
        "portal/notifications.html",
        {"notifications": items, "unread_count": unread_count},
    )


def _contracts_for(request):
    return (
        Contract.objects.filter(tenant=_tenant(request))
        .select_related("premises", "premises__building")
        .order_by("-starts_on")
    )


def _tenant_contracts_with_state(request):
    """Разделить договоры на актуальные и архивные.

    Расторгнутый договор уходит в архив, только если по нему нет
    задолженности. Долг считается с учётом платежей без привязки к
    начислению, поэтому архив включается автоматически после оплаты.
    """
    contracts = list(
        _contracts_for(request).prefetch_related("accruals", "payments")
    )
    for row in contract_receivables(contracts):
        contract = row.contract
        contract.tenant_has_debt = row.debt > 0
        contract.tenant_archived = (
            contract.status == Contract.Status.TERMINATED and not contract.tenant_has_debt
        )
    active = [contract for contract in contracts if not contract.tenant_archived]
    archived = [contract for contract in contracts if contract.tenant_archived]
    return active, archived


def _meters_for(request):
    return (
        Meter.objects.filter(premises__contracts__tenant=_tenant(request), is_active=True)
        .select_related("premises", "premises__building", "service")
        .distinct()
    )


@login_required
def dashboard(request):
    tenant = _tenant(request)
    if tenant is None:
        return redirect("manage:dashboard")

    contracts, archived_contracts = _tenant_contracts_with_state(request)
    archived_contract_ids = [contract.pk for contract in archived_contracts]
    accruals = (
        Accrual.objects.filter(contract__tenant=tenant)
        .exclude(contract_id__in=archived_contract_ids)
        .select_related("contract", "contract__premises")
        .order_by("-period")[:6]
    )
    totals = Accrual.objects.filter(contract__tenant=tenant).aggregate(
        accrued=Sum("total_amount")
    )
    paid = Payment.objects.filter(contract__tenant=tenant).aggregate(
        paid=Sum("amount")
    )["paid"] or Decimal("0")
    accrued = totals["accrued"] or Decimal("0")
    documents_count = ClosingDocument.objects.filter(accrual__contract__tenant=tenant).count()

    context = {
        "tenant": tenant,
        "contracts": contracts,
        "archived_contracts": archived_contracts,
        "accruals": accruals,
        "accrued": accrued,
        "paid": paid,
        "debt": accrued - paid,
        "documents_count": documents_count,
    }
    return render(request, "portal/dashboard.html", context)


@tenant_required
def contract_list(request):
    contracts, archived_contracts = _tenant_contracts_with_state(request)
    return render(
        request,
        "portal/contracts.html",
        {"contracts": contracts, "archived_contracts": archived_contracts},
    )


@tenant_required
def contract_detail(request, pk):
    contract = get_object_or_404(
        _contracts_for(request).prefetch_related("accruals", "payments"), pk=pk
    )
    for row in contract_receivables([contract]):
        contract.tenant_has_debt = row.debt > 0
        contract.tenant_archived = (
            contract.status == Contract.Status.TERMINATED and not contract.tenant_has_debt
        )
    accruals = contract.accruals.prefetch_related("lines").order_by("-period")
    equipment_items = contract.equipment_items.filter(is_active=True).select_related("equipment")
    return render(
        request,
        "portal/contract_detail.html",
        {
            "contract": contract,
            "accruals": accruals,
            "equipment_items": equipment_items,
        },
    )


@tenant_required
def accrual_list(request):
    _, archived_contracts = _tenant_contracts_with_state(request)
    archived_contract_ids = [contract.pk for contract in archived_contracts]
    base = (
        Accrual.objects.filter(contract__tenant=_tenant(request))
        .select_related("contract", "contract__premises")
        .prefetch_related("lines")
        .order_by("-period")
    )
    return render(
        request,
        "portal/accruals.html",
        {
            "accruals": list(base.exclude(contract_id__in=archived_contract_ids)),
            "archived_accruals": list(base.filter(contract_id__in=archived_contract_ids)),
            "archived_contract_ids": archived_contract_ids,
        },
    )


@tenant_required
def accrual_detail(request, pk):
    accrual = get_object_or_404(
        Accrual.objects.filter(contract__tenant=_tenant(request))
        .select_related("contract", "contract__premises", "contract__premises__building")
        .prefetch_related("lines", "payments", "payment_requests"),
        pk=pk,
    )
    return render(
        request,
        "portal/accrual_detail.html",
        {
            "accrual": accrual,
            "documents": accrual.documents.all(),
        },
    )


@tenant_required
def reading_list(request):
    meters = _meters_for(request)
    rows = []
    for meter in meters:
        last = meter.readings.order_by("-period").first()
        rows.append({"meter": meter, "last": last})
    return render(request, "portal/readings.html", {"rows": rows})


@tenant_required
@tenant_permission_required("readings")
def reading_create(request):
    meter_id = request.GET.get("meter") or request.POST.get("meter")
    meters = _meters_for(request)
    meter = get_object_or_404(meters, pk=meter_id) if meter_id else meters.first()
    if meter is None:
        messages.warning(request, "У вас пока нет активных счётчиков.")
        return redirect("portal:readings")

    if request.method == "POST":
        form = MeterReadingForm(request.POST, meter=meter, user=request.user)
        if form.is_valid():
            form.save()
            messages.success(request, "Показания сохранены.")
            return redirect("portal:readings")
    else:
        form = MeterReadingForm(meter=meter, user=request.user)

    return render(
        request,
        "portal/reading_form.html",
        {"form": form, "meter": meter, "meters": meters},
    )


@tenant_required
def document_list(request):
    documents = (
        ClosingDocument.objects.filter(accrual__contract__tenant=_tenant(request))
        .select_related("accrual", "accrual__contract")
        .order_by("-doc_date", "-pk")
    )
    return render(request, "portal/documents.html", {"documents": documents})


@tenant_required
def document_view(request, pk):
    document = get_object_or_404(
        ClosingDocument.objects.filter(accrual__contract__tenant=_tenant(request)), pk=pk
    )
    if document.pdf_file:
        return FileResponse(
            document.pdf_file.open("rb"),
            content_type="application/pdf",
            as_attachment=False,
            filename=document.pdf_filename,
        )
    if not document.file:
        raise Http404("Файл документа не сформирован.")
    return FileResponse(
        document.file.open("rb"),
        content_type="text/html; charset=utf-8",
        as_attachment=False,
        filename=document.filename,
    )


@tenant_required
@tenant_permission_required("payments")
@require_POST
def payment_create(request):
    """Арендатор сообщает об оплате — создаётся заявка для арендодателя."""
    accrual = get_object_or_404(
        Accrual.objects.filter(contract__tenant=_tenant(request)), pk=request.POST.get("accrual")
    )
    amount = request.POST.get("amount")
    try:
        amount = Decimal(amount)
    except (TypeError, ValueError):
        messages.error(request, "Некорректная сумма.")
        return redirect("portal:accrual_detail", pk=accrual.pk)
    if amount <= 0:
        messages.error(request, "Сумма должна быть больше нуля.")
        return redirect("portal:accrual_detail", pk=accrual.pk)

    payment_request = PaymentRequest.objects.create(
        tenant=accrual.contract.tenant,
        contract=accrual.contract,
        accrual=accrual,
        amount=amount,
        reported_on=timezone.localdate(),
        created_by=request.user,
    )
    notify_payment_request_created(payment_request)
    messages.success(
        request,
        "Заявка на оплату передана собственнику. "
        "После подтверждения оплата появится в начислениях.",
    )
    return redirect("portal:accrual_detail", pk=accrual.pk)

@tenant_required
def max_link(request):
    tenant = _tenant(request)
    link = None
    if request.method == "POST":
        link = create_user_link(
            request.user,
            kind=MaxLinkToken.Kind.TENANT,
            created_by=request.user,
        )

    linked = bool(getattr(request.user, "max_account", None))
    context = {"tenant": tenant, "linked": linked}
    if link is not None:
        context["url"] = link_url(link.token)
        context["expires_at"] = link.expires_at
    return render(request, "portal/max_link.html", context)


def _ensure_legacy_tenant_membership(tenant):
    """Для старых данных: Tenant.user без TenantMembership становится руководителем."""
    if tenant.memberships.exists() or not tenant.user_id:
        return
    TenantMembership.objects.get_or_create(
        user_id=tenant.user_id,
        defaults={
            "tenant": tenant,
            "role": TenantMembership.Role.DIRECTOR,
            "is_primary": True,
            "phone": tenant.phone,
        },
    )


@tenant_required
@tenant_permission_required("team")
def team(request):
    tenant = _tenant(request)
    _ensure_legacy_tenant_membership(tenant)
    memberships = list(
        TenantMembership.objects.filter(tenant=tenant)
        .select_related("user")
        .order_by("-is_primary", "user__last_name", "user__first_name", "user__username")
    )
    return render(
        request,
        "portal/team.html",
        {"tenant": tenant, "memberships": memberships},
    )


@tenant_required
@tenant_permission_required("team")
def team_create(request):
    tenant = _tenant(request)
    form = TenantTeamCreateForm(request.POST or None, tenant=tenant)
    if request.method == "POST" and form.is_valid():
        user, password = form.save()
        if tenant.user_id is None:
            tenant.user = user
            tenant.save(update_fields=["user"])
        invited = send_invitation_email(
            user,
            password,
            context_label=f"личный кабинет арендатора «{tenant.display_name}»",
            login_url=absolute_url(reverse("login")),
        )
        messages.success(
            request,
            f"Сотрудник добавлен. Логин: {user.username}, пароль: {password}. "
            "Пароль показывается один раз — передайте его сотруднику.",
        )
        if invited:
            messages.info(request, f"Приглашение отправлено на {user.email}.")
        else:
            messages.warning(
                request,
                "Письмо с приглашением не отправлено — проверьте настройки почты. "
                "Логин и пароль показаны выше.",
            )
        return redirect("portal:team")
    return render(
        request,
        "portal/team_form.html",
        {"form": form, "tenant": tenant, "title": "Новый сотрудник"},
    )


@tenant_required
@tenant_permission_required("team")
def team_edit(request, pk):
    tenant = _tenant(request)
    membership = get_object_or_404(
        TenantMembership.objects.select_related("user"),
        pk=pk,
        tenant=tenant,
    )
    form = TenantMembershipForm(request.POST or None, instance=membership, tenant=tenant)
    if request.method == "POST" and form.is_valid():
        form.save()
        messages.success(request, "Роль и контактные данные сотрудника сохранены.")
        if membership.user_id == request.user.pk and not membership.is_director:
            return redirect("portal:dashboard")
        return redirect("portal:team")
    return render(
        request,
        "portal/team_form.html",
        {
            "form": form,
            "tenant": tenant,
            "membership": membership,
            "title": f"Сотрудник: {membership.user}",
        },
    )


@tenant_required
@tenant_permission_required("team")
@require_POST
def team_delete(request, pk):
    tenant = _tenant(request)
    membership = get_object_or_404(
        TenantMembership.objects.select_related("user"),
        pk=pk,
        tenant=tenant,
    )
    if membership.user_id == request.user.pk:
        messages.error(request, "Нельзя удалить из команды самого себя.")
        return redirect("portal:team")
    if membership.is_director and not TenantMembership.objects.filter(
        tenant=tenant, role=TenantMembership.Role.DIRECTOR
    ).exclude(pk=membership.pk).exists():
        messages.error(request, "В команде должен остаться хотя бы один руководитель.")
        return redirect("portal:team")

    was_primary = membership.is_primary
    user = membership.user
    if tenant.user_id == user.pk:
        tenant.user = None
        tenant.save(update_fields=["user"])
    membership.delete()
    user.is_active = False
    user.save(update_fields=["is_active"])
    if was_primary:
        remaining = TenantMembership.objects.filter(tenant=tenant)
        next_membership = remaining.filter(
            role=TenantMembership.Role.DIRECTOR
        ).order_by("pk").first() or remaining.order_by("pk").first()
        if next_membership is not None:
            next_membership.is_primary = True
            next_membership.save(update_fields=["is_primary"])
    messages.success(request, f"Сотрудник {user} удалён из команды.")
    return redirect("portal:team")
