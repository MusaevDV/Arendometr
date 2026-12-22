"""Формы панели арендодателя. Валидация бизнес-правил остаётся в моделях."""

from django import forms
from django.core.exceptions import ValidationError
from django.db.models import Q

from billing.models import (
    Accrual,
    Payment,
    Supplier,
    SupplierInvoice,
    SupplierPayment,
    TaxCharge,
)
from buildings.models import Building, BuildingDocument, LandPlot, Landlord, Premises
from contracts.models import Contract, Tenant
from equipment.models import ContractEquipment, Equipment
from metering.models import BuildingMeter, Meter, UtilityService, UtilityTariff

DATE_WIDGET = forms.DateInput(format="%Y-%m-%d", attrs={"type": "date"})
MONEY_WIDGET = forms.NumberInput(attrs={"step": "0.01", "inputmode": "decimal"})
METER_WIDGET = forms.NumberInput(attrs={"step": "0.001", "inputmode": "decimal"})
PERCENT_WIDGET = forms.NumberInput(attrs={"step": "0.0001", "inputmode": "decimal"})


class LandlordForm(forms.ModelForm):
    class Meta:
        model = Landlord
        fields = (
            "kind", "name", "inn", "kpp", "ogrnip", "is_vat_payer",
            "legal_address", "phone", "email",
            "bank_name", "bik", "corr_account", "account",
            "signature_image", "stamp_image",
        )

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["inn"].help_text = (
            "Введите ИНН и нажмите «Заполнить по ИНН» — реквизиты подтянутся из DaData."
        )
        self.fields["bik"].help_text = (
            "Введите 9 цифр БИК и нажмите «Заполнить по БИК» — банк и корр. счёт подтянутся из DaData."
        )


class BuildingForm(forms.ModelForm):
    class Meta:
        model = Building
        fields = (
            "name", "address", "total_area", "rentable_area", "share_base",
            "fias_id", "cadastral_number", "registry_number",
            "floors", "built_year", "plan", "comment",
        )
        widgets = {
            "total_area": MONEY_WIDGET,
            "rentable_area": MONEY_WIDGET,
            "comment": forms.Textarea(attrs={"rows": 3}),
        }

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        # Старые формы и тесты могли не передавать новое поле — сохраняем
        # прежнее поведение по умолчанию.
        self.fields["share_base"].required = False

    def clean_share_base(self):
        value = self.cleaned_data.get("share_base")
        if value:
            return value
        if self.instance.pk:
            return self.instance.share_base
        return Building.ShareBase.TOTAL_AREA


class LandPlotForm(forms.ModelForm):
    class Meta:
        model = LandPlot
        fields = (
            "name", "cadastral_number", "registry_number", "area", "note",
        )
        widgets = {
            "area": MONEY_WIDGET,
            "note": forms.Textarea(attrs={"rows": 3}),
        }


class BuildingDocumentForm(forms.ModelForm):
    class Meta:
        model = BuildingDocument
        fields = (
            "kind", "title", "number", "issued_on", "valid_until",
            "land_plot", "file", "note",
        )
        widgets = {
            "issued_on": DATE_WIDGET,
            "valid_until": DATE_WIDGET,
            "note": forms.Textarea(attrs={"rows": 3}),
        }

    def __init__(self, *args, building, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["land_plot"].queryset = LandPlot.objects.filter(
            building=building
        ).order_by("name", "pk")
        self.fields["land_plot"].required = False
        self.fields["file"].widget.attrs["accept"] = (
            ".pdf,.jpg,.jpeg,.png,.doc,.docx,.xls,.xlsx"
        )


class PremisesForm(forms.ModelForm):
    class Meta:
        model = Premises
        fields = (
            "building", "number", "name", "area_kind", "cadastral_number", "purpose",
            "floor", "area", "is_active",
            "plan", "description",
        )
        widgets = {
            "area": MONEY_WIDGET,
            "description": forms.Textarea(attrs={"rows": 3}),
        }

    def __init__(self, *args, buildings, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["building"].queryset = buildings.order_by("name")
        self.fields["area_kind"].required = False

    def clean_area_kind(self):
        value = self.cleaned_data.get("area_kind")
        if value:
            return value
        if self.instance.pk:
            return self.instance.area_kind
        return Premises.AreaKind.RENTABLE


class TenantForm(forms.ModelForm):
    class Meta:
        model = Tenant
        fields = (
            "inn", "kind", "name", "short_name", "kpp", "ogrnip",
            "registry_status", "registration_date", "director_name",
            "director_position", "okved", "okved_name", "tax_system",
            "employee_count", "website", "passport", "address", "phone",
            "email", "bank_name", "bik", "account",
            "corr_account",
        )
        widgets = {"registration_date": DATE_WIDGET}

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["inn"].help_text = (
            "Введите ИНН и нажмите «Заполнить по ИНН» — реквизиты подтянутся из DaData."
        )
        self.fields["bik"].help_text = (
            "Введите 9 цифр БИК и нажмите «Заполнить по БИК» — банк и корр. счёт подтянутся из DaData."
        )


class ContractForm(forms.ModelForm):
    class Meta:
        model = Contract
        fields = (
            "number", "tenant", "premises", "status",
            "signed_on", "starts_on", "ends_on",
            "area", "rent_basis", "rent_rate", "building_total_rent",
            "fixed_rent_amount", "accrual_day", "payment_day", "deposit",
            "comment", "file",
        )
        widgets = {
            "signed_on": DATE_WIDGET,
            "starts_on": DATE_WIDGET,
            "ends_on": DATE_WIDGET,
            "area": MONEY_WIDGET,
            "rent_rate": MONEY_WIDGET,
            "building_total_rent": MONEY_WIDGET,
            "fixed_rent_amount": MONEY_WIDGET,
            "deposit": MONEY_WIDGET,
            "accrual_day": forms.NumberInput(attrs={"min": 1, "max": 28}),
            "payment_day": forms.NumberInput(attrs={"min": 1, "max": 28}),
            "comment": forms.Textarea(attrs={"rows": 3}),
            "file": forms.ClearableFileInput(attrs={"accept": ".pdf"}),
        }

    def __init__(self, *args, owner, buildings, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["tenant"].queryset = Tenant.objects.filter(owner=owner).order_by(
            "name"
        )
        self.fields["premises"].queryset = Premises.objects.filter(
            Q(area_kind=Premises.AreaKind.RENTABLE)
            | Q(pk=self.instance.premises_id if self.instance.premises_id else None),
            building__in=buildings,
        ).select_related("building").order_by("building__name", "number")


class EquipmentForm(forms.ModelForm):
    class Meta:
        model = Equipment
        fields = (
            "name", "category", "inventory_number", "serial_number",
            "purchase_price", "monthly_rate", "note",
        )
        widgets = {
            "purchase_price": MONEY_WIDGET,
            "monthly_rate": MONEY_WIDGET,
            "note": forms.Textarea(attrs={"rows": 3}),
        }


class ContractEquipmentForm(forms.ModelForm):
    class Meta:
        model = ContractEquipment
        fields = (
            "equipment", "quantity", "monthly_rate",
            "starts_on", "ends_on", "is_active", "note",
        )
        widgets = {
            "quantity": forms.NumberInput(attrs={"min": 1}),
            "monthly_rate": MONEY_WIDGET,
            "starts_on": DATE_WIDGET,
            "ends_on": DATE_WIDGET,
        }

    def __init__(self, *args, owner, **kwargs):
        super().__init__(*args, **kwargs)
        available = Equipment.objects.filter(owner=owner, is_archived=False)
        if self.instance.pk and self.instance.equipment_id:
            available = Equipment.objects.filter(
                Q(owner=owner, is_archived=False) | Q(pk=self.instance.equipment_id)
            )
        self.fields["equipment"].queryset = available.order_by("name")


class UtilityServiceForm(forms.ModelForm):
    class Meta:
        model = UtilityService
        fields = ("building", "kind", "name", "allocation", "unit", "tariff", "is_active")
        widgets = {
            "tariff": PERCENT_WIDGET,
        }

    def __init__(self, *args, buildings, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["building"].queryset = buildings.order_by("name")
        self.fields["allocation"].help_text = (
            "Для «По площади» тариф и единица не нужны: программа сама считает "
            "долю договора от площади сдачи здания."
        )
        self.fields["unit"].help_text = "Только для распределения «По счётчику»."
        self.fields["tariff"].help_text = (
            "Для «По счётчику». Для отдельного месяца можно задать свой тариф "
            "на странице «Тарифы по месяцам»."
        )


class UtilityTariffForm(forms.ModelForm):
    period = forms.DateField(
        label="Месяц",
        widget=forms.DateInput(format="%Y-%m", attrs={"type": "month"}),
        input_formats=["%Y-%m"],
    )

    class Meta:
        model = UtilityTariff
        fields = ("period", "tariff")
        widgets = {"tariff": PERCENT_WIDGET}

    def clean_period(self):
        return self.cleaned_data["period"].replace(day=1)


def _services_for_meter(instance, buildings):
    """Услуги, к которым имеет смысл привязывать счётчик этого вида."""
    queryset = UtilityService.objects.filter(
        allocation=UtilityService.Allocation.METER,
        building__in=buildings,
    ).select_related("building")
    if instance.pk and instance.service_id:
        # Не ломаем редактирование старой записи с нестандартной услугой.
        queryset = queryset | UtilityService.objects.filter(pk=instance.service_id)
    return queryset.distinct().order_by("building__name", "name")


class MeterForm(forms.ModelForm):
    class Meta:
        model = Meter
        fields = (
            "premises", "service", "serial_number", "initial_value",
            "installed_on", "verified_until", "is_active",
        )
        widgets = {
            "initial_value": METER_WIDGET,
            "installed_on": DATE_WIDGET,
            "verified_until": DATE_WIDGET,
        }

    def __init__(self, *args, buildings, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["premises"].queryset = Premises.objects.filter(
            building__in=buildings
        ).select_related("building").order_by("building__name", "number")
        self.fields["service"].queryset = _services_for_meter(self.instance, buildings)


def _services_for_building_meter(instance, buildings):
    queryset = UtilityService.objects.filter(
        allocation=UtilityService.Allocation.AREA_SHARE,
        building__in=buildings,
    ).select_related("building")
    if instance.pk and instance.service_id:
        queryset = queryset | UtilityService.objects.filter(pk=instance.service_id)
    return queryset.distinct().order_by("building__name", "name")


class BuildingMeterForm(forms.ModelForm):
    class Meta:
        model = BuildingMeter
        fields = (
            "service", "serial_number", "initial_value",
            "installed_on", "verified_until", "is_active",
        )
        widgets = {
            "initial_value": METER_WIDGET,
            "installed_on": DATE_WIDGET,
            "verified_until": DATE_WIDGET,
        }

    def __init__(self, *args, buildings, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["service"].queryset = _services_for_building_meter(
            self.instance, buildings
        )


class PaymentForm(forms.ModelForm):
    class Meta:
        model = Payment
        fields = ("contract", "accrual", "paid_on", "amount", "purpose")
        widgets = {
            "paid_on": DATE_WIDGET,
            "amount": MONEY_WIDGET,
        }

    def __init__(self, *args, buildings, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["contract"].queryset = Contract.objects.filter(
            premises__building__in=buildings
        ).select_related("tenant", "premises__building").order_by("number")
        self.fields["accrual"].queryset = (
            Accrual.objects.filter(contract__premises__building__in=buildings)
            .select_related("contract")
            .order_by("-period", "contract__number")
        )
        self.fields["accrual"].help_text = (
            "Необязательно. Если указать начисление, оплата уменьшит его долг."
        )

    def clean(self):
        cleaned = super().clean()
        contract = cleaned.get("contract")
        accrual = cleaned.get("accrual")
        if contract and accrual and accrual.contract_id != contract.pk:
            raise ValidationError(
                {"accrual": "Начисление относится к другому договору."}
            )
        return cleaned


class SupplierForm(forms.ModelForm):
    class Meta:
        model = Supplier
        fields = (
            "name", "inn", "kpp", "phone", "email",
            "bank_name", "bik", "corr_account", "account", "note",
        )
        widgets = {"note": forms.Textarea(attrs={"rows": 3})}

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["bik"].help_text = (
            "Введите 9 цифр БИК и нажмите «Заполнить по БИК» — банк и корр. счёт подтянутся из DaData."
        )


class SupplierInvoiceForm(forms.ModelForm):
    class Meta:
        model = SupplierInvoice
        fields = (
            "supplier", "building", "title", "number", "period",
            "issued_on", "due_on", "amount", "file", "note",
        )
        widgets = {
            "period": DATE_WIDGET,
            "issued_on": DATE_WIDGET,
            "due_on": DATE_WIDGET,
            "amount": MONEY_WIDGET,
            "note": forms.Textarea(attrs={"rows": 3}),
        }

    def __init__(self, *args, owner, buildings, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["supplier"].queryset = Supplier.objects.filter(
            owner=owner
        ).order_by("name")
        self.fields["building"].queryset = buildings.order_by("name")
        self.fields["building"].required = False


class SupplierPaymentForm(forms.ModelForm):
    class Meta:
        model = SupplierPayment
        fields = ("paid_on", "amount", "note")
        widgets = {
            "paid_on": DATE_WIDGET,
            "amount": MONEY_WIDGET,
        }


class TaxChargeForm(forms.ModelForm):
    class Meta:
        model = TaxCharge
        fields = (
            "kind", "title", "building", "land_plot", "period",
            "amount", "due_on", "paid_on", "file", "note",
        )
        widgets = {
            "period": DATE_WIDGET,
            "due_on": DATE_WIDGET,
            "paid_on": DATE_WIDGET,
            "amount": MONEY_WIDGET,
            "note": forms.Textarea(attrs={"rows": 3}),
        }

    def __init__(self, *args, buildings, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["building"].queryset = buildings.order_by("name")
        self.fields["land_plot"].queryset = LandPlot.objects.filter(
            building__in=buildings
        ).select_related("building").order_by("building__name", "name", "pk")
        self.fields["building"].required = False
        self.fields["land_plot"].required = False
