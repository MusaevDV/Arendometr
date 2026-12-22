from calendar import monthrange
from datetime import date
from decimal import Decimal

from django.conf import settings
from django.core.exceptions import ValidationError
from django.core.validators import FileExtensionValidator, MinValueValidator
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


class PaymentRequest(models.Model):
    """Заявка арендатора на оплату, которую подтверждает собственник."""

    class Status(models.TextChoices):
        PENDING = "pending", "На подтверждении"
        CONFIRMED = "confirmed", "Подтверждена"
        REJECTED = "rejected", "Отклонена"

    tenant = models.ForeignKey(
        "contracts.Tenant",
        verbose_name="Арендатор",
        on_delete=models.CASCADE,
        related_name="payment_requests",
    )
    contract = models.ForeignKey(
        "contracts.Contract",
        verbose_name="Договор",
        on_delete=models.CASCADE,
        related_name="payment_requests",
    )
    accrual = models.ForeignKey(
        Accrual,
        verbose_name="Начисление",
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="payment_requests",
    )
    amount = models.DecimalField(
        "Сумма, ₽",
        max_digits=14,
        decimal_places=2,
        validators=[MinValueValidator(Decimal("0.01"))],
    )
    reported_on = models.DateField("Дата внесения", default=timezone.localdate)
    comment = models.CharField("Комментарий", max_length=255, blank=True)
    status = models.CharField(
        "Статус", max_length=20, choices=Status.choices, default=Status.PENDING
    )
    created_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        verbose_name="Кто сообщил",
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="payment_requests",
    )
    created_at = models.DateTimeField("Создана", auto_now_add=True)
    reviewed_at = models.DateTimeField("Рассмотрена", null=True, blank=True)
    reviewed_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        verbose_name="Кто подтвердил",
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="reviewed_payment_requests",
    )
    payment = models.OneToOneField(
        Payment,
        verbose_name="Оплата",
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="payment_request",
    )

    class Meta:
        verbose_name = "Заявка на оплату"
        verbose_name_plural = "Заявки на оплату"
        ordering = ("-created_at", "-pk")

    def __str__(self) -> str:
        return f"{self.tenant} — {self.amount} ₽ ({self.get_status_display()})"


class Supplier(models.Model):
    """Поставщик ресурсов или услуг собственника (кредиторка)."""

    owner = models.ForeignKey(
        "buildings.Landlord",
        verbose_name="Собственник",
        on_delete=models.CASCADE,
        related_name="suppliers",
    )
    name = models.CharField("Наименование", max_length=255)
    inn = models.CharField("ИНН", max_length=12, blank=True)
    kpp = models.CharField("КПП", max_length=9, blank=True)
    phone = models.CharField("Телефон", max_length=32, blank=True)
    email = models.EmailField("E-mail", blank=True)
    bank_name = models.CharField("Банк", max_length=255, blank=True)
    bik = models.CharField("БИК", max_length=9, blank=True)
    corr_account = models.CharField("Корреспондентский счёт", max_length=20, blank=True)
    account = models.CharField("Расчётный счёт", max_length=20, blank=True)
    note = models.TextField("Примечание", blank=True)

    class Meta:
        verbose_name = "Поставщик"
        verbose_name_plural = "Поставщики"
        ordering = ("name", "pk")

    def __str__(self) -> str:
        return self.name


class SupplierInvoice(models.Model):
    """Счёт поставщика: срок оплаты, сумма и вложения."""

    supplier = models.ForeignKey(
        Supplier,
        verbose_name="Поставщик",
        on_delete=models.PROTECT,
        related_name="invoices",
    )
    building = models.ForeignKey(
        "buildings.Building",
        verbose_name="Здание",
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="supplier_invoices",
    )
    title = models.CharField("Назначение", max_length=255)
    number = models.CharField("Номер счёта", max_length=100, blank=True)
    period = models.DateField("Период", null=True, blank=True)
    issued_on = models.DateField("Дата счёта", null=True, blank=True)
    due_on = models.DateField("Оплатить до", null=True, blank=True)
    amount = models.DecimalField(
        "Сумма, ₽",
        max_digits=14,
        decimal_places=2,
        validators=[MinValueValidator(Decimal("0.01"))],
    )
    file = models.FileField(
        "Файл счёта",
        upload_to="supplier_invoices/%Y/",
        blank=True,
        validators=[
            FileExtensionValidator(
                ["pdf", "jpg", "jpeg", "png", "doc", "docx", "xls", "xlsx"]
            )
        ],
        help_text="PDF или скан счёта; можно загрузить позже.",
    )
    note = models.TextField("Примечание", blank=True)
    created_at = models.DateTimeField("Создан", auto_now_add=True)

    class Meta:
        verbose_name = "Счёт поставщика"
        verbose_name_plural = "Счета поставщиков"
        ordering = ("due_on", "pk")

    def __str__(self) -> str:
        return f"{self.supplier.name} — {self.title}"

    def _payments_total(self) -> Decimal:
        cache = getattr(self, "_prefetched_objects_cache", {})
        if "payments" in cache:
            return sum((payment.amount for payment in cache["payments"]), Decimal("0.00"))
        return self.payments.aggregate(total=models.Sum("amount"))["total"] or Decimal("0.00")

    @property
    def paid_amount(self) -> Decimal:
        return self._payments_total()

    @property
    def debt(self) -> Decimal:
        return self.amount - self._payments_total()

    @property
    def is_overdue(self) -> bool:
        return bool(self.debt > 0 and self.due_on and self.due_on < timezone.localdate())


class SupplierPayment(models.Model):
    """Оплата счёта поставщика."""

    invoice = models.ForeignKey(
        SupplierInvoice,
        verbose_name="Счёт",
        on_delete=models.CASCADE,
        related_name="payments",
    )
    paid_on = models.DateField("Дата оплаты", default=timezone.localdate)
    amount = models.DecimalField(
        "Сумма, ₽",
        max_digits=14,
        decimal_places=2,
        validators=[MinValueValidator(Decimal("0.01"))],
    )
    note = models.CharField("Примечание", max_length=255, blank=True)
    created_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        verbose_name="Кто внёс",
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="created_supplier_payments",
    )
    created_at = models.DateTimeField("Создано", auto_now_add=True)

    class Meta:
        verbose_name = "Оплата поставщику"
        verbose_name_plural = "Оплаты поставщикам"
        ordering = ("-paid_on", "-pk")

    def __str__(self) -> str:
        return f"{self.amount} ₽ от {self.paid_on:%d.%m.%Y}"


class TaxCharge(models.Model):
    """Ручное налоговое начисление собственника."""

    class Kind(models.TextChoices):
        PROPERTY = "property", "Налог на имущество"
        LAND = "land", "Земельный налог"
        TRANSPORT = "transport", "Транспортный налог"
        OTHER = "other", "Другой налог"

    owner = models.ForeignKey(
        "buildings.Landlord",
        verbose_name="Собственник",
        on_delete=models.CASCADE,
        related_name="tax_charges",
    )
    building = models.ForeignKey(
        "buildings.Building",
        verbose_name="Здание",
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="tax_charges",
    )
    land_plot = models.ForeignKey(
        "buildings.LandPlot",
        verbose_name="Земельный участок",
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="tax_charges",
    )
    kind = models.CharField("Вид налога", max_length=20, choices=Kind.choices)
    title = models.CharField("Название / основание", max_length=255)
    period = models.DateField("Период", help_text="Первое число месяца")
    amount = models.DecimalField(
        "Сумма, ₽",
        max_digits=14,
        decimal_places=2,
        validators=[MinValueValidator(Decimal("0.01"))],
    )
    due_on = models.DateField("Срок уплаты", null=True, blank=True)
    paid_on = models.DateField("Оплачено", null=True, blank=True)
    file = models.FileField(
        "Уведомление / документ",
        upload_to="taxes/%Y/",
        blank=True,
        validators=[
            FileExtensionValidator(
                ["pdf", "jpg", "jpeg", "png", "doc", "docx", "xls", "xlsx"]
            )
        ],
        help_text="PDF или скан уведомления; можно загрузить позже.",
    )
    note = models.TextField("Примечание", blank=True)
    created_at = models.DateTimeField("Создано", auto_now_add=True)

    class Meta:
        verbose_name = "Налоговое начисление"
        verbose_name_plural = "Налоговые начисления"
        ordering = ("-period", "-pk")

    def __str__(self) -> str:
        return f"{self.title} — {self.amount} ₽"

    def clean(self):
        if self.land_plot_id:
            if self.building_id and self.land_plot.building_id != self.building_id:
                raise ValidationError(
                    {"land_plot": "Земельный участок относится к другому зданию."}
                )
            if not self.building_id:
                self.building_id = self.land_plot.building_id

    @property
    def is_paid(self) -> bool:
        return self.paid_on is not None

    @property
    def is_overdue(self) -> bool:
        return bool(
            not self.is_paid
            and self.due_on
            and self.due_on < timezone.localdate()
        )
