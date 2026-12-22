"""Интерфейс арендодателя: дашборд, показания, начисления."""

import csv
import logging
from datetime import date, datetime
from decimal import Decimal, InvalidOperation
from functools import wraps

from django.conf import settings
from django.contrib import messages
from django.contrib.auth import get_user_model
from django.contrib.auth.decorators import login_required
from django.core.exceptions import PermissionDenied, ValidationError
from django.db.models import Count, Prefetch, Q, Sum
from django.http import FileResponse, Http404, HttpResponse, JsonResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.utils import timezone
from django.utils.crypto import get_random_string
from django.utils.http import url_has_allowed_host_and_scheme
from django.views.decorators.http import require_GET, require_POST

from accounts.access import (
    accessible_buildings,
    get_membership,
    owner_permission_required,
    owner_role_required,
)
from accounts.forms import OwnerMembershipForm, TeamCreateForm
from accounts.models import OwnerMembership
from accounts.permissions import ROLE_DEFAULT_PERMISSIONS
from billing.models import (
    Accrual,
    AccrualLine,
    Payment,
    PaymentRequest,
    Supplier,
    SupplierInvoice,
    SupplierPayment,
    TaxCharge,
)
from billing.receivables import BUCKETS, contract_receivables, receivables_summary
from billing.services import (
    PaymentRequestError,
    build_accrual,
    build_month,
    confirm_payment_request,
    month_start,
    reject_payment_request,
)
from buildings.models import Building, BuildingDocument, Landlord, LandPlot, Premises
from contracts.models import Contract, Tenant, TenantMembership
from contracts.dadata import (
    DadataLookupError,
    lookup_bank_by_bic,
    lookup_party_by_inn,
    suggest_address,
    suggest_party_by_name,
    validate_inn,
)
from documents.models import ClosingDocument
from documents.services import build_documents, send_invoice_email
from equipment.models import ContractEquipment, Equipment
from maxbot.services import create_tenant_link, create_user_link, link_url
from maxbot.delivery import send_invoice_to_max
from metering.models import (
    BuildingMeter,
    BuildingMeterReading,
    Meter,
    MeterReading,
    ServiceCharge,
    UtilityService,
    UtilityTariff,
)
from metering.services import (
    building_consumption,
    supplier_reading_buildings,
    supplier_submission_map,
)
from notifications.services import (
    absolute_url,
    notify_accrual_issued,
    notify_payment_confirmed,
    notify_payment_rejected,
    send_invitation_email,
)

from .forms import (
    BuildingForm,
    BuildingMeterForm,
    BuildingDocumentForm,
    ContractEquipmentForm,
    ContractForm,
    EquipmentForm,
    LandlordForm,
    LandPlotForm,
    MeterForm,
    PaymentForm,
    PremisesForm,
    SupplierForm,
    SupplierInvoiceForm,
    SupplierPaymentForm,
    TaxChargeForm,
    TenantForm,
    UtilityServiceForm,
    UtilityTariffForm,
)

MONEY = Decimal("0.01")
ZERO = Decimal("0")
logger = logging.getLogger(__name__)
DADATA_SCOPE_PERMISSIONS = {
    "tenant": "tenants",
    "landlord": "organization",
    "building": "properties",
    "supplier": "finance",
}


def landlord_required(view):
    """Доступ сотруднику контура собственника; арендатора — в его кабинет."""

    @wraps(view)
    @login_required
    def wrapper(request, *args, **kwargs):
        user = request.user
        membership = get_membership(user)
        if membership is None:
            if getattr(user, "tenant", None) is not None:
                return redirect("portal:dashboard")
            raise PermissionDenied
        request.owner_membership = membership
        request.owner = membership.owner
        request.accessible_buildings = accessible_buildings(membership)
        request.building_ids = list(
            request.accessible_buildings.values_list("pk", flat=True)
        )
        return view(request, *args, **kwargs)

    return wrapper


def _period(request) -> date:
    raw = request.POST.get("period") or request.GET.get("period")
    if raw:
        try:
            return datetime.strptime(raw, "%Y-%m").date()
        except ValueError:
            messages.warning(request, "Месяц указан неверно, показан текущий.")
    return month_start()


def _decimal(value):
    if value is None:
        return None
    text = str(value).strip().replace(" ", "").replace(",", ".")
    if not text:
        return None
    try:
        return Decimal(text)
    except InvalidOperation:
        return None


def _parse_date(value, default=None):
    try:
        return datetime.strptime(value, "%Y-%m-%d").date()
    except (TypeError, ValueError):
        return default or timezone.localdate()


def _safe_next(request, default=""):
    """Безопасный адрес возврата после сохранения формы."""
    candidate = request.POST.get("next") or request.GET.get("next") or ""
    if candidate and url_has_allowed_host_and_scheme(
        candidate,
        allowed_hosts={request.get_host()},
        require_https=request.is_secure(),
    ):
        return candidate
    return default


def _render_form(
    request,
    form,
    *,
    title,
    section,
    back_url,
    submit_label="Сохранить",
    subtitle="",
    template="manage/form_page.html",
    next_url="",
    notice="",
    **extra,
):
    context = {
        "section": section,
        "title": title,
        "subtitle": subtitle,
        "form": form,
        "submit_label": submit_label,
        "back_url": back_url,
        "cancel_url": next_url or back_url,
        "next_url": next_url,
        "notice": notice,
    }
    context.update(extra)
    return render(request, template, context)


def _reading_state(model, meter, period):
    """Текущее показание за период, база для сравнения и последнее известное."""
    current = model.objects.filter(meter=meter, period=period).first()
    previous = model.objects.filter(meter=meter, period__lt=period).order_by("-period").first()
    base = previous.value if previous is not None else meter.initial_value
    return {
        "current": current,
        "previous": previous,
        "base": base,
        "last": current or previous,
    }


@landlord_required
def dashboard(request):
    month = month_start()
    buildings = request.accessible_buildings
    building_ids = request.building_ids
    total_area = sum((building.share_base_area for building in buildings), ZERO)
    contracts = list(
        Contract.objects.filter(
            status=Contract.Status.ACTIVE,
            premises__building_id__in=building_ids,
        ).select_related(
            "tenant", "premises", "premises__building"
        )
    )
    occupied_area = sum((contract.area for contract in contracts), ZERO)
    occupancy = (
        (occupied_area / total_area * 100).quantize(Decimal("0.1")) if total_area else ZERO
    )

    accruals_for_scope = Accrual.objects.filter(
        contract__premises__building_id__in=building_ids
    )
    month_accrued = accruals_for_scope.filter(period=month).aggregate(
        total=Sum("total_amount")
    )["total"] or ZERO
    total_accrued = accruals_for_scope.aggregate(total=Sum("total_amount"))["total"] or ZERO
    total_paid = (
        Payment.objects.filter(
            contract__premises__building_id__in=building_ids
        ).aggregate(total=Sum("amount"))["total"]
        or ZERO
    )
    debt = total_accrued - total_paid

    debt_rows = []
    for contract in contracts:
        accrued = contract.accruals.aggregate(total=Sum("total_amount"))["total"] or ZERO
        paid = contract.payments.aggregate(total=Sum("amount"))["total"] or ZERO
        if accrued - paid > 0:
            debt_rows.append(
                {
                    "contract": contract,
                    "accrued": accrued,
                    "paid": paid,
                    "debt": accrued - paid,
                }
            )
    debt_rows.sort(key=lambda row: row["debt"], reverse=True)

    recent = []
    for reading in MeterReading.objects.select_related(
        "meter__service", "meter__premises__building"
    ).filter(
        meter__premises__building_id__in=building_ids
    ).order_by("-period", "-taken_on")[:8]:
        recent.append(
            {
                "label": f"{reading.meter.premises.building.name}, пом. "
                f"{reading.meter.premises.number}",
                "service": reading.meter.service.name,
                "scope": "индивидуальный",
                "period": reading.period,
                "value": reading.value,
                "unit": reading.meter.service.unit,
            }
        )
    for reading in BuildingMeterReading.objects.select_related(
        "meter__service__building"
    ).filter(
        meter__service__building_id__in=building_ids
    ).order_by("-period", "-taken_on")[:8]:
        recent.append(
            {
                "label": reading.meter.service.building.name,
                "service": reading.meter.service.name,
                "scope": "общедомовой",
                "period": reading.period,
                "value": reading.value,
                "unit": reading.meter.service.unit,
            }
        )
    recent.sort(key=lambda row: row["period"], reverse=True)

    context = {
        "section": "dashboard",
        "month": month,
        "buildings_count": buildings.count(),
        "premises_count": sum(building.premises.count() for building in buildings),
        "total_area": total_area,
        "occupied_area": occupied_area,
        "occupancy": occupancy,
        "contracts_count": len(contracts),
        "month_accrued": month_accrued,
        "debt": debt,
        "debt_rows": debt_rows[:8],
        "recent_readings": recent[:8],
        "unpaid_count": len(debt_rows),
    }
    return render(request, "manage/dashboard.html", context)


def _label_individual(meter):
    return (
        f"{meter.premises.building.name}, пом. {meter.premises.number} — "
        f"{meter.service.name}"
    )


def _label_building(meter):
    return f"{meter.service.building.name} — {meter.service.name} (общедомовой)"


@landlord_required
def readings(request):
    period = _period(request)
    kind = request.POST.get("kind") or request.GET.get("kind") or "all"

    individual = list(
        Meter.objects.filter(
            is_active=True,
            premises__building_id__in=request.building_ids,
        )
        .select_related("premises__building", "service")
        .order_by("premises__building__name", "premises__number", "service__name")
    )
    building_meters = list(
        BuildingMeter.objects.filter(
            is_active=True,
            service__building_id__in=request.building_ids,
        )
        .select_related("service__building")
        .order_by("service__building__name", "service__name")
    )
    if kind != "all":
        individual = [meter for meter in individual if meter.service.kind == kind]
        building_meters = [meter for meter in building_meters if meter.service.kind == kind]

    if request.method == "POST":
        if not request.owner_membership.has_permission("metering"):
            raise PermissionDenied
        saved = 0
        errors = []
        for meter in individual:
            raw = request.POST.get(f"meter_{meter.pk}", "").strip()
            if not raw:
                continue
            value = _decimal(raw)
            if value is None:
                errors.append(f"{_label_individual(meter)}: не число ({raw})")
                continue
            state = _reading_state(MeterReading, meter, period)
            if value < state["base"]:
                errors.append(
                    f"{_label_individual(meter)}: {value} меньше предыдущего ({state['base']})"
                )
                continue
            MeterReading.objects.update_or_create(
                meter=meter,
                period=period,
                defaults={
                    "value": value,
                    "taken_on": timezone.localdate(),
                    "submitted_by": request.user,
                },
            )
            saved += 1

        for meter in building_meters:
            raw = request.POST.get(f"bmeter_{meter.pk}", "").strip()
            if not raw:
                continue
            value = _decimal(raw)
            if value is None:
                errors.append(f"{_label_building(meter)}: не число ({raw})")
                continue
            state = _reading_state(BuildingMeterReading, meter, period)
            if value < state["base"]:
                errors.append(
                    f"{_label_building(meter)}: {value} меньше предыдущего ({state['base']})"
                )
                continue
            BuildingMeterReading.objects.update_or_create(
                meter=meter,
                period=period,
                defaults={
                    "value": value,
                    "taken_on": timezone.localdate(),
                    "submitted_by": request.user,
                },
            )
            saved += 1

        for error in errors:
            messages.warning(request, error)
        if saved:
            messages.success(request, f"Сохранено показаний: {saved}.")
        elif not errors:
            messages.info(request, "Не введено ни одного показания.")
        return redirect(
            f"{reverse('manage:readings')}?period={period:%Y-%m}&kind={kind}"
        )

    individual_rows = [
        {"meter": meter, "state": _reading_state(MeterReading, meter, period)}
        for meter in individual
    ]
    building_rows = [
        {"meter": meter, "state": _reading_state(BuildingMeterReading, meter, period)}
        for meter in building_meters
    ]
    supplier_buildings = list(
        supplier_reading_buildings(request.building_ids).order_by("name")
    )
    supplier_submissions = supplier_submission_map(
        period, [building.pk for building in supplier_buildings]
    )
    supplier_status_rows = [
        {"building": building, "submission": supplier_submissions.get(building.pk)}
        for building in supplier_buildings
    ]

    context = {
        "section": "readings",
        "period": period,
        "kind": kind,
        "kinds": UtilityService.Kind.choices,
        "individual_rows": individual_rows,
        "building_rows": building_rows,
        "supplier_status_rows": supplier_status_rows,
    }
    return render(request, "manage/readings.html", context)


@landlord_required
def accruals(request):
    period_raw = request.GET.get("period")
    period = None
    if period_raw:
        try:
            period = datetime.strptime(period_raw, "%Y-%m").date()
        except ValueError:
            messages.warning(request, "Месяц указан неверно.")

    queryset = (
        Accrual.objects.filter(
            contract__premises__building_id__in=request.building_ids
        )
        .select_related("contract__tenant", "contract__premises__building")
        .order_by("-period", "contract__number")
    )
    if period:
        queryset = queryset.filter(period=period)
    accrual_list = list(queryset[:300])

    context = {
        "section": "accruals",
        "accruals": accrual_list,
        "period": period,
        "default_period": period or month_start(),
        "total": sum((item.total_amount for item in accrual_list), ZERO),
        "debt": sum((item.debt for item in accrual_list), ZERO),
    }
    return render(request, "manage/accruals.html", context)


@landlord_required
@owner_permission_required("finance")
def accrual_create(request):
    contracts = list(
        Contract.objects.filter(
            status=Contract.Status.ACTIVE,
            premises__building_id__in=request.building_ids,
        )
        .select_related("tenant", "premises", "premises__building")
        .order_by("number")
    )
    period = _period(request)
    selected_contract = request.GET.get("contract") or ""

    if request.method == "POST":
        contract = get_object_or_404(
            Contract,
            pk=request.POST.get("contract"),
            premises__building_id__in=request.building_ids,
        )
        mode = request.POST.get("mode", "manual")
        note = request.POST.get("note", "").strip()

        if mode == "auto":
            try:
                accrual = build_accrual(contract, period)
            except ValueError as exc:
                messages.error(request, str(exc))
                return redirect(f"{reverse('manage:accrual_create')}?period={period:%Y-%m}")
            messages.success(
                request, f"Начисление за {period:%m.%Y} рассчитано по показаниям."
            )
            return redirect("manage:accrual_detail", pk=accrual.pk)

        rent = _decimal(request.POST.get("rent_amount"))
        if rent is None:
            rent = contract.monthly_rent
        if rent <= 0:
            messages.error(request, "Сумма аренды должна быть больше нуля.")
        else:
            accrual = Accrual.objects.filter(contract=contract, period=period).first()
            if accrual is not None:
                messages.warning(
                    request, f"Начисление за {period:%m.%Y} уже существует — открываю его."
                )
                return redirect("manage:accrual_detail", pk=accrual.pk)
            accrual = Accrual.objects.create(
                contract=contract,
                period=period,
                area_share=contract.share_ratio,
                note=note,
            )
            AccrualLine.objects.create(
                accrual=accrual,
                kind=AccrualLine.Kind.RENT,
                description=(
                    f"Аренда по договору № {contract.number} (внесено вручную)"
                ),
                quantity=Decimal("1"),
                unit="мес.",
                unit_price=rent,
                amount=rent,
            )
            accrual.recalc_totals()
            messages.success(
                request, f"Начисление за {period:%m.%Y} на сумму {accrual.total_amount} ₽ создано."
            )
            return redirect("manage:accrual_detail", pk=accrual.pk)

    context = {
        "section": "accruals",
        "contracts": contracts,
        "period": period,
        "selected_contract": str(selected_contract),
    }
    return render(request, "manage/accrual_form.html", context)


@landlord_required
def accrual_detail(request, pk):
    accrual = get_object_or_404(
        Accrual.objects.filter(
            contract__premises__building_id__in=request.building_ids
        ).select_related(
            "contract__tenant", "contract__premises__building"
        ).prefetch_related("lines", "payments", "documents", "contract__equipment_items"),
        pk=pk,
    )
    context = {
        "section": "accruals",
        "accrual": accrual,
        "documents": accrual.documents.all(),
        "payments": accrual.payments.all(),
        "line_kinds": AccrualLine.Kind.choices,
        "today": timezone.localdate(),
    }
    return render(request, "manage/accrual_detail.html", context)


@landlord_required
@owner_permission_required("finance")
@require_POST
def accrual_recalc(request, pk):
    accrual = get_object_or_404(
        Accrual,
        pk=pk,
        contract__premises__building_id__in=request.building_ids,
    )
    try:
        build_accrual(accrual.contract, accrual.period, force=True)
    except ValueError as exc:
        messages.error(request, str(exc))
    else:
        messages.success(request, "Начисление пересчитано по договору и показаниям.")
    return redirect("manage:accrual_detail", pk=pk)


@landlord_required
@owner_permission_required("finance")
@require_POST
def accrual_issue(request, pk):
    accrual = get_object_or_404(
        Accrual,
        pk=pk,
        contract__premises__building_id__in=request.building_ids,
    )
    was_issued = accrual.status == Accrual.Status.ISSUED
    accrual.issue()
    documents = build_documents(accrual, force=was_issued)
    try:
        notify_accrual_issued(accrual, documents)
    except Exception:  # noqa: BLE001 - уведомление не должно ломать выставление
        logger.exception("Не удалось создать уведомление по начислению %s", accrual.pk)
    messages.success(
        request, f"Начисление выставлено, документов сформировано: {len(documents)}."
    )
    for document in documents:
        if document.kind == ClosingDocument.Kind.INVOICE and not document.emailed_at:
            sent, note = send_invoice_email(document)
            if sent:
                messages.success(request, note)
            else:
                messages.warning(request, note)
        if document.kind == ClosingDocument.Kind.INVOICE and not document.max_sent_at:
            sent_max, note_max = send_invoice_to_max(document)
            if sent_max:
                messages.success(request, note_max)
    return redirect("manage:accrual_detail", pk=pk)


@landlord_required
@owner_permission_required("finance")
@require_POST
def accrual_add_line(request, pk):
    accrual = get_object_or_404(
        Accrual,
        pk=pk,
        contract__premises__building_id__in=request.building_ids,
    )
    description = request.POST.get("description", "").strip()
    amount = _decimal(request.POST.get("amount"))
    kind = request.POST.get("kind", AccrualLine.Kind.RENT)
    if kind not in AccrualLine.Kind.values:
        kind = AccrualLine.Kind.RENT
    if not description:
        messages.error(request, "Укажите описание строки.")
    elif amount is None:
        messages.error(request, "Укажите сумму строки.")
    else:
        AccrualLine.objects.create(
            accrual=accrual,
            kind=kind,
            description=description,
            quantity=Decimal("1"),
            unit="шт.",
            unit_price=amount,
            amount=amount,
        )
        accrual.recalc_totals()
        messages.success(request, "Строка добавлена, итоги пересчитаны.")
    return redirect("manage:accrual_detail", pk=pk)


@landlord_required
@owner_permission_required("finance")
@require_POST
def payment_create(request, pk):
    accrual = get_object_or_404(
        Accrual.objects.filter(
            contract__premises__building_id__in=request.building_ids
        ).select_related("contract"),
        pk=pk,
    )
    amount = _decimal(request.POST.get("amount"))
    if amount is None or amount <= 0:
        messages.error(request, "Укажите сумму оплаты больше нуля.")
        return redirect("manage:accrual_detail", pk=pk)
    Payment.objects.create(
        contract=accrual.contract,
        accrual=accrual,
        paid_on=_parse_date(request.POST.get("paid_on")),
        amount=amount,
        purpose=request.POST.get("purpose", "").strip()
        or f"Оплата начисления за {accrual.period:%m.%Y}",
        created_by=request.user,
    )
    messages.success(request, f"Оплата {amount} ₽ внесена.")
    return redirect("manage:accrual_detail", pk=pk)


@landlord_required
def document_view(request, pk):
    document = get_object_or_404(
        ClosingDocument.objects.filter(
            accrual__contract__premises__building_id__in=request.building_ids
        ).select_related("accrual__contract"),
        pk=pk,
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

@landlord_required
def tenants(request):
    rows = []
    tenants = Tenant.objects.filter(owner=request.owner).select_related("user")
    for tenant in tenants:
        account = getattr(tenant.user, "max_account", None) if tenant.user_id else None
        contracts_count = tenant.contracts.filter(
            premises__building_id__in=request.building_ids
        ).count()
        rows.append(
            {
                "tenant": tenant,
                "account": account,
                "contracts_count": contracts_count,
            }
        )
    return render(request, "manage/tenants.html", {"section": "tenants", "rows": rows})


@landlord_required
@require_GET
def inn_lookup(request):
    """JSON-поиск реквизитов по ИНН для формы арендатора или собственника."""
    scope = request.GET.get("scope", "tenant")
    permission = "organization" if scope == "landlord" else "tenants"
    if scope not in ("tenant", "landlord") or not request.owner_membership.has_permission(
        permission
    ):
        raise PermissionDenied
    kind_hint = request.GET.get("kind", "")
    if kind_hint not in ("", "llc", "ip", "individual"):
        return JsonResponse({"ok": False, "error": "Неизвестный тип арендатора."}, status=400)
    try:
        inn = validate_inn(request.GET.get("inn", ""))
    except DadataLookupError as exc:
        return JsonResponse({"ok": False, "error": str(exc)}, status=400)
    if kind_hint == "individual":
        saved = _saved_tenant_fields(request, inn, kind="individual") if scope == "tenant" else None
        if saved:
            return JsonResponse({"ok": True, **saved})
        return JsonResponse(
            {
                "ok": False,
                "code": "manual_individual",
                "error": (
                    "DaData не ищет обычных физлиц по ИНН. Сохранённой карточки "
                    "с таким ИНН нет — заполните данные вручную."
                ),
            },
            status=400,
        )
    try:
        result = lookup_party_by_inn(inn)
    except DadataLookupError as exc:
        saved = _saved_tenant_fields(request, inn, kind=kind_hint or None) if scope == "tenant" else None
        if saved:
            saved["message"] = (
                f"DaData: {exc} Данные взяты из сохранённой карточки арендатора. "
                "Проверьте их перед сохранением."
            )
            return JsonResponse({"ok": True, **saved})
        return JsonResponse({"ok": False, "error": str(exc)}, status=400)
    return JsonResponse({"ok": True, **result})


def _dadata_scope_allowed(request, scope: str) -> bool:
    permission = DADATA_SCOPE_PERMISSIONS.get(scope)
    return bool(permission and request.owner_membership.has_permission(permission))


@landlord_required
@require_GET
def address_suggest(request):
    scope = request.GET.get("scope", "tenant")
    if not _dadata_scope_allowed(request, scope):
        raise PermissionDenied
    try:
        items = suggest_address(request.GET.get("q", ""))
    except DadataLookupError as exc:
        return JsonResponse({"ok": False, "error": str(exc)}, status=400)
    return JsonResponse({"ok": True, "suggestions": items})


@landlord_required
@require_GET
def party_suggest(request):
    scope = request.GET.get("scope", "tenant")
    if scope not in ("tenant", "landlord") or not _dadata_scope_allowed(request, scope):
        raise PermissionDenied
    try:
        items = suggest_party_by_name(request.GET.get("q", ""))
    except DadataLookupError as exc:
        return JsonResponse({"ok": False, "error": str(exc)}, status=400)
    return JsonResponse({"ok": True, "suggestions": items})


@landlord_required
@require_GET
def bank_lookup(request):
    scope = request.GET.get("scope", "tenant")
    if not _dadata_scope_allowed(request, scope):
        raise PermissionDenied
    try:
        result = lookup_bank_by_bic(request.GET.get("bik", ""))
    except DadataLookupError as exc:
        return JsonResponse({"ok": False, "error": str(exc)}, status=400)
    return JsonResponse({"ok": True, **result})


def _saved_tenant_fields(request, inn, kind=None):
    """Данные арендатора этого собственника для повторного заполнения по ИНН."""
    tenant = (
        Tenant.objects.filter(owner=request.owner, inn=inn)
        .order_by("-pk")
        .first()
    )
    if tenant is None:
        return None
    fields = {
        "kind": kind or tenant.kind,
        "name": tenant.name,
        "short_name": tenant.short_name,
        "inn": tenant.inn,
        "kpp": tenant.kpp,
        "ogrnip": tenant.ogrnip,
        "registry_status": tenant.registry_status,
        "registration_date": (
            tenant.registration_date.isoformat() if tenant.registration_date else ""
        ),
        "director_name": tenant.director_name,
        "director_position": tenant.director_position,
        "okved": tenant.okved,
        "okved_name": tenant.okved_name,
        "tax_system": tenant.tax_system,
        "employee_count": tenant.employee_count,
        "website": tenant.website,
        "passport": tenant.passport,
        "address": tenant.address,
        "phone": tenant.phone,
        "email": tenant.email,
        "bank_name": tenant.bank_name,
        "bik": tenant.bik,
        "corr_account": tenant.corr_account,
        "account": tenant.account,
    }
    return {
        "found": True,
        "inn": inn,
        "fields": fields,
        "status": tenant.registry_status,
        "status_label": tenant.registry_status_label,
        "display_name": tenant.display_name,
        "variants_count": 1,
        "message": (
            "Данные взяты из сохранённой карточки арендатора. "
            "Проверьте их и при необходимости поправьте."
        ),
        "cached": True,
        "stale": False,
        "source": "tenant",
    }


@landlord_required
@owner_permission_required("tenants")
def tenant_create(request):
    form = TenantForm(request.POST or None)
    if request.method == "POST" and form.is_valid():
        tenant = form.save(commit=False)
        tenant.owner = request.owner
        tenant.save()
        messages.success(request, f"Арендатор «{tenant.display_name}» добавлен.")
        return redirect(_safe_next(request, reverse("manage:tenant_detail", args=[tenant.pk])))
    return _render_form(
        request,
        form,
        title="Новый арендатор",
        subtitle="Реквизиты для договора, документов и связи с арендатором",
        section="tenants",
        back_url=reverse("manage:tenants"),
        next_url=_safe_next(request, ""),
        inn_lookup_scope="tenant",
    )


@landlord_required
def tenant_detail(request, pk):
    tenant = get_object_or_404(
        Tenant.objects.filter(owner=request.owner).select_related("user"),
        pk=pk,
    )
    account = getattr(tenant.user, "max_account", None) if tenant.user_id else None
    memberships = list(
        tenant.memberships.select_related("user").order_by(
            "-is_primary", "user__last_name", "user__first_name", "user__username"
        )
    )
    if not memberships and tenant.user_id:
        TenantMembership.objects.get_or_create(
            user=tenant.user,
            defaults={
                "tenant": tenant,
                "role": TenantMembership.Role.DIRECTOR,
                "is_primary": True,
                "phone": tenant.phone,
            },
        )
        memberships = list(
            tenant.memberships.select_related("user").order_by(
                "-is_primary", "user__last_name", "user__first_name", "user__username"
            )
        )
    context = {
        "section": "tenants",
        "tenant": tenant,
        "account": account,
        "has_user": tenant.user_id is not None,
        "has_usable_password": tenant.user.has_usable_password() if tenant.user_id else False,
        "memberships": memberships,
        "contracts": tenant.contracts.filter(
            premises__building_id__in=request.building_ids
        ).select_related("premises__building"),
    }
    return render(request, "manage/tenant_detail.html", context)


@landlord_required
@owner_permission_required("tenants")
def tenant_edit(request, pk):
    tenant = get_object_or_404(Tenant, pk=pk, owner=request.owner)
    form = TenantForm(request.POST or None, instance=tenant)
    if request.method == "POST" and form.is_valid():
        tenant = form.save()
        messages.success(request, "Данные арендатора сохранены.")
        return redirect(
            _safe_next(request, reverse("manage:tenant_detail", args=[tenant.pk]))
        )
    return _render_form(
        request,
        form,
        title=f"Арендатор: {tenant.display_name}",
        section="tenants",
        back_url=reverse("manage:tenant_detail", args=[tenant.pk]),
        next_url=_safe_next(request, ""),
        inn_lookup_scope="tenant",
    )


@landlord_required
@owner_permission_required("tenants")
@require_POST
def tenant_create_account(request, pk):
    tenant = get_object_or_404(Tenant, pk=pk, owner=request.owner)
    if tenant.user_id:
        TenantMembership.objects.get_or_create(
            user=tenant.user,
            defaults={
                "tenant": tenant,
                "role": TenantMembership.Role.DIRECTOR,
                "is_primary": True,
                "phone": tenant.phone,
            },
        )
        messages.warning(request, "У арендатора уже есть учётная запись.")
        return redirect("manage:tenant_detail", pk=pk)

    User = get_user_model()
    base = (tenant.email.split("@")[0] if tenant.email else "") or f"tenant{tenant.pk}"
    base = base[:140]
    username = base
    suffix = 1
    while User.objects.filter(username=username).exists():
        username = f"{base}{suffix}"
        suffix += 1
    password = get_random_string(10)
    user = User.objects.create_user(
        username=username,
        password=password,
        role=User.Role.TENANT,
        email=tenant.email,
        first_name=tenant.name[:150],
    )
    tenant.user = user
    tenant.save(update_fields=["user"])
    TenantMembership.objects.create(
        tenant=tenant,
        user=user,
        role=TenantMembership.Role.DIRECTOR,
        is_primary=True,
        phone=tenant.phone,
    )
    invited = send_invitation_email(
        user,
        password,
        context_label=f"личный кабинет арендатора «{tenant.display_name}»",
        login_url=absolute_url(reverse("login")),
    )
    messages.success(
        request,
        f"Учётная запись создана: логин {username}, пароль {password}. "
        "Пароль показывается один раз — передайте его арендатору.",
    )
    if user.email:
        if invited:
            messages.info(request, f"Приглашение отправлено на {user.email}.")
        else:
            messages.warning(
                request,
                "Письмо с приглашением не отправлено — проверьте настройки почты. "
                "Логин и пароль показаны выше.",
            )
    return redirect("manage:tenant_detail", pk=pk)


@landlord_required
@owner_permission_required("tenants")
@require_POST
def tenant_max_link(request, pk):
    tenant = get_object_or_404(Tenant, pk=pk, owner=request.owner)
    next_value = request.POST.get("next")
    back_url = reverse("manage:tenants")
    if next_value == "detail":
        back_url = reverse("manage:tenant_detail", args=[tenant.pk])
    if not settings.MAX_BOT_USERNAME:
        messages.error(
            request,
            "MAX-бот не настроен: задайте MAX_BOT_USERNAME в окружении.",
        )
        return redirect(back_url)
    link = create_tenant_link(tenant, created_by=request.user)
    return render(request, "manage/max_link.html", {
        "section": "tenants",
        "title": f"Ссылка для {tenant.display_name}",
        "url": link_url(link.token),
        "expires_at": link.expires_at,
        "back_url": back_url,
    })


@landlord_required
@require_POST
def my_max_link(request):
    if not settings.MAX_BOT_USERNAME:
        messages.error(
            request,
            "MAX-бот не настроен: задайте MAX_BOT_USERNAME в окружении.",
        )
        return redirect("manage:tenants")
    link = create_user_link(request.user, created_by=request.user)
    return render(request, "manage/max_link.html", {
        "section": "tenants",
        "title": "Ссылка для вас",
        "url": link_url(link.token),
        "expires_at": link.expires_at,
        "back_url": reverse("manage:tenants"),
    })


# ---------------------------------------------------------------------------
# Арендодатель (реквизиты для документов)
# ---------------------------------------------------------------------------


@landlord_required
@owner_permission_required("organization")
def landlords(request):
    return render(
        request,
        "manage/landlords.html",
        {
            "section": "landlords",
            "landlords": Landlord.objects.filter(pk=request.owner.pk).annotate(
                buildings_count=Count("buildings")
            ),
        },
    )


@landlord_required
@owner_permission_required("organization")
def landlord_edit(request, pk):
    if pk != request.owner.pk:
        raise Http404("Собственник не найден.")
    landlord = request.owner
    form = LandlordForm(request.POST or None, instance=landlord)
    if request.method == "POST" and form.is_valid():
        landlord = form.save()
        messages.success(request, "Реквизиты собственника сохранены.")
        return redirect(_safe_next(request, reverse("manage:landlords")))
    return _render_form(
        request,
        form,
        title=f"Собственник: {landlord.name}",
        section="landlords",
        back_url=reverse("manage:landlords"),
        next_url=_safe_next(request, ""),
        inn_lookup_scope="landlord",
    )


# ---------------------------------------------------------------------------
# Команда собственника
# ---------------------------------------------------------------------------


def _role_permissions_map():
    return {
        role: sorted(permissions)
        for role, permissions in ROLE_DEFAULT_PERMISSIONS.items()
    }


@landlord_required
@owner_role_required
def team(request):
    memberships = list(
        OwnerMembership.objects.filter(owner=request.owner)
        .select_related("user")
        .prefetch_related("buildings")
        .order_by("user__last_name", "user__first_name", "user__username")
    )
    return render(
        request,
        "manage/team.html",
        {"section": "team", "memberships": memberships},
    )


@landlord_required
@owner_role_required
def team_create(request):
    form = TeamCreateForm(request.POST or None, owner=request.owner)
    if request.method == "POST" and form.is_valid():
        user, password = form.save()
        invited = send_invitation_email(
            user,
            password,
            context_label=f"панель собственника «{request.owner.name}»",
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
        return redirect("manage:team")
    return _render_form(
        request,
        form,
        title="Новый сотрудник",
        subtitle="Доступ к панели собственника по логину и паролю",
        section="team",
        back_url=reverse("manage:team"),
        template="manage/team_form.html",
        role_permissions=_role_permissions_map(),
    )


@landlord_required
@owner_role_required
def team_edit(request, pk):
    membership = get_object_or_404(
        OwnerMembership.objects.select_related("user", "owner"),
        pk=pk,
        owner=request.owner,
    )
    form = OwnerMembershipForm(
        request.POST or None, instance=membership, owner=request.owner
    )
    if request.method == "POST" and form.is_valid():
        form.save()
        messages.success(request, "Права и доступные здания сохранены.")
        return redirect("manage:team")
    return _render_form(
        request,
        form,
        title=f"Сотрудник: {membership.user}",
        subtitle="Роль, права и доступные здания",
        section="team",
        back_url=reverse("manage:team"),
        template="manage/team_form.html",
        role_permissions=_role_permissions_map(),
    )


@landlord_required
@owner_role_required
@require_POST
def team_delete(request, pk):
    membership = get_object_or_404(
        OwnerMembership.objects.select_related("user"),
        pk=pk,
        owner=request.owner,
    )
    if membership.user_id == request.user.pk:
        messages.error(request, "Нельзя удалить из команды самого себя.")
        return redirect("manage:team")
    if membership.is_owner:
        other_owners = OwnerMembership.objects.filter(
            owner=request.owner, role=OwnerMembership.Role.OWNER
        ).exclude(pk=membership.pk)
        if not other_owners.exists():
            messages.error(request, "В контуре должен остаться хотя бы один владелец.")
            return redirect("manage:team")
    user = membership.user
    membership.delete()
    user.is_active = False
    user.save(update_fields=["is_active"])
    messages.success(request, f"Сотрудник {user} удалён из команды.")
    return redirect("manage:team")


# ---------------------------------------------------------------------------
# Здания и помещения
# ---------------------------------------------------------------------------


@landlord_required
def buildings(request):
    building_list = list(
        Building.objects.filter(pk__in=request.building_ids)
        .select_related("landlord")
        .annotate(premises_count=Count("premises", distinct=True))
        .order_by("name")
    )
    occupied = (
        Contract.objects.filter(
            status=Contract.Status.ACTIVE,
            premises__building_id__in=request.building_ids,
        )
        .values("premises__building_id")
        .annotate(total=Sum("area"))
    )
    occupied_map = {row["premises__building_id"]: row["total"] for row in occupied}
    for building in building_list:
        area = occupied_map.get(building.pk, ZERO)
        building.occupied_area = area
        building.occupancy = (
            (area / building.share_base_area * 100).quantize(Decimal("0.1"))
            if building.share_base_area
            else ZERO
        )
    return render(
        request,
        "manage/buildings.html",
        {"section": "buildings", "buildings": building_list},
    )


def _area_breakdown(building):
    """Сводка площадей здания по типам помещений."""
    stats = {
        row["area_kind"]: row
        for row in building.premises.values("area_kind").annotate(
            total=Sum("area"), count=Count("id")
        )
    }
    rows = [
        {
            "code": code,
            "label": label,
            "area": stats.get(code, {}).get("total", ZERO),
            "count": stats.get(code, {}).get("count", 0),
        }
        for code, label in Premises.AreaKind.choices
    ]
    represented = sum((row["area"] for row in rows), ZERO)
    return {
        "area_rows": rows,
        "areas_represented": represented,
        "areas_unallocated": building.total_area - represented,
    }


@landlord_required
def building_detail(request, pk):
    building = get_object_or_404(
        Building.objects.select_related("landlord"),
        pk=pk,
        pk__in=request.building_ids,
    )
    premises_list = list(
        building.premises.annotate(meters_count=Count("meters", distinct=True))
        .prefetch_related("meters__service")
        .prefetch_related(
            Prefetch(
                "contracts",
                queryset=Contract.objects.filter(status=Contract.Status.ACTIVE)
                .select_related("tenant"),
                to_attr="active_contracts",
            )
        )
        .order_by("number")
    )
    services = list(
        building.services.select_related("building_meter").order_by("kind", "name")
    )
    building_meters = list(
        BuildingMeter.objects.filter(service__building=building)
        .select_related("service")
        .order_by("service__kind", "service__name")
    )
    contracts = list(
        Contract.objects.filter(premises__building=building)
        .select_related("tenant", "premises")
        .order_by("-starts_on", "number")
    )
    active_contracts = [
        contract for contract in contracts if contract.status == Contract.Status.ACTIVE
    ]
    occupied_area = sum((contract.area for contract in active_contracts), ZERO)
    premises_area = sum((premise.area for premise in premises_list), ZERO)
    occupancy = (
        (occupied_area / building.share_base_area * 100).quantize(Decimal("0.1"))
        if building.share_base_area
        else ZERO
    )
    area_data = _area_breakdown(building)
    context = {
        "section": "buildings",
        "building": building,
        "premises": premises_list,
        "services": services,
        "building_meters": building_meters,
        "contracts": contracts,
        "occupied_area": occupied_area,
        "premises_area": premises_area,
        "free_area": building.share_base_area - occupied_area,
        "occupancy": occupancy,
        "documents_count": building.documents.count(),
        "land_plots_count": building.land_plots.count(),
        **area_data,
    }
    return render(request, "manage/building_detail.html", context)


@landlord_required
@owner_permission_required("properties")
def building_create(request):
    form = BuildingForm(request.POST or None, request.FILES or None)
    if request.method == "POST" and form.is_valid():
        building = form.save(commit=False)
        building.landlord = request.owner
        building.save()
        messages.success(request, f"Здание «{building.name}» добавлено.")
        return redirect(
            _safe_next(request, reverse("manage:building_detail", args=[building.pk]))
        )
    return _render_form(
        request,
        form,
        title="Новое здание",
        subtitle="Общая площадь здания — база для расчёта доли арендаторов",
        section="buildings",
        back_url=reverse("manage:buildings"),
        next_url=_safe_next(request, ""),
    )


@landlord_required
@owner_permission_required("properties")
def building_edit(request, pk):
    building = get_object_or_404(Building, pk=pk, pk__in=request.building_ids)
    form = BuildingForm(
        request.POST or None,
        request.FILES or None,
        instance=building,
    )
    if request.method == "POST" and form.is_valid():
        building = form.save()
        messages.success(request, "Здание сохранено.")
        return redirect(
            _safe_next(request, reverse("manage:building_detail", args=[building.pk]))
        )
    return _render_form(
        request,
        form,
        title=f"Здание: {building.name}",
        section="buildings",
        back_url=reverse("manage:building_detail", args=[building.pk]),
        next_url=_safe_next(request, ""),
    )


@landlord_required
def building_passport(request, pk):
    building = get_object_or_404(
        Building.objects.select_related("landlord"),
        pk=pk,
        pk__in=request.building_ids,
    )
    documents = list(
        BuildingDocument.objects.filter(building=building)
        .select_related("land_plot")
        .order_by("kind", "title", "pk")
    )
    land_plots = list(
        LandPlot.objects.filter(building=building)
        .prefetch_related("documents")
        .order_by("name", "pk")
    )
    area_data = _area_breakdown(building)
    return render(
        request,
        "manage/building_passport.html",
        {
            "section": "buildings",
            "building": building,
            "documents": documents,
            "land_plots": land_plots,
            **area_data,
        },
    )


@landlord_required
@owner_permission_required("properties")
def land_plot_create(request, building_pk):
    building = get_object_or_404(Building, pk=building_pk, pk__in=request.building_ids)
    form = LandPlotForm(request.POST or None)
    if request.method == "POST" and form.is_valid():
        plot = form.save(commit=False)
        plot.building = building
        plot.save()
        messages.success(request, "Земельный участок добавлен.")
        return redirect("manage:building_passport", pk=building.pk)
    return _render_form(
        request,
        form,
        title=f"Новый участок — {building.name}",
        subtitle="Кадастровые данные и площадь земельного участка",
        section="buildings",
        back_url=reverse("manage:building_passport", args=[building.pk]),
    )


@landlord_required
@owner_permission_required("properties")
def land_plot_edit(request, building_pk, pk):
    building = get_object_or_404(Building, pk=building_pk, pk__in=request.building_ids)
    plot = get_object_or_404(LandPlot, pk=pk, building=building)
    form = LandPlotForm(request.POST or None, instance=plot)
    if request.method == "POST" and form.is_valid():
        form.save()
        messages.success(request, "Земельный участок сохранён.")
        return redirect("manage:building_passport", pk=building.pk)
    return _render_form(
        request,
        form,
        title=f"Земельный участок: {plot}",
        subtitle=building.name,
        section="buildings",
        back_url=reverse("manage:building_passport", args=[building.pk]),
    )


@landlord_required
@owner_permission_required("properties")
@require_POST
def land_plot_delete(request, building_pk, pk):
    building = get_object_or_404(Building, pk=building_pk, pk__in=request.building_ids)
    plot = get_object_or_404(LandPlot, pk=pk, building=building)
    plot.delete()
    messages.success(request, "Земельный участок удалён.")
    return redirect("manage:building_passport", pk=building.pk)


@landlord_required
@owner_permission_required("properties")
def building_document_create(request, building_pk):
    building = get_object_or_404(Building, pk=building_pk, pk__in=request.building_ids)
    form = BuildingDocumentForm(
        request.POST or None, request.FILES or None, building=building
    )
    if request.method == "POST" and form.is_valid():
        document = form.save(commit=False)
        document.building = building
        document.save()
        messages.success(request, "Документ объекта добавлен.")
        return redirect("manage:building_passport", pk=building.pk)
    return _render_form(
        request,
        form,
        title=f"Новый документ — {building.name}",
        subtitle="Выписка ЕГРН, договоры ресурсоснабжения, технический план",
        section="buildings",
        back_url=reverse("manage:building_passport", args=[building.pk]),
    )


@landlord_required
@owner_permission_required("properties")
def building_document_edit(request, building_pk, pk):
    building = get_object_or_404(Building, pk=building_pk, pk__in=request.building_ids)
    document = get_object_or_404(BuildingDocument, pk=pk, building=building)
    form = BuildingDocumentForm(
        request.POST or None,
        request.FILES or None,
        instance=document,
        building=building,
    )
    if request.method == "POST" and form.is_valid():
        form.save()
        messages.success(request, "Документ объекта сохранён.")
        return redirect("manage:building_passport", pk=building.pk)
    return _render_form(
        request,
        form,
        title=f"Документ: {document.title}",
        subtitle=building.name,
        section="buildings",
        back_url=reverse("manage:building_passport", args=[building.pk]),
    )


@landlord_required
@owner_permission_required("properties")
@require_POST
def building_document_delete(request, building_pk, pk):
    building = get_object_or_404(Building, pk=building_pk, pk__in=request.building_ids)
    document = get_object_or_404(BuildingDocument, pk=pk, building=building)
    if document.file:
        document.file.delete(save=False)
    document.delete()
    messages.success(request, "Документ объекта удалён.")
    return redirect("manage:building_passport", pk=building.pk)


@landlord_required
def premises(request):
    building_filter = None
    building_id = request.GET.get("building") or ""
    premises_qs = (
        Premises.objects.filter(building_id__in=request.building_ids)
        .select_related("building")
        .annotate(meters_count=Count("meters", distinct=True))
        .prefetch_related(
            Prefetch(
                "contracts",
                queryset=Contract.objects.filter(status=Contract.Status.ACTIVE)
                .select_related("tenant"),
                to_attr="active_contracts",
            )
        )
        .order_by("building__name", "number")
    )
    if building_id.isdigit():
        building_filter = Building.objects.filter(
            pk=int(building_id), pk__in=request.building_ids
        ).first()
        if building_filter is not None:
            premises_qs = premises_qs.filter(building=building_filter)
    context = {
        "section": "premises",
        "premises": list(premises_qs),
        "buildings": request.accessible_buildings.order_by("name"),
        "building_filter": building_filter,
    }
    return render(request, "manage/premises.html", context)


@landlord_required
@owner_permission_required("properties")
def premise_create(request):
    initial = {}
    building_id = request.GET.get("building") or ""
    if building_id.isdigit():
        building = Building.objects.filter(
            pk=int(building_id), pk__in=request.building_ids
        ).first()
        if building is not None:
            initial["building"] = building.pk
    form = PremisesForm(
        request.POST or None,
        request.FILES or None,
        initial=initial,
        buildings=request.accessible_buildings,
    )
    if request.method == "POST" and form.is_valid():
        premise = form.save()
        messages.success(request, f"Помещение {premise.number} добавлено.")
        return redirect(
            _safe_next(
                request,
                reverse("manage:building_detail", args=[premise.building_id]),
            )
        )
    return _render_form(
        request,
        form,
        title="Новое помещение",
        subtitle="Доля помещения считается от общей площади его здания",
        section="premises",
        back_url=reverse("manage:premises"),
        next_url=_safe_next(request, ""),
    )


@landlord_required
@owner_permission_required("properties")
def premise_edit(request, pk):
    premise = get_object_or_404(
        Premises, pk=pk, building_id__in=request.building_ids
    )
    form = PremisesForm(
        request.POST or None,
        request.FILES or None,
        instance=premise,
        buildings=request.accessible_buildings,
    )
    if request.method == "POST" and form.is_valid():
        premise = form.save()
        messages.success(request, "Помещение сохранено.")
        return redirect(
            _safe_next(
                request,
                reverse("manage:building_detail", args=[premise.building_id]),
            )
        )
    return _render_form(
        request,
        form,
        title=f"Помещение {premise.number}",
        section="premises",
        back_url=reverse("manage:building_detail", args=[premise.building_id]),
        next_url=_safe_next(request, ""),
    )


# ---------------------------------------------------------------------------
# Договоры и оборудование
# ---------------------------------------------------------------------------


@landlord_required
def contracts(request):
    building_filter = None
    building_id = request.GET.get("building") or ""
    status_filter = request.GET.get("status") or ""
    if status_filter not in Contract.Status.values:
        status_filter = ""

    contracts_qs = (
        Contract.objects.filter(
            premises__building_id__in=request.building_ids
        )
        .select_related("tenant", "premises__building")
        .order_by("-starts_on", "number")
    )
    if building_id.isdigit():
        building_filter = Building.objects.filter(
            pk=int(building_id), pk__in=request.building_ids
        ).first()
        if building_filter is not None:
            contracts_qs = contracts_qs.filter(premises__building=building_filter)
    if status_filter:
        contracts_qs = contracts_qs.filter(status=status_filter)

    contract_list = list(contracts_qs[:300])
    active_list = [
        contract
        for contract in contract_list
        if contract.status == Contract.Status.ACTIVE
    ]
    context = {
        "section": "contracts",
        "contracts": contract_list,
        "buildings": request.accessible_buildings.order_by("name"),
        "building_filter": building_filter,
        "status_filter": status_filter,
        "statuses": Contract.Status.choices,
        "active_count": len(active_list),
        "active_area": sum((contract.area for contract in active_list), ZERO),
        "active_rent": sum((contract.monthly_rent for contract in active_list), ZERO),
    }
    return render(request, "manage/contracts.html", context)


def _premises_meta(buildings):
    return {
        str(premise.pk): {
            "area": str(premise.area),
            "building_area": str(premise.building.share_base_area),
            "title": str(premise),
        }
        for premise in Premises.objects.filter(
            building__in=buildings,
            area_kind=Premises.AreaKind.RENTABLE,
        )
        .select_related("building")
        .order_by("building__name", "number")
    }


@landlord_required
@owner_permission_required("contracts")
def contract_create(request):
    initial = {}
    tenant_id = request.GET.get("tenant") or ""
    premises_id = request.GET.get("premises") or ""
    if tenant_id.isdigit():
        if Tenant.objects.filter(pk=int(tenant_id), owner=request.owner).exists():
            initial["tenant"] = tenant_id
    if premises_id.isdigit():
        premise = Premises.objects.filter(
            pk=int(premises_id),
            building_id__in=request.building_ids,
            area_kind=Premises.AreaKind.RENTABLE,
        ).first()
        if premise is not None:
            initial["premises"] = premises_id
            initial["area"] = premise.area
    form = ContractForm(
        request.POST or None,
        request.FILES or None,
        initial=initial,
        owner=request.owner,
        buildings=request.accessible_buildings,
    )
    if request.method == "POST" and form.is_valid():
        contract = form.save()
        messages.success(request, f"Договор № {contract.number} создан.")
        return redirect(
            _safe_next(request, reverse("manage:contract_detail", args=[contract.pk]))
        )
    notice_parts = []
    if not Tenant.objects.filter(owner=request.owner).exists():
        notice_parts.append(
            f'<a href="{reverse("manage:tenant_create")}">добавить арендатора</a>'
        )
    if not Premises.objects.filter(
        building_id__in=request.building_ids,
        area_kind=Premises.AreaKind.RENTABLE,
    ).exists():
        notice_parts.append(
            f'<a href="{reverse("manage:premise_create")}">добавить помещение</a>'
        )
    notice = ""
    if notice_parts:
        notice = "Для договора сначала нужно: " + ", ".join(notice_parts) + "."
    return _render_form(
        request,
        form,
        title="Новый договор",
        subtitle="Условия аренды, доля площади и порядок начисления",
        section="contracts",
        back_url=reverse("manage:contracts"),
        next_url=_safe_next(request, ""),
        notice=notice,
        template="manage/contract_form.html",
        premises_meta=_premises_meta(request.accessible_buildings),
    )


@landlord_required
@owner_permission_required("contracts")
def contract_edit(request, pk):
    contract = get_object_or_404(
        Contract.objects.select_related("tenant", "premises__building"),
        pk=pk,
        premises__building_id__in=request.building_ids,
    )
    form = ContractForm(
        request.POST or None,
        request.FILES or None,
        instance=contract,
        owner=request.owner,
        buildings=request.accessible_buildings,
    )
    if request.method == "POST" and form.is_valid():
        contract = form.save()
        messages.success(request, "Договор сохранён.")
        return redirect(
            _safe_next(request, reverse("manage:contract_detail", args=[contract.pk]))
        )
    return _render_form(
        request,
        form,
        title=f"Договор № {contract.number}",
        section="contracts",
        back_url=reverse("manage:contract_detail", args=[contract.pk]),
        next_url=_safe_next(request, ""),
        template="manage/contract_form.html",
        premises_meta=_premises_meta(request.accessible_buildings),
    )


@landlord_required
def contract_detail(request, pk):
    contract = get_object_or_404(
        Contract.objects.select_related(
            "tenant", "premises__building__landlord"
        ),
        pk=pk,
        premises__building_id__in=request.building_ids,
    )
    equipment_items = list(
        contract.equipment_items.select_related("equipment").order_by(
            "equipment__name"
        )
    )
    accruals_list = list(
        contract.accruals.select_related(
            "contract__tenant", "contract__premises__building"
        ).order_by("-period")
    )
    documents = list(
        ClosingDocument.objects.filter(accrual__contract=contract)
        .select_related("accrual")
        .order_by("-doc_date", "-id")
    )
    accrued_total = (
        contract.accruals.aggregate(total=Sum("total_amount"))["total"] or ZERO
    )
    paid_total = (
        contract.payments.aggregate(total=Sum("amount"))["total"] or ZERO
    )
    equipment_monthly = sum(
        (item.monthly_amount for item in equipment_items if item.is_active), ZERO
    )
    context = {
        "section": "contracts",
        "contract": contract,
        "equipment_items": equipment_items,
        "accruals": accruals_list,
        "documents": documents,
        "accrued_total": accrued_total,
        "paid_total": paid_total,
        "debt": accrued_total - paid_total,
        "equipment_monthly": equipment_monthly,
    }
    return render(request, "manage/contract_detail.html", context)


@landlord_required
@owner_permission_required("contracts")
def contract_equipment_create(request, contract_pk):
    contract = get_object_or_404(
        Contract,
        pk=contract_pk,
        premises__building_id__in=request.building_ids,
    )
    instance = ContractEquipment(contract=contract)
    form = ContractEquipmentForm(
        request.POST or None, instance=instance, owner=request.owner
    )
    if request.method == "POST" and form.is_valid():
        form.save()
        messages.success(request, "Оборудование добавлено в договор.")
        return redirect("manage:contract_detail", pk=contract.pk)
    return _render_form(
        request,
        form,
        title=f"Оборудование для договора № {contract.number}",
        subtitle="Сумма попадёт в начисления только за месяцы внутри срока аренды",
        section="contracts",
        back_url=reverse("manage:contract_detail", args=[contract.pk]),
        submit_label="Добавить",
    )


@landlord_required
@owner_permission_required("contracts")
def contract_equipment_edit(request, contract_pk, pk):
    contract = get_object_or_404(
        Contract,
        pk=contract_pk,
        premises__building_id__in=request.building_ids,
    )
    item = get_object_or_404(ContractEquipment, pk=pk, contract=contract)
    form = ContractEquipmentForm(
        request.POST or None, instance=item, owner=request.owner
    )
    if request.method == "POST" and form.is_valid():
        form.save()
        messages.success(request, "Позиция оборудования сохранена.")
        return redirect("manage:contract_detail", pk=contract.pk)
    return _render_form(
        request,
        form,
        title=f"Оборудование: {item.equipment.name}",
        subtitle=f"Договор № {contract.number}",
        section="contracts",
        back_url=reverse("manage:contract_detail", args=[contract.pk]),
        next_url=_safe_next(request, ""),
    )


@landlord_required
@owner_permission_required("contracts")
@require_POST
def contract_equipment_delete(request, contract_pk, pk):
    contract = get_object_or_404(
        Contract,
        pk=contract_pk,
        premises__building_id__in=request.building_ids,
    )
    item = get_object_or_404(ContractEquipment, pk=pk, contract=contract)
    item.delete()
    messages.success(request, "Позиция оборудования удалена из договора.")
    return redirect("manage:contract_detail", pk=contract.pk)


@landlord_required
def equipment(request):
    equipment_list = list(
        Equipment.objects.filter(owner=request.owner, is_archived=False).prefetch_related(
            Prefetch(
                "contract_items",
                queryset=ContractEquipment.objects.filter(
                    is_active=True, contract__status=Contract.Status.ACTIVE
                ).select_related("contract__tenant"),
                to_attr="active_leases",
            )
        ).order_by("name")
    )
    rows = [
        {
            "equipment": item,
            "lease": item.active_leases[0] if item.active_leases else None,
        }
        for item in equipment_list
    ]
    return render(
        request,
        "manage/equipment.html",
        {"section": "equipment", "rows": rows},
    )


@landlord_required
@owner_permission_required("equipment")
@require_POST
def equipment_archive(request, pk):
    item = get_object_or_404(
        Equipment, pk=pk, owner=request.owner, is_archived=False
    )
    if item.is_rented:
        messages.warning(
            request,
            "Нельзя архивировать оборудование в действующей аренде. "
            "Сначала завершите позицию в договоре.",
        )
        return redirect("manage:equipment")
    item.archive()
    messages.success(
        request,
        f"Оборудование «{item.name}» архивировано. "
        "Восстановить можно в админке в разделе «Оборудование».",
    )
    return redirect("manage:equipment")


@landlord_required
@owner_permission_required("equipment")
def equipment_create(request):
    form = EquipmentForm(request.POST or None)
    if request.method == "POST" and form.is_valid():
        item = form.save(commit=False)
        item.owner = request.owner
        item.save()
        messages.success(request, f"Оборудование «{item.name}» добавлено.")
        return redirect(_safe_next(request, reverse("manage:equipment")))
    return _render_form(
        request,
        form,
        title="Новое оборудование",
        subtitle="Ставка из карточки подставляется в новые позиции договоров",
        section="equipment",
        back_url=reverse("manage:equipment"),
        next_url=_safe_next(request, ""),
    )


@landlord_required
@owner_permission_required("equipment")
def equipment_edit(request, pk):
    item = get_object_or_404(Equipment, pk=pk, owner=request.owner)
    form = EquipmentForm(request.POST or None, instance=item)
    if request.method == "POST" and form.is_valid():
        item = form.save()
        messages.success(request, "Карточка оборудования сохранена.")
        return redirect(_safe_next(request, reverse("manage:equipment")))
    return _render_form(
        request,
        form,
        title=f"Оборудование: {item.name}",
        section="equipment",
        back_url=reverse("manage:equipment"),
        next_url=_safe_next(request, ""),
    )


# ---------------------------------------------------------------------------
# Услуги и счётчики
# ---------------------------------------------------------------------------


@landlord_required
def services(request):
    building_filter = None
    building_id = request.GET.get("building") or ""
    services_qs = (
        UtilityService.objects.filter(building_id__in=request.building_ids)
        .select_related("building", "building_meter")
        .order_by("building__name", "kind", "name")
    )
    if building_id.isdigit():
        building_filter = Building.objects.filter(
            pk=int(building_id), pk__in=request.building_ids
        ).first()
        if building_filter is not None:
            services_qs = services_qs.filter(building=building_filter)
    context = {
        "section": "services",
        "services": list(services_qs),
        "buildings": request.accessible_buildings.order_by("name"),
        "building_filter": building_filter,
        "kinds": UtilityService.Kind.choices,
        "allocations": UtilityService.Allocation.choices,
    }
    return render(request, "manage/services.html", context)


@landlord_required
@owner_permission_required("metering")
def service_create(request):
    initial = {}
    building_id = request.GET.get("building") or ""
    if building_id.isdigit():
        building = Building.objects.filter(
            pk=int(building_id), pk__in=request.building_ids
        ).first()
        if building is not None:
            initial["building"] = building.pk
    form = UtilityServiceForm(
        request.POST or None,
        initial=initial,
        buildings=request.accessible_buildings,
    )
    if request.method == "POST" and form.is_valid():
        service = form.save()
        messages.success(request, f"Услуга «{service.name}» добавлена.")
        return redirect(_safe_next(request, reverse("manage:services")))
    return _render_form(
        request,
        form,
        title="Новая услуга",
        subtitle="Способ распределения определяет, как расход попадёт в начисление",
        section="services",
        back_url=reverse("manage:services"),
        next_url=_safe_next(request, ""),
        template="manage/service_form.html",
    )


@landlord_required
@owner_permission_required("metering")
def service_edit(request, pk):
    service = get_object_or_404(
        UtilityService, pk=pk, building_id__in=request.building_ids
    )
    form = UtilityServiceForm(
        request.POST or None,
        instance=service,
        buildings=request.accessible_buildings,
    )
    if request.method == "POST" and form.is_valid():
        form.save()
        messages.success(request, "Услуга сохранена.")
        return redirect(_safe_next(request, reverse("manage:services")))
    return _render_form(
        request,
        form,
        title=f"Услуга: {service.name}",
        subtitle=str(service.building),
        section="services",
        back_url=reverse("manage:services"),
        next_url=_safe_next(request, ""),
        template="manage/service_form.html",
    )


@landlord_required
@owner_permission_required("metering")
def service_tariffs(request, pk):
    service = get_object_or_404(
        UtilityService.objects.select_related("building"),
        pk=pk,
        building_id__in=request.building_ids,
    )
    if service.allocation != UtilityService.Allocation.METER:
        messages.warning(
            request,
            "Для распределения «По площади» тариф не используется: "
            "сумма по зданию делится автоматически по площади сдачи.",
        )
        return redirect("manage:service_edit", pk=service.pk)

    form = UtilityTariffForm(
        request.POST or None,
        initial={"period": timezone.localdate().replace(day=1)},
    )
    if request.method == "POST" and form.is_valid():
        tariff = form.cleaned_data["tariff"]
        period = form.cleaned_data["period"]
        UtilityTariff.objects.update_or_create(
            service=service,
            period=period,
            defaults={"tariff": tariff},
        )
        messages.success(
            request,
            f"Тариф на {period:%m.%Y} сохранён: {tariff} ₽ за {service.unit}.",
        )
        return redirect("manage:service_tariffs", pk=service.pk)
    return render(
        request,
        "manage/service_tariffs.html",
        {
            "section": "services",
            "service": service,
            "tariffs": list(service.tariffs.order_by("-period")),
            "form": form,
        },
    )


@landlord_required
def meters(request):
    meter_list = list(
        Meter.objects.filter(premises__building_id__in=request.building_ids)
        .select_related("premises__building", "service")
        .prefetch_related(
            Prefetch(
                "readings",
                queryset=MeterReading.objects.order_by("-period"),
                to_attr="recent_readings",
            )
        )
        .order_by(
            "premises__building__name",
            "premises__number",
            "service__name",
            "serial_number",
        )
    )
    for meter in meter_list:
        meter.latest_reading = meter.recent_readings[0] if meter.recent_readings else None

    building_meter_list = list(
        BuildingMeter.objects.filter(service__building_id__in=request.building_ids)
        .select_related("service__building")
        .prefetch_related(
            Prefetch(
                "readings",
                queryset=BuildingMeterReading.objects.order_by("-period"),
                to_attr="recent_readings",
            )
        )
        .order_by("service__building__name", "service__name")
    )
    for meter in building_meter_list:
        meter.latest_reading = meter.recent_readings[0] if meter.recent_readings else None

    return render(
        request,
        "manage/meters.html",
        {
            "section": "meters",
            "meters": meter_list,
            "building_meters": building_meter_list,
        },
    )


@landlord_required
@owner_permission_required("metering")
def meter_create(request):
    form = MeterForm(
        request.POST or None, buildings=request.accessible_buildings
    )
    if request.method == "POST" and form.is_valid():
        meter = form.save()
        messages.success(request, f"Счётчик {meter.serial_number} добавлен.")
        return redirect(_safe_next(request, reverse("manage:meters")))
    return _render_form(
        request,
        form,
        title="Новый счётчик",
        subtitle="Индивидуальный счётчик помещения; услуга должна быть «по счётчику»",
        section="meters",
        back_url=reverse("manage:meters"),
        next_url=_safe_next(request, ""),
    )


@landlord_required
@owner_permission_required("metering")
def meter_edit(request, pk):
    meter = get_object_or_404(
        Meter, pk=pk, premises__building_id__in=request.building_ids
    )
    form = MeterForm(
        request.POST or None,
        instance=meter,
        buildings=request.accessible_buildings,
    )
    if request.method == "POST" and form.is_valid():
        form.save()
        messages.success(request, "Счётчик сохранён.")
        return redirect(_safe_next(request, reverse("manage:meters")))
    return _render_form(
        request,
        form,
        title=f"Счётчик {meter.serial_number}",
        subtitle=str(meter.premises),
        section="meters",
        back_url=reverse("manage:meters"),
        next_url=_safe_next(request, ""),
    )


@landlord_required
@owner_permission_required("metering")
def building_meter_create(request):
    initial = {}
    service_id = request.GET.get("service") or ""
    if service_id.isdigit():
        service = UtilityService.objects.filter(
            pk=int(service_id),
            allocation=UtilityService.Allocation.AREA_SHARE,
            building_id__in=request.building_ids,
        ).first()
        if service is not None:
            initial["service"] = service.pk
    form = BuildingMeterForm(
        request.POST or None,
        initial=initial,
        buildings=request.accessible_buildings,
    )
    if request.method == "POST" and form.is_valid():
        meter = form.save()
        messages.success(request, f"Общедомовой счётчик {meter.serial_number} добавлен.")
        return redirect(_safe_next(request, reverse("manage:meters")))
    return _render_form(
        request,
        form,
        title="Новый общедомовой счётчик",
        subtitle="Один счётчик на услугу здания; учитывает расход для услуг «По площади»",
        section="meters",
        back_url=reverse("manage:meters"),
        next_url=_safe_next(request, ""),
    )


@landlord_required
@owner_permission_required("metering")
def building_meter_edit(request, pk):
    meter = get_object_or_404(
        BuildingMeter.objects.filter(
            service__building_id__in=request.building_ids
        ).select_related("service__building"),
        pk=pk,
    )
    form = BuildingMeterForm(
        request.POST or None,
        instance=meter,
        buildings=request.accessible_buildings,
    )
    if request.method == "POST" and form.is_valid():
        form.save()
        messages.success(request, "Общедомовой счётчик сохранён.")
        return redirect(_safe_next(request, reverse("manage:meters")))
    return _render_form(
        request,
        form,
        title=f"Общедомовой счётчик {meter.serial_number}",
        subtitle=str(meter.service),
        section="meters",
        back_url=reverse("manage:meters"),
        next_url=_safe_next(request, ""),
    )


@landlord_required
def building_charges(request):
    period = _period(request)
    services_list = list(
        UtilityService.objects.filter(
            is_active=True,
            allocation=UtilityService.Allocation.AREA_SHARE,
            building_id__in=request.building_ids,
        )
        .select_related("building", "building_meter")
        .order_by("building__name", "kind", "name")
    )
    if request.method == "POST":
        if not request.owner_membership.has_permission("metering"):
            raise PermissionDenied
        saved = 0
        errors = []
        for service in services_list:
            raw = (request.POST.get(f"charge_{service.pk}") or "").strip()
            if not raw:
                continue
            amount = _decimal(raw)
            comment = (request.POST.get(f"comment_{service.pk}") or "").strip()
            if amount is None:
                errors.append(
                    f"{service.building.name}, {service.name}: сумма не число ({raw})"
                )
                continue
            if amount < 0:
                errors.append(
                    f"{service.building.name}, {service.name}: сумма не может быть отрицательной"
                )
                continue
            charge = ServiceCharge.objects.filter(
                service=service, period=period
            ).first()
            if charge is None:
                charge = ServiceCharge(service=service, period=period)
            charge.amount = amount
            charge.comment = comment
            try:
                charge.full_clean(validate_unique=False)
            except ValidationError as exc:
                errors.append(
                    f"{service.building.name}, {service.name}: {exc.messages[0]}"
                )
                continue
            charge.save()
            saved += 1
        for error in errors:
            messages.warning(request, error)
        if saved:
            messages.success(request, f"Сохранено начислений по зданию: {saved}.")
        elif not errors:
            messages.info(request, "Не введено ни одной суммы.")
        return redirect(f"{reverse('manage:building_charges')}?period={period:%Y-%m}")

    charges = {
        charge.service_id: charge
        for charge in ServiceCharge.objects.filter(
            period=period, service__in=services_list
        )
    }
    rows = []
    for service in services_list:
        consumption = building_consumption(service, period)
        rows.append(
            {
                "service": service,
                "charge": charges.get(service.pk),
                "consumption": consumption,
                "has_consumption": consumption is not None,
                "meter": getattr(service, "building_meter", None),
            }
        )
    return render(
        request,
        "manage/building_charges.html",
        {"section": "charges", "period": period, "rows": rows},
    )


# ---------------------------------------------------------------------------
# Массовые операции и финансовые реестры
# ---------------------------------------------------------------------------


@landlord_required
@owner_permission_required("finance")
@require_POST
def accrual_generate(request):
    period = _period(request)
    force = bool(request.POST.get("force"))
    issue = bool(request.POST.get("issue"))
    accruals_list, errors = build_month(
        period, force=force, building_ids=request.building_ids
    )
    documents_count = 0
    emails_sent = 0
    email_errors: list[str] = []
    max_sent = 0
    if issue:
        for accrual in accruals_list:
            accrual.issue()
            documents = build_documents(accrual, force=force)
            documents_count += len(documents)
            try:
                notify_accrual_issued(accrual, documents)
            except Exception:  # noqa: BLE001
                logger.exception(
                    "Не удалось создать уведомление по начислению %s", accrual.pk
                )
            for document in documents:
                if (
                    document.kind == ClosingDocument.Kind.INVOICE
                    and not document.emailed_at
                ):
                    sent, note = send_invoice_email(document)
                    if sent:
                        emails_sent += 1
                    else:
                        email_errors.append(note)
                if (
                    document.kind == ClosingDocument.Kind.INVOICE
                    and not document.max_sent_at
                ):
                    sent_max, _ = send_invoice_to_max(document)
                    max_sent += int(sent_max)
    if accruals_list:
        message = f"За {period:%m.%Y} сформировано начислений: {len(accruals_list)}."
        if issue:
            message += f" Документов сформировано: {documents_count}."
            if emails_sent:
                message += f" Счётов отправлено на email: {emails_sent}."
            if max_sent:
                message += f" Счётов отправлено в MAX: {max_sent}."
        messages.success(request, message)
    elif not errors:
        messages.info(request, f"За {period:%m.%Y} нет действующих договоров для начисления.")
    for error in errors:
        messages.warning(request, error)
    for error in email_errors[:3]:
        messages.warning(request, error)
    return redirect(f"{reverse('manage:accruals')}?period={period:%Y-%m}")


@landlord_required
def payments(request):
    payment_list = list(
        Payment.objects.filter(
            contract__premises__building_id__in=request.building_ids
        ).select_related(
            "contract__tenant", "contract__premises__building", "accrual", "created_by"
        ).order_by("-paid_on", "-id")[:500]
    )
    paid_total = (
        Payment.objects.filter(
            contract__premises__building_id__in=request.building_ids
        ).aggregate(total=Sum("amount"))["total"]
        or ZERO
    )
    accrued_total = (
        Accrual.objects.filter(
            contract__premises__building_id__in=request.building_ids
        ).aggregate(total=Sum("total_amount"))["total"]
        or ZERO
    )
    pending_payment_requests = list(
        PaymentRequest.objects.filter(
            status=PaymentRequest.Status.PENDING,
            contract__premises__building_id__in=request.building_ids,
        )
        .select_related("tenant", "contract", "accrual", "created_by")
        .order_by("reported_on", "pk")
    )
    return render(
        request,
        "manage/payments.html",
        {
            "section": "payments",
            "payments": payment_list,
            "paid_total": paid_total,
            "accrued_total": accrued_total,
            "debt": accrued_total - paid_total,
            "pending_payment_requests": pending_payment_requests,
        },
    )


@landlord_required
@owner_permission_required("finance")
@require_POST
def payment_request_confirm(request, pk):
    try:
        payment_request = confirm_payment_request(pk, request.user)
    except PaymentRequestError as exc:
        messages.error(request, str(exc))
    else:
        notify_payment_confirmed(payment_request)
        messages.success(
            request,
            f"Оплата {payment_request.amount} ₽ подтверждена. "
            f"Дата внесения: {payment_request.reported_on:%d.%m.%Y}.",
        )
    return redirect(_safe_next(request, reverse("manage:payments")))


@landlord_required
@owner_permission_required("finance")
@require_POST
def payment_request_reject(request, pk):
    try:
        payment_request = reject_payment_request(pk, request.user)
    except PaymentRequestError as exc:
        messages.error(request, str(exc))
    else:
        notify_payment_rejected(payment_request)
        messages.success(request, "Заявка на оплату отклонена.")
    return redirect(_safe_next(request, reverse("manage:payments")))


@landlord_required
@owner_permission_required("finance")
def payment_new(request):
    initial = {}
    contract_id = request.GET.get("contract") or ""
    if contract_id.isdigit():
        contract = Contract.objects.filter(
            pk=int(contract_id), premises__building_id__in=request.building_ids
        ).first()
        if contract is not None:
            initial["contract"] = contract.pk
    accrual_id = request.GET.get("accrual") or ""
    if accrual_id.isdigit():
        accrual = Accrual.objects.select_related("contract").filter(
            pk=int(accrual_id),
            contract__premises__building_id__in=request.building_ids,
        ).first()
        if accrual is not None:
            initial["accrual"] = accrual.pk
            initial["contract"] = accrual.contract_id
    form = PaymentForm(
        request.POST or None,
        initial=initial,
        buildings=request.accessible_buildings,
    )
    if request.method == "POST" and form.is_valid():
        payment = form.save(commit=False)
        payment.created_by = request.user
        payment.save()
        messages.success(request, f"Оплата {payment.amount} ₽ внесена.")
        return redirect(_safe_next(request, reverse("manage:payments")))
    accrual_contracts = {
        str(accrual.pk): accrual.contract_id
        for accrual in form.fields["accrual"].queryset
    }
    return _render_form(
        request,
        form,
        title="Новая оплата",
        subtitle="Можно привязать оплату к начислению или оставить только за договором",
        section="payments",
        back_url=reverse("manage:payments"),
        submit_label="Внести оплату",
        template="manage/payment_form.html",
        next_url=_safe_next(request, ""),
        accrual_contracts=accrual_contracts,
    )


def _receivables_data(request):
    building_filter = None
    building_id = request.GET.get("building") or ""
    contracts_qs = (
        Contract.objects.filter(premises__building_id__in=request.building_ids)
        .select_related("tenant", "premises__building")
        .prefetch_related("accruals", "payments")
    )
    if building_id.isdigit():
        building_filter = Building.objects.filter(
            pk=int(building_id), pk__in=request.building_ids
        ).first()
        if building_filter is not None:
            contracts_qs = contracts_qs.filter(premises__building=building_filter)

    as_of_raw = request.GET.get("as_of") or ""
    try:
        as_of = (
            datetime.strptime(as_of_raw, "%Y-%m-%d").date()
            if as_of_raw
            else timezone.localdate()
        )
    except ValueError:
        messages.warning(request, "Дата отчёта указана неверно, показана текущая.")
        as_of = timezone.localdate()

    show = request.GET.get("show") or "debt"
    if show not in ("debt", "all"):
        show = "debt"

    all_rows = contract_receivables(contracts_qs, as_of=as_of)
    summary = receivables_summary(all_rows)
    rows = [row for row in all_rows if row.debt > 0] if show == "debt" else list(all_rows)
    rows.sort(
        key=lambda row: (
            -row.debt,
            -row.overdue,
            row.contract.tenant.name,
            row.contract.number,
        )
    )
    bucket_rows = [
        {"code": code, "label": label, "amount": summary["buckets"][code]}
        for code, label in BUCKETS
    ]
    return {
        "rows": rows,
        "summary": summary,
        "debtor_count": sum(1 for row in all_rows if row.debt > 0),
        "as_of": as_of,
        "building_filter": building_filter,
        "buildings": request.accessible_buildings.order_by("name"),
        "show": show,
        "buckets": BUCKETS,
        "bucket_rows": bucket_rows,
    }


@landlord_required
def receivables(request):
    context = _receivables_data(request)
    context["section"] = "receivables"
    return render(request, "manage/receivables.html", context)


def _csv_decimal(value):
    return f"{value:.2f}".replace(".", ",")


@landlord_required
def receivables_export(request):
    data = _receivables_data(request)
    response = HttpResponse(content_type="text/csv; charset=utf-8")
    response["Content-Disposition"] = (
        f'attachment; filename="receivables-{data["as_of"]:%Y-%m-%d}.csv"'
    )
    response.write("\ufeff")
    writer = csv.writer(response, delimiter=";")
    writer.writerow(
        [
            "Здание",
            "Помещение",
            "Арендатор",
            "Договор",
            "Начислено",
            "Оплачено",
            "Долг",
            "Просрочено",
            "Не просрочено",
            "1-30 дней",
            "31-60 дней",
            "61-90 дней",
            "90+ дней",
            "Ближайший срок",
            "Последняя оплата",
        ]
    )
    for row in data["rows"]:
        contract = row.contract
        writer.writerow(
            [
                contract.premises.building.name,
                contract.premises.number,
                contract.tenant.display_name,
                contract.number,
                _csv_decimal(row.accrued),
                _csv_decimal(row.paid),
                _csv_decimal(row.debt),
                _csv_decimal(row.overdue),
                _csv_decimal(row.buckets["current"]),
                _csv_decimal(row.buckets["days_1_30"]),
                _csv_decimal(row.buckets["days_31_60"]),
                _csv_decimal(row.buckets["days_61_90"]),
                _csv_decimal(row.buckets["days_90_plus"]),
                row.oldest_due.strftime("%d.%m.%Y") if row.oldest_due else "",
                row.last_payment.strftime("%d.%m.%Y") if row.last_payment else "",
            ]
        )
    return response


def _supplier_invoice_scope(request):
    return SupplierInvoice.objects.filter(supplier__owner=request.owner).filter(
        Q(building_id__in=request.building_ids) | Q(building__isnull=True)
    )


def _tax_charge_scope(request):
    return TaxCharge.objects.filter(owner=request.owner).filter(
        Q(building_id__in=request.building_ids) | Q(building__isnull=True)
    )


def _supplier_invoice_for_request(request, pk):
    return get_object_or_404(
        _supplier_invoice_scope(request)
        .select_related("supplier", "building")
        .prefetch_related("payments"),
        pk=pk,
    )


@landlord_required
def payables(request):
    building_filter = None
    building_id = request.GET.get("building") or ""
    invoices_qs = _supplier_invoice_scope(request)
    if building_id.isdigit():
        building_filter = Building.objects.filter(
            pk=int(building_id), pk__in=request.building_ids
        ).first()
        if building_filter is not None:
            invoices_qs = invoices_qs.filter(building=building_filter)
    invoices_all = list(
        invoices_qs.select_related("supplier", "building").prefetch_related("payments")
    )
    invoices_all.sort(
        key=lambda invoice: (
            invoice.due_on is None,
            invoice.due_on or date.max,
            invoice.pk,
        )
    )
    show = request.GET.get("show") or "debt"
    if show not in ("debt", "all"):
        show = "debt"
    invoices = (
        [invoice for invoice in invoices_all if invoice.debt > 0]
        if show == "debt"
        else invoices_all
    )
    total_amount = sum((invoice.amount for invoice in invoices_all), ZERO)
    total_paid = sum((invoice.paid_amount for invoice in invoices_all), ZERO)
    total_debt = sum(
        (invoice.debt for invoice in invoices_all if invoice.debt > 0), ZERO
    )
    total_overdue = sum(
        (invoice.debt for invoice in invoices_all if invoice.is_overdue), ZERO
    )
    return render(
        request,
        "manage/payables.html",
        {
            "section": "payables",
            "invoices": invoices,
            "total_amount": total_amount,
            "total_paid": total_paid,
            "total_debt": total_debt,
            "total_overdue": total_overdue,
            "open_count": sum(1 for invoice in invoices_all if invoice.debt > 0),
            "building_filter": building_filter,
            "buildings": request.accessible_buildings.order_by("name"),
            "show": show,
        },
    )


def _payable_detail_context(invoice, payment_form=None):
    if payment_form is None:
        payment_form = SupplierPaymentForm(
            initial={
                "paid_on": timezone.localdate(),
                "amount": invoice.debt if invoice.debt > 0 else "",
            }
        )
    return {
        "section": "payables",
        "invoice": invoice,
        "payments": list(invoice.payments.select_related("created_by")),
        "payment_form": payment_form,
    }


@landlord_required
def payable_detail(request, pk):
    invoice = _supplier_invoice_for_request(request, pk)
    return render(
        request,
        "manage/payable_detail.html",
        _payable_detail_context(invoice),
    )


@landlord_required
@owner_permission_required("finance")
def payable_create(request):
    form = SupplierInvoiceForm(
        request.POST or None,
        request.FILES or None,
        owner=request.owner,
        buildings=request.accessible_buildings,
    )
    if request.method == "POST" and form.is_valid():
        invoice = form.save()
        messages.success(request, "Счёт поставщика добавлен.")
        return redirect("manage:payable_detail", pk=invoice.pk)
    notice = ""
    if not Supplier.objects.filter(owner=request.owner).exists():
        notice = (
            "Сначала добавьте поставщика: "
            f'<a href="{reverse("manage:supplier_create")}">поставщики</a>.'
        )
    return _render_form(
        request,
        form,
        title="Новый счёт поставщика",
        subtitle="Подтверждающий документ, срок оплаты и сумма кредиторки",
        section="payables",
        back_url=reverse("manage:payables"),
        notice=notice,
    )


@landlord_required
@owner_permission_required("finance")
def payable_edit(request, pk):
    invoice = _supplier_invoice_for_request(request, pk)
    form = SupplierInvoiceForm(
        request.POST or None,
        request.FILES or None,
        instance=invoice,
        owner=request.owner,
        buildings=request.accessible_buildings,
    )
    if request.method == "POST" and form.is_valid():
        form.save()
        messages.success(request, "Счёт поставщика сохранён.")
        return redirect("manage:payable_detail", pk=invoice.pk)
    return _render_form(
        request,
        form,
        title=f"Счёт: {invoice.title}",
        subtitle=invoice.supplier.name,
        section="payables",
        back_url=reverse("manage:payable_detail", args=[invoice.pk]),
    )


@landlord_required
@owner_permission_required("finance")
@require_POST
def payable_delete(request, pk):
    invoice = _supplier_invoice_for_request(request, pk)
    if invoice.file:
        invoice.file.delete(save=False)
    invoice.delete()
    messages.success(request, "Счёт поставщика удалён.")
    return redirect("manage:payables")


@landlord_required
@owner_permission_required("finance")
@require_POST
def payable_payment_create(request, pk):
    invoice = _supplier_invoice_for_request(request, pk)
    form = SupplierPaymentForm(request.POST)
    if form.is_valid():
        payment = form.save(commit=False)
        payment.invoice = invoice
        payment.created_by = request.user
        payment.save()
        messages.success(request, f"Оплата поставщику {payment.amount} ₽ внесена.")
        return redirect("manage:payable_detail", pk=invoice.pk)
    messages.error(request, "Проверьте дату и сумму оплаты.")
    return render(
        request,
        "manage/payable_detail.html",
        _payable_detail_context(invoice, payment_form=form),
    )


@landlord_required
def suppliers(request):
    supplier_list = list(
        Supplier.objects.filter(owner=request.owner)
        .annotate(invoice_count=Count("invoices"))
        .order_by("name", "pk")
    )
    return render(
        request,
        "manage/suppliers.html",
        {"section": "payables", "suppliers": supplier_list},
    )


@landlord_required
@owner_permission_required("finance")
def supplier_create(request):
    form = SupplierForm(request.POST or None)
    if request.method == "POST" and form.is_valid():
        supplier = form.save(commit=False)
        supplier.owner = request.owner
        supplier.save()
        messages.success(request, "Поставщик добавлен.")
        return redirect("manage:suppliers")
    return _render_form(
        request,
        form,
        title="Новый поставщик",
        subtitle="Поставщик ресурсов или услуг собственника",
        section="payables",
        back_url=reverse("manage:suppliers"),
    )


@landlord_required
@owner_permission_required("finance")
def supplier_edit(request, pk):
    supplier = get_object_or_404(Supplier, pk=pk, owner=request.owner)
    form = SupplierForm(request.POST or None, instance=supplier)
    if request.method == "POST" and form.is_valid():
        form.save()
        messages.success(request, "Поставщик сохранён.")
        return redirect("manage:suppliers")
    return _render_form(
        request,
        form,
        title=f"Поставщик: {supplier.name}",
        section="payables",
        back_url=reverse("manage:suppliers"),
    )


@landlord_required
@owner_permission_required("finance")
@require_POST
def supplier_delete(request, pk):
    supplier = get_object_or_404(Supplier, pk=pk, owner=request.owner)
    if supplier.invoices.exists():
        messages.error(request, "Нельзя удалить поставщика, у которого есть счета.")
        return redirect("manage:suppliers")
    supplier.delete()
    messages.success(request, "Поставщик удалён.")
    return redirect("manage:suppliers")


@landlord_required
def taxes(request):
    building_filter = None
    building_id = request.GET.get("building") or ""
    tax_qs = _tax_charge_scope(request)
    if building_id.isdigit():
        building_filter = Building.objects.filter(
            pk=int(building_id), pk__in=request.building_ids
        ).first()
        if building_filter is not None:
            tax_qs = tax_qs.filter(building=building_filter)
    tax_list = list(
        tax_qs.select_related("building", "land_plot").order_by("-period", "-pk")
    )
    total_amount = sum((tax.amount for tax in tax_list), ZERO)
    total_paid = sum((tax.amount for tax in tax_list if tax.is_paid), ZERO)
    total_due = sum((tax.amount for tax in tax_list if not tax.is_paid), ZERO)
    total_overdue = sum(
        (tax.amount for tax in tax_list if tax.is_overdue), ZERO
    )
    return render(
        request,
        "manage/taxes.html",
        {
            "section": "taxes",
            "taxes": tax_list,
            "total_amount": total_amount,
            "total_paid": total_paid,
            "total_due": total_due,
            "total_overdue": total_overdue,
            "building_filter": building_filter,
            "buildings": request.accessible_buildings.order_by("name"),
        },
    )


@landlord_required
@owner_permission_required("finance")
def tax_create(request):
    form = TaxChargeForm(
        request.POST or None,
        request.FILES or None,
        buildings=request.accessible_buildings,
    )
    if request.method == "POST" and form.is_valid():
        tax = form.save(commit=False)
        tax.owner = request.owner
        tax.save()
        messages.success(request, "Налоговое начисление добавлено.")
        return redirect("manage:taxes")
    return _render_form(
        request,
        form,
        title="Новое налоговое начисление",
        subtitle="Сумма вносится вручную из уведомления или расчёта",
        section="taxes",
        back_url=reverse("manage:taxes"),
    )


@landlord_required
@owner_permission_required("finance")
def tax_edit(request, pk):
    tax = get_object_or_404(_tax_charge_scope(request), pk=pk)
    form = TaxChargeForm(
        request.POST or None,
        request.FILES or None,
        instance=tax,
        buildings=request.accessible_buildings,
    )
    if request.method == "POST" and form.is_valid():
        form.save()
        messages.success(request, "Налоговое начисление сохранено.")
        return redirect("manage:taxes")
    return _render_form(
        request,
        form,
        title=f"Налог: {tax.title}",
        section="taxes",
        back_url=reverse("manage:taxes"),
    )


@landlord_required
@owner_permission_required("finance")
@require_POST
def tax_pay(request, pk):
    tax = get_object_or_404(_tax_charge_scope(request), pk=pk)
    if not tax.is_paid:
        tax.paid_on = timezone.localdate()
        tax.save(update_fields=["paid_on"])
        messages.success(request, "Налог отмечен оплаченным.")
    return redirect("manage:taxes")


@landlord_required
@owner_permission_required("finance")
@require_POST
def tax_delete(request, pk):
    tax = get_object_or_404(_tax_charge_scope(request), pk=pk)
    if tax.file:
        tax.file.delete(save=False)
    tax.delete()
    messages.success(request, "Налоговое начисление удалено.")
    return redirect("manage:taxes")


def _report_filters(request):
    building_filter = None
    building_id = request.GET.get("building") or ""
    if building_id.isdigit():
        building_filter = Building.objects.filter(
            pk=int(building_id), pk__in=request.building_ids
        ).first()
    today = timezone.localdate()
    date_from = today.replace(day=1)
    date_to = today
    try:
        if request.GET.get("date_from"):
            date_from = datetime.strptime(
                request.GET["date_from"], "%Y-%m-%d"
            ).date()
        if request.GET.get("date_to"):
            date_to = datetime.strptime(request.GET["date_to"], "%Y-%m-%d").date()
    except ValueError:
        messages.warning(request, "Период указан неверно, показан текущий месяц.")
        date_from = today.replace(day=1)
        date_to = today
    if date_from > date_to:
        date_from, date_to = date_to, date_from
    return {
        "building_filter": building_filter,
        "date_from": date_from,
        "date_to": date_to,
    }


def _report_accruals_qs(request, filters):
    qs = Accrual.objects.filter(
        contract__premises__building_id__in=request.building_ids,
        period__gte=month_start(filters["date_from"]),
        period__lte=filters["date_to"],
    )
    if filters["building_filter"] is not None:
        qs = qs.filter(contract__premises__building=filters["building_filter"])
    return qs


def _report_payments_qs(request, filters):
    qs = Payment.objects.filter(
        contract__premises__building_id__in=request.building_ids,
        paid_on__gte=filters["date_from"],
        paid_on__lte=filters["date_to"],
    )
    if filters["building_filter"] is not None:
        qs = qs.filter(contract__premises__building=filters["building_filter"])
    return qs


def _csv_response(filename, header, rows):
    response = HttpResponse(content_type="text/csv; charset=utf-8")
    response["Content-Disposition"] = f'attachment; filename="{filename}"'
    response.write("\ufeff")
    writer = csv.writer(response, delimiter=";")
    writer.writerow(header)
    writer.writerows(rows)
    return response


@landlord_required
def reports(request):
    filters = _report_filters(request)
    accruals_qs = _report_accruals_qs(request, filters)
    payments_qs = _report_payments_qs(request, filters)
    payables_qs = _supplier_invoice_scope(request).prefetch_related("payments")
    taxes_qs = _tax_charge_scope(request)
    if filters["building_filter"] is not None:
        payables_qs = payables_qs.filter(building=filters["building_filter"])
        taxes_qs = taxes_qs.filter(building=filters["building_filter"])
    payables_list = list(payables_qs)
    taxes_list = list(taxes_qs)
    return render(
        request,
        "manage/reports.html",
        {
            "section": "reports",
            **filters,
            "buildings": request.accessible_buildings.order_by("name"),
            "accruals_count": accruals_qs.count(),
            "accruals_total": accruals_qs.aggregate(total=Sum("total_amount"))["total"]
            or ZERO,
            "payments_count": payments_qs.count(),
            "payments_total": payments_qs.aggregate(total=Sum("amount"))["total"]
            or ZERO,
            "payables_count": len(payables_list),
            "payables_debt": sum(
                (invoice.debt for invoice in payables_list if invoice.debt > 0), ZERO
            ),
            "taxes_count": len(taxes_list),
            "taxes_due": sum(
                (tax.amount for tax in taxes_list if not tax.is_paid), ZERO
            ),
        },
    )


@landlord_required
def report_accruals_csv(request):
    filters = _report_filters(request)
    accruals_qs = _report_accruals_qs(request, filters).select_related(
        "contract__tenant", "contract__premises__building"
    )
    rows = [
        [
            accrual.period.strftime("%m.%Y"),
            accrual.contract.number,
            accrual.contract.tenant.display_name,
            accrual.contract.premises.building.name,
            accrual.contract.premises.number,
            accrual.get_status_display(),
            _csv_decimal(accrual.rent_amount),
            _csv_decimal(accrual.equipment_amount),
            _csv_decimal(accrual.utilities_amount),
            _csv_decimal(accrual.total_amount),
        ]
        for accrual in accruals_qs
    ]
    return _csv_response(
        f"accruals-{filters['date_from']:%Y-%m-%d}-{filters['date_to']:%Y-%m-%d}.csv",
        [
            "Период", "Договор", "Арендатор", "Здание", "Помещение", "Статус",
            "Аренда", "Оборудование", "Коммунальные", "Итого",
        ],
        rows,
    )


@landlord_required
def report_payments_csv(request):
    filters = _report_filters(request)
    payments_qs = _report_payments_qs(request, filters).select_related(
        "contract__tenant", "contract__premises__building", "accrual"
    )
    rows = [
        [
            payment.paid_on.strftime("%d.%m.%Y"),
            payment.contract.number,
            payment.contract.tenant.display_name,
            payment.contract.premises.building.name,
            _csv_decimal(payment.amount),
            payment.accrual.period.strftime("%m.%Y") if payment.accrual_id else "",
            payment.purpose,
        ]
        for payment in payments_qs
    ]
    return _csv_response(
        f"payments-{filters['date_from']:%Y-%m-%d}-{filters['date_to']:%Y-%m-%d}.csv",
        ["Дата", "Договор", "Арендатор", "Здание", "Сумма", "Период начисления", "Назначение"],
        rows,
    )


@landlord_required
def report_payables_csv(request):
    filters = _report_filters(request)
    invoices_qs = _supplier_invoice_scope(request).select_related(
        "supplier", "building"
    ).prefetch_related("payments")
    if filters["building_filter"] is not None:
        invoices_qs = invoices_qs.filter(building=filters["building_filter"])
    rows = [
        [
            invoice.supplier.name,
            invoice.title,
            invoice.number,
            invoice.building.name if invoice.building else "",
            invoice.period.strftime("%m.%Y") if invoice.period else "",
            invoice.due_on.strftime("%d.%m.%Y") if invoice.due_on else "",
            _csv_decimal(invoice.amount),
            _csv_decimal(invoice.paid_amount),
            _csv_decimal(invoice.debt),
            "просрочен" if invoice.is_overdue else ("оплачен" if invoice.debt <= 0 else "к оплате"),
        ]
        for invoice in invoices_qs
    ]
    return _csv_response(
        f"payables-{timezone.localdate():%Y-%m-%d}.csv",
        [
            "Поставщик", "Счёт", "Номер", "Здание", "Период", "Оплатить до",
            "Сумма", "Оплачено", "Долг", "Статус",
        ],
        rows,
    )


@landlord_required
def report_taxes_csv(request):
    filters = _report_filters(request)
    taxes_qs = _tax_charge_scope(request).select_related("building", "land_plot")
    if filters["building_filter"] is not None:
        taxes_qs = taxes_qs.filter(building=filters["building_filter"])
    rows = [
        [
            tax.get_kind_display(),
            tax.title,
            tax.building.name if tax.building else "",
            str(tax.land_plot) if tax.land_plot else "",
            tax.period.strftime("%m.%Y"),
            _csv_decimal(tax.amount),
            tax.due_on.strftime("%d.%m.%Y") if tax.due_on else "",
            tax.paid_on.strftime("%d.%m.%Y") if tax.paid_on else "",
            "просрочен" if tax.is_overdue else ("оплачен" if tax.is_paid else "к уплате"),
        ]
        for tax in taxes_qs
    ]
    return _csv_response(
        f"taxes-{timezone.localdate():%Y-%m-%d}.csv",
        [
            "Вид", "Налог", "Здание", "Участок", "Период", "Сумма",
            "Срок уплаты", "Оплачено", "Статус",
        ],
        rows,
    )


@landlord_required
def documents(request):
    document_list = list(
        ClosingDocument.objects.filter(
            accrual__contract__premises__building_id__in=request.building_ids
        ).select_related(
            "accrual__contract__tenant",
            "accrual__contract__premises__building",
        ).order_by("-doc_date", "-id")[:500]
    )
    return render(
        request,
        "manage/documents.html",
        {
            "section": "documents",
            "documents": document_list,
            "total": sum((document.total_amount for document in document_list), ZERO),
        },
    )


@landlord_required
@owner_permission_required("finance")
@require_POST
def document_send_email(request, pk):
    document = get_object_or_404(
        ClosingDocument.objects.filter(
            accrual__contract__premises__building_id__in=request.building_ids,
            kind=ClosingDocument.Kind.INVOICE,
        ),
        pk=pk,
    )
    sent, note = send_invoice_email(document, force=True)
    if sent:
        messages.success(request, note)
    else:
        messages.warning(request, note)
    return redirect(_safe_next(request, reverse("manage:documents")))


@landlord_required
@owner_permission_required("finance")
@require_POST
def document_send_max(request, pk):
    document = get_object_or_404(
        ClosingDocument.objects.filter(
            accrual__contract__premises__building_id__in=request.building_ids,
            kind=ClosingDocument.Kind.INVOICE,
        ),
        pk=pk,
    )
    sent, note = send_invoice_to_max(document, force=True)
    if sent:
        messages.success(request, note)
    else:
        messages.warning(request, note)
    return redirect(_safe_next(request, reverse("manage:documents")))
