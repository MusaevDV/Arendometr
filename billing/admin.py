from django.contrib import admin, messages

from documents.models import ClosingDocument
from documents.services import build_documents, send_invoice_email
from maxbot.delivery import send_invoice_to_max
from notifications.services import notify_accrual_issued

from .models import (
    Accrual,
    AccrualLine,
    Payment,
    PaymentRequest,
    Supplier,
    SupplierInvoice,
    SupplierPayment,
    TaxCharge,
)
from .services import add_rent_line, build_accrual


class AccrualLineInline(admin.TabularInline):
    model = AccrualLine
    extra = 1
    can_delete = True
    fields = ("kind", "service", "equipment", "description", "quantity", "unit", "unit_price", "amount")
    verbose_name = "строка начисления"
    verbose_name_plural = "строки начисления (суммы пересчитываются из строк)"


class PaymentInline(admin.TabularInline):
    model = Payment
    extra = 0
    fields = ("paid_on", "amount", "purpose", "created_by")
    readonly_fields = ("created_by",)


@admin.register(Accrual)
class AccrualAdmin(admin.ModelAdmin):
    list_display = (
        "contract", "period", "rent_amount", "equipment_amount", "utilities_amount",
        "total_amount", "paid_display", "debt_display", "status",
    )
    list_filter = ("status", "period", "contract__premises__building")
    search_fields = ("contract__number", "contract__tenant__name")
    date_hierarchy = "period"
    autocomplete_fields = ("contract",)
    inlines = [AccrualLineInline, PaymentInline]
    readonly_fields = (
        "area_share", "rent_amount", "equipment_amount", "utilities_amount",
        "total_amount", "issued_at",
    )
    actions = ("recalculate", "issue_accruals", "make_documents", "add_rent")
    fieldsets = (
        (None, {"fields": ("contract", "period", "status", "note")}),
        ("Суммы (рассчитываются из строк начисления)", {"fields": (
            "area_share", "rent_amount", "equipment_amount", "utilities_amount", "total_amount",
        )}),
        ("Выставление", {"fields": ("issued_at",)}),
    )

    def save_related(self, request, form, formsets, change):
        super().save_related(request, form, formsets, change)
        accrual = form.instance
        # Новое начисление без строк заполняем арендой по договору — иначе были нули.
        if not change and not accrual.lines.exists() and accrual.contract.monthly_rent:
            add_rent_line(accrual)
            self.message_user(
                request,
                "Строка аренды добавлена автоматически по договору.",
                level=messages.INFO,
            )
        # Итоги всегда пересчитываются из сохранённых строк.
        accrual.recalc_totals()

    @admin.action(description="Добавить строку аренды по договору")
    def add_rent(self, request, queryset):
        added = 0
        for accrual in queryset.select_related("contract__premises"):
            if accrual.lines.filter(kind=AccrualLine.Kind.RENT).exists():
                continue
            add_rent_line(accrual)
            accrual.recalc_totals()
            added += 1
        self.message_user(
            request,
            f"Строка аренды добавлена в {added} начислений.",
            level=messages.SUCCESS,
        )

    @admin.display(description="Оплачено, ₽")
    def paid_display(self, obj):
        return obj.paid_amount

    @admin.display(description="Долг, ₽")
    def debt_display(self, obj):
        return obj.debt

    @admin.action(description="Пересчитать начисления")
    def recalculate(self, request, queryset):
        for accrual in queryset:
            build_accrual(accrual.contract, accrual.period, force=True)
        self.message_user(request, f"Пересчитано: {queryset.count()}.", level=messages.SUCCESS)

    @admin.action(description="Выставить и сформировать закрывающие документы")
    def issue_accruals(self, request, queryset):
        documents = 0
        emails_sent = 0
        max_sent = 0
        for accrual in queryset.select_related("contract__tenant", "contract__premises__building"):
            accrual.issue()
            accrual_documents = build_documents(accrual)
            documents += len(accrual_documents)
            notify_accrual_issued(accrual, accrual_documents)
            for document in accrual_documents:
                if (
                    document.kind == ClosingDocument.Kind.INVOICE
                    and not document.emailed_at
                ):
                    sent, _ = send_invoice_email(document)
                    emails_sent += int(sent)
                if (
                    document.kind == ClosingDocument.Kind.INVOICE
                    and not document.max_sent_at
                ):
                    sent_max, _ = send_invoice_to_max(document)
                    max_sent += int(sent_max)
        self.message_user(
            request,
            f"Выставлено: {queryset.count()}, документов сформировано: {documents}, "
            f"счётов отправлено на email: {emails_sent}, в MAX: {max_sent}.",
            level=messages.SUCCESS,
        )

    @admin.action(description="Перегенерировать закрывающие документы")
    def make_documents(self, request, queryset):
        documents = 0
        for accrual in queryset.select_related("contract__tenant", "contract__premises__building"):
            accrual_documents = build_documents(accrual, force=True)
            documents += len(accrual_documents)
            notify_accrual_issued(accrual, accrual_documents)
        self.message_user(
            request, f"Сформировано документов: {documents}.", level=messages.SUCCESS
        )


@admin.register(Payment)
class PaymentAdmin(admin.ModelAdmin):
    list_display = ("contract", "paid_on", "amount", "accrual", "purpose")
    list_filter = ("paid_on", "contract__premises__building")
    search_fields = ("contract__number", "contract__tenant__name", "purpose")
    autocomplete_fields = ("contract", "accrual")
    date_hierarchy = "paid_on"


@admin.register(PaymentRequest)
class PaymentRequestAdmin(admin.ModelAdmin):
    list_display = (
        "contract", "tenant", "amount", "reported_on", "status", "created_by", "payment",
    )
    list_filter = ("status", "reported_on")
    search_fields = ("contract__number", "tenant__name", "comment")
    date_hierarchy = "reported_on"


class SupplierPaymentInline(admin.TabularInline):
    model = SupplierPayment
    extra = 0
    fields = ("paid_on", "amount", "note", "created_by")
    readonly_fields = ("created_by",)


@admin.register(Supplier)
class SupplierAdmin(admin.ModelAdmin):
    list_display = ("name", "owner", "inn", "phone", "email")
    list_filter = ("owner",)
    search_fields = ("name", "inn", "email")
    autocomplete_fields = ("owner",)


@admin.register(SupplierInvoice)
class SupplierInvoiceAdmin(admin.ModelAdmin):
    list_display = ("supplier", "title", "building", "period", "due_on", "amount")
    list_filter = ("supplier__owner", "building")
    search_fields = ("supplier__name", "title", "number")
    autocomplete_fields = ("supplier", "building")
    inlines = [SupplierPaymentInline]
    fields = (
        "supplier", "building", "title", "number", "period", "issued_on",
        "due_on", "amount", "file", "note",
    )


@admin.register(TaxCharge)
class TaxChargeAdmin(admin.ModelAdmin):
    list_display = (
        "title", "owner", "kind", "building", "land_plot", "period",
        "amount", "due_on", "paid_on",
    )
    list_filter = ("owner", "kind", "building")
    search_fields = ("title", "note")
    autocomplete_fields = ("owner", "building", "land_plot")
    fields = (
        "owner", "kind", "title", "building", "land_plot",
        "period", "amount", "due_on", "paid_on", "file", "note",
    )
