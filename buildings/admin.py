from django.contrib import admin
from django.utils.html import format_html

from .models import Building, Landlord, Premises


@admin.register(Landlord)
class LandlordAdmin(admin.ModelAdmin):
    list_display = ("name", "kind", "inn", "is_vat_payer")
    list_filter = ("kind", "is_vat_payer")
    search_fields = ("name", "inn")
    fieldsets = (
        (None, {"fields": ("kind", "name", "inn", "kpp", "ogrnip", "is_vat_payer")}),
        ("Контакты", {"fields": ("legal_address", "phone", "email")}),
        ("Банк", {"fields": ("bank_name", "bik", "account")}),
    )


class PremisesInline(admin.TabularInline):
    model = Premises
    extra = 1
    fields = ("number", "floor", "area", "is_active", "plan")


@admin.register(Building)
class BuildingAdmin(admin.ModelAdmin):
    list_display = ("name", "address", "total_area", "premises_count", "landlord")
    search_fields = ("name", "address")
    list_filter = ("landlord",)
    inlines = [PremisesInline]
    readonly_fields = ("plan_preview",)
    fieldsets = (
        (None, {"fields": ("landlord", "name", "address", "total_area")}),
        ("Параметры", {"fields": ("floors", "built_year")}),
        ("План", {"fields": ("plan", "plan_preview")}),
        ("Примечание", {"fields": ("comment",)}),
    )

    @admin.display(description="Помещений")
    def premises_count(self, obj):
        return obj.premises.count()

    @admin.display(description="Просмотр")
    def plan_preview(self, obj):
        if obj.plan:
            return format_html(
                '<a href="{}" target="_blank">Открыть план</a>', obj.plan.url
            )
        return "План не загружен"


@admin.register(Premises)
class PremisesAdmin(admin.ModelAdmin):
    list_display = ("number", "building", "floor", "area", "share_percent", "is_active")
    list_filter = ("building", "is_active")
    search_fields = ("number", "building__name")
    readonly_fields = ("share_percent_display", "plan_preview")
    fieldsets = (
        (None, {"fields": ("building", "number", "floor", "area", "is_active")}),
        ("План", {"fields": ("plan", "plan_preview")}),
        ("Описание", {"fields": ("description",)}),
        ("Расчёт", {"fields": ("share_percent_display",)}),
    )

    @admin.display(description="Доля площади")
    def share_percent(self, obj):
        return f"{obj.area_share_percent}%"

    @admin.display(description="Доля в общей площади здания")
    def share_percent_display(self, obj):
        return f"{obj.area_share_percent}% (площадь здания {obj.building.total_area} м²)"

    @admin.display(description="Просмотр")
    def plan_preview(self, obj):
        if obj.plan:
            return format_html('<a href="{}" target="_blank">Открыть план</a>', obj.plan.url)
        return "План не загружен"
