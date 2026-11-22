"""Формирование закрывающих документов.

Документы создаются только для ИП и юрлиц. Физлицу ничего не формируется —
на уровне модели это свойство Tenant.needs_closing_documents.
"""

from datetime import timedelta
from decimal import Decimal

from django.conf import settings
from django.core.files.base import ContentFile
from django.template.loader import render_to_string
from django.utils import timezone

from .models import ClosingDocument

VAT_RATE = Decimal(str(getattr(settings, "VAT_RATE", 20)))


def vat_from_total(total: Decimal) -> Decimal:
    """НДС, «в том числе», из суммы с НДС."""
    rate = VAT_RATE / (100 + VAT_RATE)
    return (total * rate).quantize(Decimal("0.01"))


def _number_for(kind: str, accrual) -> str:
    prefix = "УПД" if kind == ClosingDocument.Kind.UPD else "СЧ"
    return f"{prefix}-{accrual.period:%Y%m}-{accrual.contract.number}"


def period_last_day(period):
    """Последний день месяца начисления."""
    if period.month == 12:
        return period.replace(year=period.year + 1, month=1, day=1) - timedelta(days=1)
    return period.replace(month=period.month + 1, day=1) - timedelta(days=1)


def render_document(document: ClosingDocument) -> str:
    accrual = document.accrual
    contract = accrual.contract
    landlord = contract.premises.building.landlord
    vat_rate = VAT_RATE if (landlord and landlord.is_vat_payer) else Decimal("0")
    vat_amount = vat_from_total(document.total_amount) if vat_rate else Decimal("0.00")
    context = {
        "document": document,
        "accrual": accrual,
        "contract": contract,
        "tenant": contract.tenant,
        "landlord": landlord,
        "lines": accrual.lines.select_related("service"),
        "vat_rate": vat_rate,
        "vat_amount": vat_amount,
        "today": timezone.localdate(),
    }
    template = (
        "documents/upd.html"
        if document.kind == ClosingDocument.Kind.UPD
        else "documents/invoice.html"
    )
    return render_to_string(template, context)


def build_documents(accrual, *, force: bool = False) -> list[ClosingDocument]:
    """Создать УПД и счёт для начисления. Для физлица возвращает пустой список."""
    contract = accrual.contract
    if not contract.needs_closing_documents:
        return []

    documents: list[ClosingDocument] = []
    for kind in (ClosingDocument.Kind.UPD, ClosingDocument.Kind.INVOICE):
        total = accrual.total_amount
        landlord = contract.premises.building.landlord
        vat = vat_from_total(total) if (landlord and landlord.is_vat_payer) else Decimal("0")
        document, created = ClosingDocument.objects.get_or_create(
            accrual=accrual,
            kind=kind,
            defaults={
                "number": _number_for(kind, accrual),
                "doc_date": period_last_day(accrual.period),
                "total_amount": total,
                "vat_amount": vat,
            },
        )
        if created or force or not document.file:
            document.number = _number_for(kind, accrual)
            document.total_amount = total
            document.vat_amount = vat
            html = render_document(document)
            filename = f"{document.number}.html"
            document.file.save(filename, ContentFile(html.encode("utf-8")), save=False)
            document.save()
        documents.append(document)
    return documents
