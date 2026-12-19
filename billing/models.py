from decimal import Decimal
from calendar import monthrange
from datetime import date

from django.core.validators import MinValueValidator
from django.db import models
from django.utils import timezone

MONEY = Decimal("0.01")


class Accrual(models.Model):
    """Ежемесячное начисление по договору: аренда + коммунальные услуги."""

    class Status(models.TextChoices):
        DRAFT = "draft", "Черновик"
        ISSUED = "issued", "Выставлено"

    contract = models.ForeignKey(
        "contracts.Contract", verbose_name="Договор", on_delete=models.CASCADE, related_name="accruals"
    )
    period = models.DateField("Период", help_text="Первое число месяца")
    status = models.CharField("Статус", max_length=20, choices=Status.choices, default=Status.DRAFT)
    area_share = models.DecimalField(
        "Доля площади", max_digits=12, decimal_places=8, default=Decimal("0"),
        help_text="Снимок коэффициента на момент начисления",
    )
    rent_amount = models.DecimalField("Аренда, ₽", max_digits=14, decimal_places=2, default=Decimal("0"))
    equipment_amount = models.DecimalField(
        "Оборудование, ₽", max_digits=14, decimal_places=2, default=Decimal("0")
    )
    utilities_amount = models.DecimalField(
        "Коммунальные, ₽", max_digits=14, decimal_places=2, default=Decimal("0")
    )
    total_amount = models.DecimalField("Итого, ₽", max_digits=14, decimal_places=2, default=Decimal("0"))
    note = models.CharField("Примечание", max_length=255, blank=True)
    created_at = models.DateTimeField("Создано", auto_now_add=True)
    issued_at = models.DateTimeField("Выставлено", null=True, blank=True)

    class Meta:
        verbose_name = "Начисление"
        verbose_name_plural = "Начисления"
        ordering = ("-period", "contract")
        constraints = [
            models.UniqueConstraint(fields=["contract", "period"], name="uniq_accrual_period"),
        ]

    def __str__(self) -> str:
        return f"{self.contract} за {self.period:%m.%Y}"

    def recalc_totals(self, save: bool = True):
        rent = sum(
            (line.amount for line in self.lines.filter(kind=AccrualLine.Kind.RENT)), Decimal("0")
        )
        equipment = sum(
            (line.amount for line in self.lines.filter(kind=AccrualLine.Kind.EQUIPMENT)),
            Decimal("0"),
        )
        utilities = sum(
            (line.amount for line in self.lines.filter(kind=AccrualLine.Kind.UTILITY)), Decimal("0")
        )
        self.rent_amount = rent.quantize(MONEY)
        self.equipment_amount = equipment.quantize(MONEY)
        self.utilities_amount = utilities.quantize(MONEY)
        self.total_amount = (self.rent_amount + self.equipment_amount + self.utilities_amount).quantize(
            MONEY
        )
        if save:
            self.save(
                update_fields=[
                    "rent_amount",
                    "equipment_amount",
                    "utilities_amount",
                    "total_amount",
                ]
            )
        return self

    @property
    def paid_amount(self) -> Decimal:
        return self.payments.aggregate(total=models.Sum("amount"))["total"] or Decimal("0")

    @property
    def debt(self) -> Decimal:
        return self.total_amount - self.paid_amount

    @property
    def due_date(self) -> date:
        """Срок оплаты по договору в месяце начисления."""
        last_day = monthrange(self.period.year, self.period.month)[1]
        payment_day = min(self.contract.payment_day or 1, last_day)
        return date(self.period.year, self.period.month, payment_day)

    def days_overdue(self, as_of: date | None = None) -> int:
        as_of = as_of or timezone.localdate()
        return max(0, (as_of - self.due_date).days)

    def issue(self, save: bool = True):
        self.status = self.Status.ISSUED
        self.issued_at = timezone.now()
        if save:
            self.save(update_fields=["status", "issued_at"])
        return self


class AccrualLine(models.Model):
    """Строка начисления: аренда или конкретная коммунальная услуга."""

    class Kind(models.TextChoices):
        RENT = "rent", "Аренда"
        EQUIPMENT = "equipment", "Аренда оборудования"
        UTILITY = "utility", "Коммунальная услуга"

    accrual = models.ForeignKey(
        Accrual, verbose_name="Начисление", on_delete=models.CASCADE, related_name="lines"
    )
    kind = models.CharField("Вид", max_length=20, choices=Kind.choices)
    service = models.ForeignKey(
        "metering.UtilityService", verbose_name="Услуга", on_delete=models.SET_NULL,
        null=True, blank=True, related_name="accrual_lines",
    )
    equipment = models.ForeignKey(
        "equipment.Equipment", verbose_name="Оборудование", on_delete=models.SET_NULL,
        null=True, blank=True, related_name="accrual_lines",
    )
    description = models.CharField("Описание", max_length=255)
    quantity = models.DecimalField("Количество", max_digits=14, decimal_places=3, default=Decimal("0"))
    unit = models.CharField("Ед. изм.", max_length=20, blank=True)
    unit_price = models.DecimalField("Цена", max_digits=14, decimal_places=4, default=Decimal("0"))
    amount = models.DecimalField("Сумма, ₽", max_digits=14, decimal_places=2, default=Decimal("0"))

    class Meta:
        verbose_name = "Строка начисления"
        verbose_name_plural = "Строки начисления"
        ordering = ("pk",)

    def __str__(self) -> str:
        return f"{self.description}: {self.amount} ₽"

    def save(self, *args, **kwargs):
        # При ручном вводе достаточно указать количество и цену.
        if not self.amount and self.quantity and self.unit_price:
            self.amount = (self.quantity * self.unit_price).quantize(MONEY)
        super().save(*args, **kwargs)


class Payment(models.Model):
    """Поступление оплаты по договору."""

    contract = models.ForeignKey(
        "contracts.Contract", verbose_name="Договор", on_delete=models.CASCADE, related_name="payments"
    )
    accrual = models.ForeignKey(
        Accrual, verbose_name="Начисление", on_delete=models.SET_NULL,
        null=True, blank=True, related_name="payments",
    )
    paid_on = models.DateField("Дата оплаты", default=timezone.localdate)
    amount = models.DecimalField(
        "Сумма, ₽", max_digits=14, decimal_places=2, validators=[MinValueValidator(Decimal("0.01"))]
    )
    purpose = models.CharField("Назначение платежа", max_length=255, blank=True)
    created_by = models.ForeignKey(
        "accounts.User", verbose_name="Кто внёс", on_delete=models.SET_NULL,
        null=True, blank=True, related_name="created_payments",
    )
    created_at = models.DateTimeField("Создано", auto_now_add=True)

    class Meta:
        verbose_name = "Оплата"
        verbose_name_plural = "Оплаты"
        ordering = ("-paid_on",)

    def __str__(self) -> str:
        return f"{self.amount} ₽ от {self.paid_on:%d.%m.%Y}"
