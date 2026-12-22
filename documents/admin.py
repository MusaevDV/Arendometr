import logging

from django.contrib import admin, messages
from django.core.files.base import ContentFile
from django.utils.html import format_html

from .models import ClosingDocument
from .services import render_document, render_document_pdf

logger = logging.getLogger(__name__)


@admin.register(ClosingDocument)
class ClosingDocumentAdmin(admin.ModelAdmin):
    list_display = (
        "number", "kind", "accrual", "doc_date", "total_amount", "vat_amount",
        "emailed_at", "max_sent_at", "file_link", "pdf_link",
    )
    list_filter = ("kind", "doc_date")
    search_fields = ("number", "accrual__contract__number", "accrual__contract__tenant__name")
    date_hierarchy = "doc_date"
    readonly_fields = ("created_at", "file_link")
    actions = ("regenerate",)

    @admin.display(description="Файл")
    def file_link(self, obj):
        if obj.file:
            return format_html('<a href="{}" target="_blank">Открыть</a>', obj.file.url)
        return "—"

    @admin.display(description="PDF")
    def pdf_link(self, obj):
        if obj.pdf_file:
            return format_html('<a href="{}" target="_blank">PDF</a>', obj.pdf_file.url)
        return "—"

    @admin.action(description="Перегенерировать документы")
    def regenerate(self, request, queryset):
        for document in queryset.select_related(
            "accrual__contract__tenant", "accrual__contract__premises__building__landlord"
        ):
            html = render_document(document)
            document.file.save(f"{document.number}.html", ContentFile(html.encode("utf-8")), save=True)
            try:
                pdf = render_document_pdf(document, html)
            except Exception:  # noqa: BLE001
                logger.exception("Не удалось перегенерировать PDF %s", document.pk)
            else:
                document.pdf_file.save(
                    f"{document.number}.pdf", ContentFile(pdf), save=True
                )
        self.message_user(request, f"Перегенерировано: {queryset.count()}.", level=messages.SUCCESS)
