"""Формирование закрывающих документов и отправка счёта на email.

Счёт на оплату формируется для всех арендаторов; УПД — только для ИП и
юрлиц (свойство Tenant.needs_closing_documents).
"""

import base64
import logging
import mimetypes
from datetime import timedelta
from decimal import Decimal

from django.conf import settings
from django.core.exceptions import ValidationError
from django.core.files.base import ContentFile
from django.core.mail import EmailMessage
from django.core.validators import validate_email
from django.template.loader import render_to_string
from django.urls import reverse
from django.utils import timezone

from notifications.services import absolute_url, tenant_users

from .models import ClosingDocument

VAT_RATE = Decimal(str(getattr(settings, "VAT_RATE", 20)))
logger = logging.getLogger(__name__)


def _money(value) -> str:
    return f"{value:,.2f}".replace(",", " ").replace(".", ",")


def _file_data_uri(file_field) -> str:
    """Встроить файл в HTML, чтобы счёт с факсимиле открывался и в письме."""
    if not file_field:
        return ""
    try:
        file_field.open("rb")
        content = file_field.read()
        file_field.close()
    except Exception:  # noqa: BLE001 - отсутствие файла не должно ломать счёт
        logger.exception("Не удалось прочитать факсимиле %s", file_field.name)
        return ""
    if not content:
        return ""
    mime = mimetypes.guess_type(file_field.name or "")[0] or "image/png"
    return f"data:{mime};base64,{base64.b64encode(content).decode('ascii')}"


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
        "signature_data_uri": _file_data_uri(landlord.signature_image) if landlord else "",
        "stamp_data_uri": _file_data_uri(landlord.stamp_image) if landlord else "",
    }
    template = (
        "documents/upd.html"
        if document.kind == ClosingDocument.Kind.UPD
        else "documents/invoice.html"
    )
    return render_to_string(template, context)


def render_document_pdf(document: ClosingDocument, html: str | None = None) -> bytes:
    """PDF из того же HTML-шаблона с встроенными подписью и печатью."""
    from weasyprint import HTML

    return HTML(string=html if html is not None else render_document(document)).write_pdf()


def build_documents(accrual, *, force: bool = False) -> list[ClosingDocument]:
    """Создать счёт; УПД — только для ИП и юрлиц."""
    contract = accrual.contract
    kinds = [ClosingDocument.Kind.INVOICE]
    if contract.needs_closing_documents:
        kinds.insert(0, ClosingDocument.Kind.UPD)

    documents: list[ClosingDocument] = []
    for kind in kinds:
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
        if created or force or not document.file or not document.pdf_file:
            document.number = _number_for(kind, accrual)
            document.total_amount = total
            document.vat_amount = vat
            html = render_document(document)
            filename = f"{document.number}.html"
            document.file.save(filename, ContentFile(html.encode("utf-8")), save=False)
            document.save()
            try:
                pdf = render_document_pdf(document, html)
            except Exception:  # noqa: BLE001 - HTML остаётся, письмо не уйдёт без PDF
                logger.exception("Не удалось сформировать PDF документа %s", document.pk)
            else:
                document.pdf_file.save(
                    f"{document.number}.pdf", ContentFile(pdf), save=True
                )
        documents.append(document)
    return documents


def invoice_recipients(tenant) -> list[str]:
    """Email арендатора и активных пользователей его команды."""
    candidates = [tenant.email]
    candidates.extend(user.email for user in tenant_users(tenant))
    result: list[str] = []
    seen: set[str] = set()
    for raw in candidates:
        email = (raw or "").strip()
        if not email:
            continue
        try:
            validate_email(email)
        except ValidationError:
            continue
        key = email.lower()
        if key not in seen:
            seen.add(key)
            result.append(email)
    return result


def invoice_email_text(document: ClosingDocument) -> tuple[str, str]:
    """Тема и текст письма с построчной расшифровкой начисления."""
    accrual = document.accrual
    contract = accrual.contract
    lines = list(accrual.lines.select_related("service").order_by("pk"))
    subject = f"Счёт на оплату № {document.number} за {accrual.period:%m.%Y}"
    line_text = "\n".join(
        f"  — {line.description}: {_money(line.amount)} ₽" for line in lines
    )
    body = "\n".join(
        [
            "Здравствуйте!",
            "",
            f"Направляем счёт на оплату № {document.number} "
            f"от {document.doc_date:%d.%m.%Y} за {accrual.period:%m.%Y}.",
            f"Договор № {contract.number}.",
            "",
            "Расшифровка начисления:",
            line_text or "  (строки не указаны)",
            "",
            f"Итого к оплате: {_money(accrual.total_amount)} ₽.",
            f"Срок оплаты: {accrual.due_date:%d.%m.%Y}.",
            "",
            "Счёт во вложении (PDF). Он также доступен в личном кабинете:",
            absolute_url(reverse("portal:document_view", args=[document.pk])),
        ]
    )
    return subject, body


def send_invoice_email(document: ClosingDocument, *, force: bool = False) -> tuple[bool, str]:
    """Отправить счёт на email получателям арендатора.

    Повторная автоматическая отправка не выполняется, если счёт уже был
    отправлен. Ручная отправка передаёт force=True.
    """
    if document.kind != ClosingDocument.Kind.INVOICE:
        return False, "На email отправляется только счёт на оплату."
    if document.emailed_at and not force:
        return False, "Счёт уже отправлялся на email."
    if not document.pdf_file:
        return False, "PDF счёта не сформирован — перегенерируйте документы."
    recipients = invoice_recipients(document.accrual.contract.tenant)
    if not recipients:
        return (
            False,
            "У арендатора не указан email: добавьте email в карточке арендатора "
            "или в профиле пользователя.",
        )
    try:
        document.pdf_file.open("rb")
        content = document.pdf_file.read()
        document.pdf_file.close()
    except Exception:  # noqa: BLE001
        logger.exception("Не удалось прочитать файл счёта %s", document.pk)
        return False, "Не удалось прочитать файл счёта."

    subject, body = invoice_email_text(document)
    filename = f"{document.number.replace('/', '_')}.pdf"
    sent_to: list[str] = []
    failed: list[str] = []
    for recipient in recipients:
        try:
            message = EmailMessage(
                subject,
                body,
                settings.DEFAULT_FROM_EMAIL,
                [recipient],
            )
            message.attach(filename, content, "application/pdf")
            message.send(fail_silently=False)
        except Exception:  # noqa: BLE001 -_email failure returns status
            logger.exception("Не удалось отправить счёт %s на %s", document.number, recipient)
            failed.append(recipient)
        else:
            sent_to.append(recipient)
    if not sent_to:
        return False, "Не удалось отправить счёт на email — проверьте настройки почты."
    document.emailed_at = timezone.now()
    document.emailed_to = ", ".join(sent_to)[:500]
    document.save(update_fields=["emailed_at", "emailed_to"])
    message = f"Счёт отправлен на email: {', '.join(sent_to)}."
    if failed:
        message += f" Не удалось: {', '.join(failed)}."
    return True, message
