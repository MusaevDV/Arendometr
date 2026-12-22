from decimal import Decimal

from django.core.validators import MinValueValidator
from django.db import models
from django.utils import timezone


class UtilityService(models.Model):
    """Коммунальная услуга здания.

    Способ распределения:
    * METER — по показаниям счётчиков в помещениях (электричество, газ, вода);
    * AREA_SHARE — общая стоимость по зданию × доля площади договора в площади,
      сдаваемой в аренду (отопление, если счётчиков нет).
    """

    class Kind(models.TextChoices):
        ELECTRICITY = "electricity", "Электричество"
        GAS = "gas", "Газ"
        HEATING = "heating", "Отопление"
        WATER = "water", "Вода"
        OTHER = "other", "Прочее"

    class Allocation(models.TextChoices):
        METER = "meter", "По счётчику"
        AREA_SHARE = "area_share", "По площади"

    KIND_UNITS = {
        Kind.ELECTRICITY: "кВт·ч",
        Kind.GAS: "м³",
        Kind.HEATING: "Гкал",
        Kind.WATER: "м³",
        Kind.OTHER: "ед.",
    }

    building = models.ForeignKey(
        "buildings.Building", verbose_name="Здание", on_delete=models.CASCADE, related_name="services"
    )
    kind = models.CharField("Вид услуги", max_length=20, choices=Kind.choices)
    name = models.CharField("Название в документах", max_length=150)
    allocation = models.CharField(
        "Распределение", max_length=20, choices=Allocation.choices, default=Allocation.METER
    )
    unit = models.CharField("Единица измерения", max_length=20, default="кВт·ч")
    tariff = models.DecimalField(
        "Тариф, ₽ за единицу", max_digits=12, decimal_places=4, default=Decimal("0"),
        help_text="Для распределения по счётчику",
    )
    is_active = models.BooleanField("Активна", default=True)

    class Meta:
        verbose_name = "Коммунальная услуга"
        verbose_name_plural = "Коммунальные услуги"
        ordering = ("building", "kind", "name")
        constraints = [
            models.UniqueConstraint(fields=["building", "name"], name="uniq_service_name"),
        ]

    def __str__(self) -> str:
        return f"{self.name} ({self.building.name})"

    @property
    def is_metered(self) -> bool:
        return self.allocation == self.Allocation.METER

    @property
    def kind_unit(self) -> str:
        """Единица для счётчика; для площади в форме не показывается."""
        return self.KIND_UNITS.get(self.kind, "ед.")

    def tariff_for_period(self, period):
        """Тариф за месяц; если месяц не задан — базовый тариф услуги."""
        month = period.replace(day=1)
        monthly = self.tariffs.filter(period=month).first()
        return monthly.tariff if monthly is not None else self.tariff

    def save(self, *args, **kwargs):
        if self.allocation == self.Allocation.AREA_SHARE:
            # Способ «по площади» не использует ни единицу, ни тариф:
            # распределяется введённая сумма по зданию пропорционально площади.
            self.tariff = Decimal("0")
            self.unit = self.kind_unit
        super().save(*args, **kwargs)


class UtilityTariff(models.Model):
    """Тариф услуги на конкретный месяц (для услуг «по счётчику»)."""

    service = models.ForeignKey(
        UtilityService,
        verbose_name="Услуга",
        on_delete=models.CASCADE,
        related_name="tariffs",
    )
    period = models.DateField("Месяц", help_text="Первое число месяца")
    tariff = models.DecimalField(
        "Тариф, ₽ за единицу",
        max_digits=12,
        decimal_places=4,
        validators=[MinValueValidator(Decimal("0"))],
    )

    class Meta:
        verbose_name = "Месячный тариф"
        verbose_name_plural = "Месячные тарифы"
        ordering = ("-period",)
        constraints = [
            models.UniqueConstraint(fields=["service", "period"], name="uniq_service_tariff_period"),
        ]

    def __str__(self) -> str:
        return f"{self.service.name}: {self.tariff} ₽ за {self.period:%m.%Y}"

    def clean(self):
        from django.core.exceptions import ValidationError

        if self.period and self.period.day != 1:
            raise ValidationError({"period": "Месяц указывается первым числом."})

    def save(self, *args, **kwargs):
        if self.period:
            self.period = self.period.replace(day=1)
        super().save(*args, **kwargs)


class Meter(models.Model):
    """Индивидуальный счётчик в помещении."""

    premises = models.ForeignKey(
        "buildings.Premises", verbose_name="Помещение", on_delete=models.CASCADE, related_name="meters"
    )
    service = models.ForeignKey(
        UtilityService, verbose_name="Услуга", on_delete=models.PROTECT, related_name="meters"
    )
    serial_number = models.CharField("Серийный номер", max_length=64)
    initial_value = models.DecimalField(
        "Начальные показания", max_digits=14, decimal_places=3, default=Decimal("0")
    )
    installed_on = models.DateField("Дата установки", null=True, blank=True)
    verified_until = models.DateField("Поверка до", null=True, blank=True)
    is_active = models.BooleanField("Активен", default=True)

    class Meta:
        verbose_name = "Счётчик"
        verbose_name_plural = "Счётчики"
        ordering = ("premises", "service", "serial_number")
        constraints = [
            models.UniqueConstraint(
                fields=["premises", "service", "serial_number"], name="uniq_meter_serial"
            ),
        ]

    def __str__(self) -> str:
        return f"{self.service.name} — {self.serial_number}"

    def clean(self):
        if self.service_id and self.premises_id:
            if self.service.building_id != self.premises.building_id:
                from django.core.exceptions import ValidationError

                raise ValidationError("Услуга и помещение должны относиться к одному зданию.")


class MeterReading(models.Model):
    """Показание счётчика за месяц."""

    meter = models.ForeignKey(
        Meter, verbose_name="Счётчик", on_delete=models.CASCADE, related_name="readings"
    )
    period = models.DateField("Период", help_text="Первое число месяца")
    value = models.DecimalField(
        "Показания", max_digits=14, decimal_places=3, validators=[MinValueValidator(Decimal("0"))]
    )
    taken_on = models.DateField("Дата снятия", default=timezone.localdate)
    submitted_by = models.ForeignKey(
        "accounts.User", verbose_name="Кто внёс", on_delete=models.SET_NULL,
        null=True, blank=True, related_name="submitted_readings",
    )
    note = models.CharField("Примечание", max_length=255, blank=True)

    class Meta:
        verbose_name = "Показание счётчика"
        verbose_name_plural = "Показания счётчиков"
        ordering = ("meter", "-period")
        constraints = [
            models.UniqueConstraint(fields=["meter", "period"], name="uniq_reading_period"),
        ]

    def __str__(self) -> str:
        return f"{self.meter} за {self.period:%m.%Y}: {self.value}"

    @property
    def previous_reading(self):
        return (
            MeterReading.objects.filter(meter=self.meter, period__lt=self.period)
            .order_by("-period")
            .first()
        )

    @property
    def consumption(self):
        """Расход за период.

        База — предыдущее показание, а для первого месяца — начальные показания
        счётчика (фиксируются при передаче помещения арендатору).
        """
        previous = self.previous_reading
        base = previous.value if previous is not None else self.meter.initial_value
        return self.value - base

    def clean(self):
        from django.core.exceptions import ValidationError

        if self.period and self.period.day != 1:
            raise ValidationError({"period": "Период указывается первым числом месяца."})
        if self.meter_id and self.value is not None:
            previous = (
                MeterReading.objects.filter(meter=self.meter, period__lt=self.period)
                .exclude(pk=self.pk)
                .order_by("-period")
                .first()
            )
            base = previous.value if previous else self.meter.initial_value
            if self.value < base:
                raise ValidationError(
                    {"value": f"Показания не могут быть меньше предыдущих ({base})."}
                )


class ServiceCharge(models.Model):
    """Общая стоимость услуги по зданию за месяц (для распределения по площади)."""

    service = models.ForeignKey(
        UtilityService, verbose_name="Услуга", on_delete=models.CASCADE, related_name="charges"
    )
    period = models.DateField("Период", help_text="Первое число месяца")
    amount = models.DecimalField(
        "Стоимость, ₽", max_digits=14, decimal_places=2, validators=[MinValueValidator(Decimal("0"))]
    )
    comment = models.CharField("Примечание", max_length=255, blank=True)
    created_at = models.DateTimeField("Создано", auto_now_add=True)

    class Meta:
        verbose_name = "Начисление по зданию"
        verbose_name_plural = "Начисления по зданию"
        ordering = ("-period", "service")
        constraints = [
            models.UniqueConstraint(fields=["service", "period"], name="uniq_charge_period"),
        ]

    def __str__(self) -> str:
        return f"{self.service.name} за {self.period:%m.%Y}: {self.amount} ₽"


class BuildingMeter(models.Model):
    """Общедомовой счётчик: один на здание и услугу (газ, вода, тепло).

    Для услуг с распределением «По площади» показывает справочный расход;
    общая сумма за месяц вводится в «Начислениях по зданию» и делится
    пропорционально доле площади сдачи.
    """

    service = models.OneToOneField(
        UtilityService, verbose_name="Услуга", on_delete=models.CASCADE, related_name="building_meter"
    )
    serial_number = models.CharField("Серийный номер", max_length=64)
    initial_value = models.DecimalField(
        "Начальные показания", max_digits=14, decimal_places=3, default=Decimal("0")
    )
    installed_on = models.DateField("Дата установки", null=True, blank=True)
    verified_until = models.DateField("Поверка до", null=True, blank=True)
    is_active = models.BooleanField("Активен", default=True)

    class Meta:
        verbose_name = "Общедомовой счётчик"
        verbose_name_plural = "Общедомовые счётчики"
        ordering = ("service__building", "service")

    def __str__(self) -> str:
        return f"{self.service.name} — {self.serial_number} (общий)"


class BuildingMeterReading(models.Model):
    """Показание общедомового счётчика за месяц."""

    meter = models.ForeignKey(
        BuildingMeter, verbose_name="Счётчик", on_delete=models.CASCADE, related_name="readings"
    )
    period = models.DateField("Период", help_text="Первое число месяца")
    value = models.DecimalField(
        "Показания", max_digits=14, decimal_places=3, validators=[MinValueValidator(Decimal("0"))]
    )
    taken_on = models.DateField("Дата снятия", default=timezone.localdate)
    submitted_by = models.ForeignKey(
        "accounts.User", verbose_name="Кто внёс", on_delete=models.SET_NULL,
        null=True, blank=True, related_name="submitted_building_readings",
    )
    note = models.CharField("Примечание", max_length=255, blank=True)

    class Meta:
        verbose_name = "Показание общедомового счётчика"
        verbose_name_plural = "Показания общедомовых счётчиков"
        ordering = ("meter", "-period")
        constraints = [
            models.UniqueConstraint(fields=["meter", "period"], name="uniq_building_reading_period"),
        ]

    def __str__(self) -> str:
        return f"{self.meter} за {self.period:%m.%Y}: {self.value}"

    @property
    def previous_reading(self):
        return (
            BuildingMeterReading.objects.filter(meter=self.meter, period__lt=self.period)
            .order_by("-period")
            .first()
        )

    @property
    def consumption(self):
        previous = self.previous_reading
        base = previous.value if previous is not None else self.meter.initial_value
        return self.value - base

    def clean(self):
        from django.core.exceptions import ValidationError

        if self.period and self.period.day != 1:
            raise ValidationError({"period": "Период указывается первым числом месяца."})
        if self.meter_id and self.value is not None:
            previous = (
                BuildingMeterReading.objects.filter(meter=self.meter, period__lt=self.period)
                .exclude(pk=self.pk)
                .order_by("-period")
                .first()
            )
            base = previous.value if previous else self.meter.initial_value
            if self.value < base:
                raise ValidationError(
                    {"value": f"Показания не могут быть меньше предыдущих ({base})."}
                )


class SupplierReadingSubmission(models.Model):
    """Отметка управляющего: показания переданы поставщикам электроэнергии и газа."""

    building = models.ForeignKey(
        "buildings.Building",
        verbose_name="Здание",
        on_delete=models.CASCADE,
        related_name="supplier_reading_submissions",
    )
    period = models.DateField("Период", help_text="Первое число месяца")
    submitted_at = models.DateTimeField("Показания переданы", null=True, blank=True)
    submitted_by = models.ForeignKey(
        "accounts.User",
        verbose_name="Кто отметил",
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="supplier_reading_submissions",
    )
    reminder_sent_at = models.DateTimeField("Напоминание отправлено", null=True, blank=True)
    created_at = models.DateTimeField("Создано", auto_now_add=True)

    class Meta:
        verbose_name = "Передача показаний поставщикам"
        verbose_name_plural = "Передача показаний поставщикам"
        ordering = ("-period", "building__name")
        constraints = [
            models.UniqueConstraint(
                fields=["building", "period"],
                name="uniq_supplier_reading_submission",
            ),
        ]

    def __str__(self) -> str:
        state = "переданы" if self.submitted_at else "не переданы"
        return f"{self.building} за {self.period:%m.%Y}: {state}"

    @property
    def is_submitted(self) -> bool:
        return self.submitted_at is not None
