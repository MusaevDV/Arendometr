"""Интерфейс арендодателя: дашборд, показания, начисления."""

from datetime import date, datetime
from decimal import Decimal, InvalidOperation
from functools import wraps

from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.core.exceptions import PermissionDenied
from django.db.models import Sum
from django.http import FileResponse, Http404
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.utils import timezone
from django.views.decorators.http import require_POST

from billing.models import Accrual, AccrualLine, Payment
from billing.services import build_accrual, month_start
from buildings.models import Building
from contracts.models import Contract, Tenant
from documents.models import ClosingDocument
from documents.services import build_documents
from maxbot.services import create_tenant_link, create_user_link, link_url
from metering.models import (
    BuildingMeter,
    BuildingMeterReading,
    Meter,
    MeterReading,
)

MONEY = Decimal("0.01")
ZERO = Decimal("0")


def landlord_required(view):
    """Доступ только арендодателю (или суперпользователю)."""

    @wraps(view)
    @login_required
    def wrapper(request, *args, **kwargs):
        user = request.user
        if not (user.is_superuser or user.role == "landlord"):
            if getattr(user, "tenant", None) is not None:
                return redirect("portal:dashboard")
            raise PermissionDenied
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
    buildings = Building.objects.all()
    total_area = buildings.aggregate(total=Sum("total_area"))["total"] or ZERO
    contracts = list(
        Contract.objects.filter(status=Contract.Status.ACTIVE).select_related(
            "tenant", "premises", "premises__building"
        )
    )
    occupied_area = sum((contract.area for contract in contracts), ZERO)
    occupancy = (
        (occupied_area / total_area * 100).quantize(Decimal("0.1")) if total_area else ZERO
    )

    month_accrued = Accrual.objects.filter(period=month).aggregate(
        total=Sum("total_amount")
    )["total"] or ZERO
    total_accrued = Accrual.objects.aggregate(total=Sum("total_amount"))["total"] or ZERO
    total_paid = Payment.objects.aggregate(total=Sum("amount"))["total"] or ZERO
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
        Meter.objects.filter(is_active=True)
        .select_related("premises__building", "service")
        .order_by("premises__building__name", "premises__number", "service__name")
    )
    building_meters = list(
        BuildingMeter.objects.filter(is_active=True)
        .select_related("service__building")
        .order_by("service__building__name", "service__name")
    )
    if kind != "all":
        individual = [meter for meter in individual if meter.service.kind == kind]
        building_meters = [meter for meter in building_meters if meter.service.kind == kind]

    if request.method == "POST":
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

    context = {
        "section": "readings",
        "period": period,
        "kind": kind,
        "individual_rows": individual_rows,
        "building_rows": building_rows,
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
        Accrual.objects.select_related("contract__tenant", "contract__premises__building")
        .order_by("-period", "contract__number")
    )
    if period:
        queryset = queryset.filter(period=period)
    accrual_list = list(queryset[:300])

    context = {
        "section": "accruals",
        "accruals": accrual_list,
        "period": period,
        "total": sum((item.total_amount for item in accrual_list), ZERO),
        "debt": sum((item.debt for item in accrual_list), ZERO),
    }
    return render(request, "manage/accruals.html", context)


@landlord_required
def accrual_create(request):
    contracts = list(
        Contract.objects.filter(status=Contract.Status.ACTIVE)
        .select_related("tenant", "premises", "premises__building")
        .order_by("number")
    )
    period = _period(request)
    selected_contract = request.GET.get("contract") or ""

    if request.method == "POST":
        contract = get_object_or_404(Contract, pk=request.POST.get("contract"))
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
        Accrual.objects.select_related(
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
@require_POST
def accrual_recalc(request, pk):
    accrual = get_object_or_404(Accrual, pk=pk)
    try:
        build_accrual(accrual.contract, accrual.period, force=True)
    except ValueError as exc:
        messages.error(request, str(exc))
    else:
        messages.success(request, "Начисление пересчитано по договору и показаниям.")
    return redirect("manage:accrual_detail", pk=pk)


@landlord_required
@require_POST
def accrual_issue(request, pk):
    accrual = get_object_or_404(Accrual, pk=pk)
    accrual.issue()
    documents = build_documents(accrual)
    if documents:
        messages.success(
            request, f"Начисление выставлено, документов сформировано: {len(documents)}."
        )
    else:
        messages.success(
            request,
            "Начисление выставлено. Для арендатора-физлица документы не формируются.",
        )
    return redirect("manage:accrual_detail", pk=pk)


@landlord_required
@require_POST
def accrual_add_line(request, pk):
    accrual = get_object_or_404(Accrual, pk=pk)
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
@require_POST
def payment_create(request, pk):
    accrual = get_object_or_404(Accrual.objects.select_related("contract"), pk=pk)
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
        ClosingDocument.objects.select_related("accrual__contract"), pk=pk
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
    tenants = Tenant.objects.select_related("user").prefetch_related("contracts")
    for tenant in tenants:
        account = getattr(tenant.user, "max_account", None) if tenant.user_id else None
        rows.append({"tenant": tenant, "account": account})
    return render(request, "manage/tenants.html", {"section": "tenants", "rows": rows})


@landlord_required
@require_POST
def tenant_max_link(request, pk):
    tenant = get_object_or_404(Tenant, pk=pk)
    link = create_tenant_link(tenant, created_by=request.user)
    return render(request, "manage/max_link.html", {
        "section": "tenants",
        "title": f"Ссылка для {tenant.display_name}",
        "url": link_url(link.token),
        "expires_at": link.expires_at,
        "back_url": reverse("manage:tenants"),
    })


@landlord_required
@require_POST
def my_max_link(request):
    link = create_user_link(request.user, created_by=request.user)
    return render(request, "manage/max_link.html", {
        "section": "tenants",
        "title": "Ссылка для вас",
        "url": link_url(link.token),
        "expires_at": link.expires_at,
        "back_url": reverse("manage:tenants"),
    })