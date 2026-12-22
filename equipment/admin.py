from django.contrib import admin, messages

from .models import ContractEquipment, Equipment


@admin.register(Equipment)
class EquipmentAdmin(admin.ModelAdmin):
    list_display = (
        "name", "owner", "category", "inventory_number", "serial_number",
        "monthly_rate", "rented_to", "is_archived", "archived_at",
    )
    list_filter = ("category", "owner", "is_archived")
    search_fields = ("name", "inventory_number", "serial_number", "owner__name")
    actions = ("archive_selected", "restore_selected")
    fieldsets = (
        (None, {"fields": ("owner", "name", "category", "inventory_number", "serial_number")}),
        ("Стоимость и аренда", {"fields": ("purchase_price", "monthly_rate")}),
        ("Примечание", {"fields": ("note",)}),
        ("Архив", {"fields": ("archived_at",)}),
    )
    readonly_fields = ("archived_at",)

    @admin.action(description="Архивировать выбранное оборудование")
    def archive_selected(self, request, queryset):
        archived = 0
        skipped = 0
        for item in queryset.filter(is_archived=False):
            if item.is_rented:
                skipped += 1
                continue
            item.archive()
            archived += 1
        message = f"Архивировано: {archived}."
        if skipped:
            message += f" Пропущено в действующей аренде: {skipped}."
        self.message_user(
            request,
            message,
            level=messages.WARNING if skipped else messages.SUCCESS,
        )

    @admin.action(description="Вернуть выбранное оборудование из архива")
    def restore_selected(self, request, queryset):
        restored = 0
        for item in queryset.filter(is_archived=True):
            item.restore()
            restored += 1
        self.message_user(request, f"Возвращено из архива: {restored}.", level=messages.SUCCESS)

    @admin.display(description="Сейчас в аренде")
    def rented_to(self, obj):
        lease = obj.active_lease
        if lease is None:
            return "—"
        return f"{lease.contract} · {lease.contract.tenant}"


@admin.register(ContractEquipment)
class ContractEquipmentAdmin(admin.ModelAdmin):
    list_display = (
        "contract", "equipment", "quantity", "monthly_rate",
        "starts_on", "ends_on", "monthly_amount", "is_active",
    )
    list_filter = ("is_active", "contract__status")
    search_fields = ("contract__number", "equipment__name", "equipment__inventory_number")
    autocomplete_fields = ("contract", "equipment")

    @admin.display(description="Сумма, ₽/мес")
    def monthly_amount(self, obj):
        return obj.monthly_amount
