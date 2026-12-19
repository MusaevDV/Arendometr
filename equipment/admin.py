from django.contrib import admin

from .models import ContractEquipment, Equipment


@admin.register(Equipment)
class EquipmentAdmin(admin.ModelAdmin):
    list_display = (
        "name", "owner", "category", "inventory_number", "serial_number",
        "monthly_rate", "rented_to",
    )
    list_filter = ("category", "owner")
    search_fields = ("name", "inventory_number", "serial_number", "owner__name")
    fieldsets = (
        (None, {"fields": ("owner", "name", "category", "inventory_number", "serial_number")}),
        ("Стоимость и аренда", {"fields": ("purchase_price", "monthly_rate")}),
        ("Примечание", {"fields": ("note",)}),
    )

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
