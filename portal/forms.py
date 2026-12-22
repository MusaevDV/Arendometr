from datetime import date, datetime
from decimal import Decimal

from django import forms
from django.contrib.auth import get_user_model
from django.core.exceptions import ValidationError
from django.utils.crypto import get_random_string

from contracts.models import TenantMembership
from metering.models import MeterReading


class MonthField(forms.CharField):
    """Поле «месяц» (HTML5 input type=month), возвращает первое число месяца."""

    widget = forms.TextInput(attrs={"type": "month"})

    def to_python(self, value):
        if value in self.empty_values:
            return None
        if isinstance(value, date):
            return value.replace(day=1)
        try:
            return datetime.strptime(str(value).strip(), "%Y-%m").date()
        except ValueError as exc:
            raise ValidationError("Укажите месяц в формате ГГГГ-ММ.") from exc

    def prepare_value(self, value):
        if isinstance(value, date):
            return value.strftime("%Y-%m")
        return super().prepare_value(value)


class MeterReadingForm(forms.ModelForm):
    period = MonthField(label="Месяц")

    class Meta:
        model = MeterReading
        fields = ("period", "value", "taken_on", "note")
        widgets = {
            "taken_on": forms.DateInput(attrs={"type": "date"}),
            "value": forms.NumberInput(attrs={"step": "0.001", "min": "0"}),
        }
        labels = {"value": "Показания", "taken_on": "Дата снятия", "note": "Примечание"}

    def __init__(self, *args, meter=None, user=None, **kwargs):
        super().__init__(*args, **kwargs)
        self.meter = meter
        self.user = user
        if meter is not None:
            self.instance.meter = meter
            if not self.initial.get("value"):
                last = meter.readings.order_by("-period").first()
                self.initial["value"] = last.value if last else meter.initial_value
            self.initial.setdefault("period", date.today().replace(day=1))
            self.initial.setdefault("taken_on", date.today())
        self.fields["taken_on"].required = False

    def clean(self):
        cleaned = super().clean()
        value = cleaned.get("value")
        if value is not None and self.meter is not None:
            period = cleaned.get("period") or date.today()
            previous = (
                self.meter.readings.filter(period__lt=period)
                .exclude(pk=self.instance.pk)
                .order_by("-period")
                .first()
            )
            base = previous.value if previous else self.meter.initial_value
            if value < base:
                self.add_error(
                    "value", f"Показания не могут быть меньше предыдущих ({base})."
                )
        return cleaned

    def save(self, commit=True):
        reading = super().save(commit=False)
        reading.meter = self.meter
        if self.user is not None and self.user.is_authenticated:
            reading.submitted_by = self.user
        if not reading.taken_on:
            reading.taken_on = date.today()
        if commit:
            reading.save()
        return reading


class TenantMembershipForm(forms.ModelForm):
    class Meta:
        model = TenantMembership
        fields = ("role", "position", "phone", "is_primary")

    def __init__(self, *args, tenant, **kwargs):
        super().__init__(*args, **kwargs)
        self.tenant = tenant

    def clean_role(self):
        role = self.cleaned_data.get("role")
        if (
            self.instance.pk
            and self.instance.is_director
            and role != TenantMembership.Role.DIRECTOR
            and not TenantMembership.objects.filter(
                tenant=self.tenant, role=TenantMembership.Role.DIRECTOR
            )
            .exclude(pk=self.instance.pk)
            .exists()
        ):
            raise ValidationError(
                "В команде должен остаться хотя бы один руководитель."
            )
        return role

    def save(self, commit=True):
        membership = super().save(commit=commit)
        if commit and membership.is_primary:
            TenantMembership.objects.filter(
                tenant=self.tenant, is_primary=True
            ).exclude(pk=membership.pk).update(is_primary=False)
        return membership


class TenantTeamCreateForm(forms.Form):
    last_name = forms.CharField(label="Фамилия", max_length=150, required=False)
    first_name = forms.CharField(label="Имя", max_length=150, required=False)
    patronymic = forms.CharField(label="Отчество", max_length=150, required=False)
    email = forms.EmailField(
        label="Email (логин)",
        max_length=150,
        help_text="Сотрудник будет входить в кабинет по этому email.",
    )
    role = forms.ChoiceField(
        label="Роль",
        choices=TenantMembership.Role.choices,
        initial=TenantMembership.Role.EMPLOYEE,
    )
    position = forms.CharField(label="Должность", max_length=255, required=False)
    phone = forms.CharField(label="Телефон", max_length=32, required=False)
    is_primary = forms.BooleanField(label="Основной контакт", required=False)

    def __init__(self, *args, tenant, **kwargs):
        super().__init__(*args, **kwargs)
        self.tenant = tenant
        if not self.is_bound:
            self.initial.setdefault("role", TenantMembership.Role.EMPLOYEE)

    def clean_email(self):
        email = self.cleaned_data["email"].strip().lower()
        User = get_user_model()
        exists = User.objects.filter(username__iexact=email).exists() or User.objects.filter(
            email__iexact=email
        ).exists()
        if exists:
            raise ValidationError("Пользователь с таким email уже существует.")
        return email

    def save(self):
        User = get_user_model()
        email = self.cleaned_data["email"]
        password = get_random_string(12)
        user = User(
            username=email,
            email=email,
            first_name=self.cleaned_data.get("first_name", ""),
            last_name=self.cleaned_data.get("last_name", ""),
            patronymic=self.cleaned_data.get("patronymic", ""),
            phone=self.cleaned_data.get("phone", ""),
            role=User.Role.TENANT,
        )
        user.set_password(password)
        user.save()
        membership = TenantMembership.objects.create(
            tenant=self.tenant,
            user=user,
            role=self.cleaned_data["role"],
            position=self.cleaned_data.get("position", ""),
            phone=self.cleaned_data.get("phone", ""),
            is_primary=self.cleaned_data.get("is_primary", False),
        )
        if membership.is_primary:
            TenantMembership.objects.filter(
                tenant=self.tenant, is_primary=True
            ).exclude(pk=membership.pk).update(is_primary=False)
        return user, password
