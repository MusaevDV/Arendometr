from datetime import date, datetime
from decimal import Decimal

from django import forms
from django.core.exceptions import ValidationError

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
