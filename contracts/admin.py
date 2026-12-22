from datetime import timedelta

from django.contrib import admin, messages
from django.contrib.auth import get_user_model
from django.utils.crypto import get_random_string
from django.utils.html import format_html

from billing.services import build_accrual, month_start
from equipment.models import ContractEquipment

from .models import Contract, Tenant, TenantMembership


class ContractEquipmentInline(admin.TabularInline):
    model = ContractEquipment
    extra = 0
    autocomplete_fields = ("equipment",)
    fields = (
        "equipment", "quantity", "monthly_rate", "starts_on", "ends_on",
        "monthly_amount", "is_active", "note",
    )
    readonly_fields = ("monthly_amount",)


@admin.register(Tenant)
class TenantAdmin(admin.ModelAdmin):
    list_display = ("name", "kind", "owner", "inn", "user", "docs_required", "phone")
    list_filter = ("kind", "owner")
    search_fields = ("name", "inn", "phone", "user__username", "owner__name")
    readonly_fields = ("docs_required_display",)
    actions = ("create_user_account",)
    fieldsets = (
        (None, {"fields": ("owner", "kind", "name", "short_name", "user", "docs_required_display")}),
        (
            "Реквизиты",
            {
                "fields": (
                    "inn", "kpp", "ogrnip", "registry_status", "registration_date",
                    "director_name", "director_position", "okved", "okved_name",
                    "tax_system", "employee_count", "website", "passport", "address",
                )
            },
        ),
        ("Контакты", {"fields": ("phone", "email")}),
        ("Банк", {"fields": ("bank_name", "bik", "corr_account", "account")}),
    )

    @admin.display(description="Закрывающие документы", boolean=True)
    def docs_required(self, obj):
        return obj.needs_closing_documents

    @admin.action(description="Создать учётную запись арендатора")
    def create_user_account(self, request, queryset):
        User = get_user_model()
        created = []
        for tenant in queryset:
            if tenant.user_id:
                continue
            base = (tenant.email.split("@")[0] if tenant.email else "") or f"tenant{tenant.pk}"
            username = base
            suffix = 1
            while User.objects.filter(username=username).exists():
                username = f"{base}{suffix}"
                suffix += 1
            password = get_random_string(10)
            user = User.objects.create_user(
                username=username, password=password, role=User.Role.TENANT
            )
            tenant.user = user
            tenant.save(update_fields=["user"])
            TenantMembership.objects.get_or_create(
                user=user,
                defaults={
                    "tenant": tenant,
                    "role": TenantMembership.Role.DIRECTOR,
                    "is_primary": True,
                    "phone": tenant.phone,
                },
            )
            created.append(f"{tenant.name}: {username} / {password}")
        if created:
            self.message_user(
                request,
                "Созданы учётные записи — передайте логины арендаторам: " + "; ".join(created),
                level=messages.SUCCESS,
            )
        else:
            self.message_user(request, "У выбранных арендаторов уже есть учётные записи.", level=messages.WARNING)

    @admin.display(description="Закрывающие документы")
    def docs_required_display(self, obj):
        if obj.needs_closing_documents:
            return "Формируются (ИП / юрлицо)"
        return "Не формируются (физлицо)"


@admin.register(TenantMembership)
class TenantMembershipAdmin(admin.ModelAdmin):
    list_display = (
        "user", "tenant", "role", "position", "phone", "is_primary",
    )
    list_filter = ("tenant", "role", "is_primary")
    search_fields = (
        "user__username", "user__email", "user__last_name",
        "tenant__name", "position",
    )
    autocomplete_fields = ("tenant", "user")


@admin.register(Contract)
class ContractAdmin(admin.ModelAdmin):
    list_display = (
        "number", "tenant", "premises", "area", "share_percent",
        "monthly_rent", "accrual_day", "status", "starts_on", "ends_on",
    )
    list_filter = ("status", "rent_basis", "premises__building")
    search_fields = ("number", "tenant__name", "premises__number")
    autocomplete_fields = ("tenant", "premises")
    date_hierarchy = "starts_on"
    readonly_fields = ("share_percent_display", "monthly_rent_display", "docs_display")
    actions = ("accrue_previous_month",)
    inlines = [ContractEquipmentInline]
    fieldsets = (
        (None, {"fields": ("number", "tenant", "premises", "status")}),
        ("Сроки", {"fields": ("signed_on", "starts_on", "ends_on")}),
        ("Площадь и доля", {"fields": ("area", "share_percent_display")}),
        (
            "Арендная плата",
            {"fields": (
                "rent_basis", "rent_rate", "building_total_rent",
                "fixed_rent_amount", "monthly_rent_display",
            )},
        ),
        ("Начисления и оплата", {"fields": ("accrual_day", "payment_day", "deposit")}),
        ("Документы", {"fields": ("docs_display", "file")}),
        ("Примечание", {"fields": ("comment",)}),
    )

    def get_queryset(self, request):
        return (
            super()
            .get_queryset(request)
            .select_related("tenant", "premises", "premises__building")
        )

    @admin.action(description="Сформировать начисление за прошлый месяц (черновик)")
    def accrue_previous_month(self, request, queryset):
        period = month_start(month_start() - timedelta(days=1))
        created = 0
        for contract in queryset.filter(status=Contract.Status.ACTIVE):
            try:
                build_accrual(contract, period)
                created += 1
            except ValueError as exc:
                self.message_user(request, str(exc), level=messages.WARNING)
        self.message_user(
            request,
            f"Начисления за {period:%m.%Y} сформированы по {created} договорам.",
            level=messages.SUCCESS,
        )

    @admin.display(description="Доля площади")
    def share_percent(self, obj):
        return f"{obj.share_percent}%"

    @admin.display(description="Доля в общей площади здания")
    def share_percent_display(self, obj):
        if not obj.premises_id:
            return "—"
        return f"{obj.share_percent}% ({obj.area} из {obj.premises.building.total_area} м²)"

    @admin.display(description="Аренда в месяц, ₽")
    def monthly_rent(self, obj):
        return obj.monthly_rent

    @admin.display(description="Аренда в месяц, ₽")
    def monthly_rent_display(self, obj):
        if not obj.area and obj.rent_basis != Contract.RentBasis.FIXED:
            return "—"
        return f"{obj.monthly_rent} ₽"

    @admin.display(description="Закрывающие документы")
    def docs_display(self, obj):
        if not obj.tenant_id:
            return "—"
        if obj.needs_closing_documents:
            return format_html("Формируются (арендатор — {})", obj.tenant.get_kind_display())
        return "Не формируются: арендатор — физлицо"
