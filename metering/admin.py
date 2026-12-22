from django.contrib import admin

from .models import (
    BuildingMeter,
    BuildingMeterReading,
    Meter,
    MeterReading,
    ServiceCharge,
    SupplierReadingSubmission,
    UtilityService,
    UtilityTariff,
)


class UtilityTariffInline(admin.TabularInline):
    model = UtilityTariff
    extra = 0
    fields = ("period", "tariff")


@admin.register(UtilityService)
class UtilityServiceAdmin(admin.ModelAdmin):
    list_display = ("name", "building", "kind", "allocation", "unit", "tariff", "is_active")
    list_filter = ("building", "kind", "allocation", "is_active")
    search_fields = ("name", "building__name")
    fieldsets = (
        (None, {"fields": ("building", "kind", "name", "is_active")}),
        ("Расчёт", {"fields": ("allocation", "unit", "tariff")}),
    )
    inlines = [UtilityTariffInline]


@admin.register(UtilityTariff)
class UtilityTariffAdmin(admin.ModelAdmin):
    list_display = ("service", "period", "tariff")
    list_filter = ("service__building", "period")
    search_fields = ("service__name", "service__building__name")
    autocomplete_fields = ("service",)


class MeterReadingInline(admin.TabularInline):
    model = MeterReading
    extra = 0
    fields = ("period", "value", "taken_on", "submitted_by", "note")


@admin.register(Meter)
class MeterAdmin(admin.ModelAdmin):
    list_display = ("serial_number", "premises", "service", "initial_value", "is_active")
    list_filter = ("service__building", "service__kind", "is_active")
    search_fields = ("serial_number", "premises__number")
    autocomplete_fields = ("premises",)
    inlines = [MeterReadingInline]
    fieldsets = (
        (None, {"fields": ("premises", "service", "serial_number")}),
        ("Показания", {"fields": ("initial_value", "installed_on", "verified_until", "is_active")}),
    )


@admin.register(MeterReading)
class MeterReadingAdmin(admin.ModelAdmin):
    list_display = ("meter", "period", "value", "consumption_display", "taken_on", "submitted_by")
    list_filter = ("meter__service__kind", "period")
    date_hierarchy = "period"
    autocomplete_fields = ("meter",)
    fields = ("meter", "period", "value", "taken_on", "submitted_by", "note")

    @admin.display(description="Расход")
    def consumption_display(self, obj):
        return obj.consumption


@admin.register(ServiceCharge)
class ServiceChargeAdmin(admin.ModelAdmin):
    list_display = ("service", "period", "amount", "comment")
    list_filter = ("service__building", "service__kind", "period")
    date_hierarchy = "period"
    autocomplete_fields = ("service",)


class BuildingMeterReadingInline(admin.TabularInline):
    model = BuildingMeterReading
    extra = 0
    fields = ("period", "value", "taken_on", "submitted_by", "note")


@admin.register(BuildingMeter)
class BuildingMeterAdmin(admin.ModelAdmin):
    list_display = ("serial_number", "service", "building", "initial_value", "is_active")
    list_filter = ("service__building", "service__kind", "is_active")
    search_fields = ("serial_number", "service__name")
    inlines = [BuildingMeterReadingInline]
    fieldsets = (
        (None, {"fields": ("service", "serial_number", "is_active")}),
        ("Показания", {"fields": ("initial_value", "installed_on", "verified_until")}),
    )

    @admin.display(description="Здание")
    def building(self, obj):
        return obj.service.building


@admin.register(BuildingMeterReading)
class BuildingMeterReadingAdmin(admin.ModelAdmin):
    list_display = ("meter", "period", "value", "consumption_display", "taken_on", "submitted_by")
    list_filter = ("meter__service__kind", "period")
    date_hierarchy = "period"
    fields = ("meter", "period", "value", "taken_on", "submitted_by", "note")

    @admin.display(description="Расход")
    def consumption_display(self, obj):
        return obj.consumption


@admin.register(SupplierReadingSubmission)
class SupplierReadingSubmissionAdmin(admin.ModelAdmin):
    list_display = ("building", "period", "submitted_at", "submitted_by", "reminder_sent_at")
    list_filter = ("building", "period")
    date_hierarchy = "period"
