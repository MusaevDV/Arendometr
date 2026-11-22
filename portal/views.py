from functools import wraps
from decimal import Decimal

from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.db.models import Sum
from django.http import FileResponse, Http404
from django.shortcuts import get_object_or_404, redirect, render
from django.utils import timezone
from django.views.decorators.http import require_POST

from billing.models import Accrual, Payment
from contracts.models import Contract
from documents.models import ClosingDocument
from metering.models import Meter

from .forms import MeterReadingForm
from maxbot.services import create_tenant_link, link_url

def _tenant(request):
    return getattr(request.user, "tenant", None)


def tenant_required(view):
    """Доступ только арендатору; арендодателя отправляем в админку."""

    @wraps(view)
    @login_required
    def wrapper(request, *args, **kwargs):
        tenant = _tenant(request)
        if tenant is None:
            messages.info(request, "Личный кабинет доступен арендаторам. Арендодателю — панель управления.")
            return redirect("manage:dashboard")
        return view(request, *args, **kwargs)

    return wrapper


def _contracts_for(request):
    return (
        Contract.objects.filter(tenant=_tenant(request))
        .select_related("premises", "premises__building")
        .order_by("-starts_on")
    )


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

    contracts = _contracts_for(request)
    accruals = (
        Accrual.objects.filter(contract__tenant=tenant)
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
        "accruals": accruals,
        "accrued": accrued,
        "paid": paid,
        "debt": accrued - paid,
        "documents_count": documents_count,
    }
    return render(request, "portal/dashboard.html", context)


@tenant_required
def contract_list(request):
    return render(request, "portal/contracts.html", {"contracts": _contracts_for(request)})


@tenant_required
def contract_detail(request, pk):
    contract = get_object_or_404(_contracts_for(request), pk=pk)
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
    accruals = (
        Accrual.objects.filter(contract__tenant=_tenant(request))
        .select_related("contract", "contract__premises")
        .prefetch_related("lines")
        .order_by("-period")
    )
    return render(request, "portal/accruals.html", {"accruals": accruals})


@tenant_required
def accrual_detail(request, pk):
    accrual = get_object_or_404(
        Accrual.objects.filter(contract__tenant=_tenant(request))
        .select_related("contract", "contract__premises", "contract__premises__building")
        .prefetch_related("lines", "payments"),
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
    if not document.file:
        raise Http404("Файл документа не сформирован.")
    return FileResponse(
        document.file.open("rb"),
        content_type="text/html; charset=utf-8",
        as_attachment=False,
        filename=document.filename,
    )


@tenant_required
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

    Payment.objects.create(
        contract=accrual.contract,
        accrual=accrual,
        paid_on=timezone.localdate(),
        amount=amount,
        purpose="Оплата по договору (сообщено арендатором)",
        created_by=request.user,
    )
    messages.success(request, "Информация об оплате передана арендодателю.")
    return redirect("portal:accrual_detail", pk=accrual.pk)

@tenant_required
def max_link(request):
    tenant = _tenant(request)
    link = None
    if request.method == "POST":
        link = create_tenant_link(tenant, created_by=request.user)

    linked = bool(tenant.user_id and getattr(tenant.user, "max_account", None))
    context = {"tenant": tenant, "linked": linked}
    if link is not None:
        context["url"] = link_url(link.token)
        context["expires_at"] = link.expires_at
    return render(request, "portal/max_link.html", context)