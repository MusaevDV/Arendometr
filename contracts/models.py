from datetime import date, timedelta
from decimal import Decimal

from django.conf import settings
from django.core.exceptions import ValidationError
from django.core.validators import FileExtensionValidator, MaxValueValidator, MinValueValidator
from django.db import models
from django.utils import timezone

from buildings.models import Premises


class Tenant(models.Model):
    """Арендатор. От организационной формы зависит необходимость закрывающих документов."""

    class Kind(models.TextChoices):
        INDIVIDUAL = "individual", "Физлицо"
        IP = "ip", "ИП"
        LLC = "llc", "ООО"

    owner = models.ForeignKey(
        "buildings.Landlord",
        verbose_name="Собственник",
        on_delete=models.PROTECT,
        related_name="tenants",
        null=True,
        blank=True,
        help_text="Контур собственника, которому принадлежит карточка арендатора",
    )
    kind = models.CharField("Тип арендатора", max_length=20, choices=Kind.choices, default=Kind.IP)
    name = models.CharField("Наименование / ФИО", max_length=255)
    short_name = models.CharField(
        "Короткое название",
        max_length=100,
        blank=True,
        help_text="Если заполнено, используется в интерфейсе вместо полного названия",
    )
    inn = models.CharField("ИНН", max_length=12, blank=True)
    kpp = models.CharField("КПП", max_length=9, blank=True)
    ogrnip = models.CharField("ОГРНИП / ОГРН", max_length=15, blank=True)
    registry_status = models.CharField(
        "Статус по ЕГРЮЛ / ЕГРИП",
        max_length=30,
        blank=True,
        help_text="Заполняется из DaData; при необходимости можно поправить вручную.",
    )
    registration_date = models.DateField(
        "Дата регистрации", null=True, blank=True,
    )
    director_name = models.CharField(
        "Руководитель", max_length=255, blank=True,
    )
    director_position = models.CharField(
        "Должность руководителя", max_length=255, blank=True,
    )
    okved = models.CharField("ОКВЭД", max_length=20, blank=True)
    okved_name = models.CharField(
        "Основной вид деятельности", max_length=255, blank=True,
    )
    tax_system = models.CharField(
        "Система налогообложения", max_length=50, blank=True,
    )
    employee_count = models.PositiveIntegerField(
        "Численность сотрудников", null=True, blank=True,
    )
    website = models.CharField("Сайт", max_length=255, blank=True)
    passport = models.CharField(
        "Паспорт (для физлица)", max_length=255, blank=True,
        help_text="Серия, номер, кем и когда выдан",
    )
    address = models.CharField("Адрес", max_length=255, blank=True)
    phone = models.CharField("Телефон", max_length=32, blank=True)
    email = models.EmailField("E-mail", blank=True)
    bank_name = models.CharField("Банк", max_length=255, blank=True)
    bik = models.CharField("БИК", max_length=9, blank=True)
    account = models.CharField("Расчётный счёт", max_length=20, blank=True)
    corr_account = models.CharField("Корреспондентский счёт", max_length=20, blank=True)
    user = models.OneToOneField(
        settings.AUTH_USER_MODEL,
        verbose_name="Учётная запись",
        on_delete=models.SET_NULL,
        related_name="tenant",
        null=True,
        blank=True,
    )

    class Meta:
        verbose_name = "Арендатор"
        verbose_name_plural = "Арендаторы"
        ordering = ("name",)

    def __str__(self) -> str:
        return self.name

    @property
    def needs_closing_documents(self) -> bool:
        """Закрывающие документы нужны для ИП и юрлиц, физлицу — нет."""
        return self.kind != self.Kind.INDIVIDUAL

    @property
    def kind_label(self) -> str:
        return self.get_kind_display()

    @property
    def display_name(self) -> str:
        if self.kind == self.Kind.INDIVIDUAL:
            return self.name
        prefix = "ИП" if self.kind == self.Kind.IP else "ООО"
        return self.short_name or f"{prefix} {self.name}"

    @property
    def registry_status_label(self) -> str:
        return {
            "ACTIVE": "Действует",
            "LIQUIDATING": "В ликвидации",
            "LIQUIDATED": "Ликвидирована",
            "REORGANIZING": "В реорганизации",
            "BANKRUPT": "Банкротство",
            "NOT_FOUND": "Не найдена",
        }.get(self.registry_status, self.registry_status)


class DadataPartyCache(models.Model):
    """Кэш нормализованных данных DaData по ИНН (для повторных запросов)."""

    inn = models.CharField("ИНН", max_length=12, unique=True)
    payload = models.JSONField("Данные")
    fetched_at = models.DateTimeField("Получено", auto_now=True)

    class Meta:
        verbose_name = "Кэш DaData"
        verbose_name_plural = "Кэш DaData"

    def __str__(self) -> str:
        return f"DaData: {self.inn}"


class TenantMembership(models.Model):
    """Сотрудник арендатора с доступом в личный кабинет.

    У арендатора может быть несколько пользователей. Один пользователь пока
    относится к одному арендатору (OneToOne — осознанное упрощение MVP, как
    и у OwnerMembership).
    """

    class Role(models.TextChoices):
        DIRECTOR = "director", "Руководитель"
        ACCOUNTANT = "accountant", "Бухгалтер"
        EMPLOYEE = "employee", "Сотрудник"

    tenant = models.ForeignKey(
        Tenant,
        verbose_name="Арендатор",
        on_delete=models.CASCADE,
        related_name="memberships",
    )
    user = models.OneToOneField(
        settings.AUTH_USER_MODEL,
        verbose_name="Пользователь",
        on_delete=models.CASCADE,
        related_name="tenant_membership",
    )
    role = models.CharField(
        "Роль", max_length=20, choices=Role.choices, default=Role.EMPLOYEE
    )
    position = models.CharField("Должность", max_length=255, blank=True)
    phone = models.CharField("Телефон", max_length=32, blank=True)
    is_primary = models.BooleanField("Основной контакт", default=False)
    created_at = models.DateTimeField("Создано", auto_now_add=True)
    updated_at = models.DateTimeField("Изменено", auto_now=True)

    class Meta:
        verbose_name = "Сотрудник арендатора"
        verbose_name_plural = "Сотрудники арендатора"
        ordering = ("tenant", "-is_primary", "user__username")

    def __str__(self) -> str:
        return f"{self.user} — {self.tenant.display_name} ({self.get_role_display()})"

    @property
    def is_director(self) -> bool:
        return self.role == self.Role.DIRECTOR

    def has_permission(self, code: str) -> bool:
        if self.role == self.Role.DIRECTOR:
            return True
        if code == "payments":
            return self.role in (self.Role.DIRECTOR, self.Role.ACCOUNTANT)
        if code == "readings":
            return True
        if code == "team":
            return self.role == self.Role.DIRECTOR
        return False


class Contract(models.Model):
    """Договор аренды: площадь, доля в здании, ставка и порядок начисления."""

    class Status(models.TextChoices):
        DRAFT = "draft", "Черновик"
        ACTIVE = "active", "Действует"
        TERMINATED = "terminated", "Расторгнут"

    class RentBasis(models.TextChoices):
        AREA_RATE = "area_rate", "Площадь × ставка ₽/м²"
        SHARE_OF_TOTAL = "share_of_total", "Доля площади × общая аренда здания"
        FIXED = "fixed", "Фиксированная сумма в месяц"

    number = models.CharField("Номер договора", max_length=64, unique=True)
    signed_on = models.DateField("Дата подписания")
    starts_on = models.DateField("Начало аренды")
    ends_on = models.DateField("Окончание аренды", null=True, blank=True)
    tenant = models.ForeignKey(
        Tenant, verbose_name="Арендатор", on_delete=models.PROTECT, related_name="contracts"
    )
    premises = models.ForeignKey(
        Premises, verbose_name="Помещение", on_delete=models.PROTECT, related_name="contracts"
    )
    area = models.DecimalField(
        "Занимаемая площадь, м²",
        max_digits=12,
        decimal_places=2,
        validators=[MinValueValidator(Decimal("0.01"))],
    )
    rent_basis = models.CharField(
        "Способ расчёта аренды", max_length=20, choices=RentBasis.choices, default=RentBasis.AREA_RATE
    )
    rent_rate = models.DecimalField(
        "Ставка, ₽/м² в месяц", max_digits=12, decimal_places=2, default=Decimal("0")
    )
    building_total_rent = models.DecimalField(
        "Общая аренда здания, ₽/мес", max_digits=14, decimal_places=2, default=Decimal("0"),
        help_text="Используется, если выбран расчёт от доли площади",
    )
    fixed_rent_amount = models.DecimalField(
        "Фиксированная аренда, ₽/мес", max_digits=14, decimal_places=2, default=Decimal("0"),
        help_text="Используется, если выбрана фиксированная сумма, например 50 000 ₽ в месяц",
    )
    accrual_day = models.PositiveSmallIntegerField(
        "День начисления аренды", default=1,
        validators=[MinValueValidator(1), MaxValueValidator(28)],
        help_text="Число месяца, когда автоматически формируется начисление аренды (1–28)",
    )
    payment_day = models.PositiveSmallIntegerField(
        "День оплаты", default=10, validators=[MinValueValidator(1), MaxValueValidator(28)]
    )
    deposit = models.DecimalField("Депозит, ₽", max_digits=14, decimal_places=2, default=Decimal("0"))
    status = models.CharField("Статус", max_length=20, choices=Status.choices, default=Status.ACTIVE)
    comment = models.TextField("Примечание", blank=True)
    file = models.FileField(
        "Файл договора (PDF)",
        upload_to="contracts/%Y/",
        blank=True,
        validators=[FileExtensionValidator(["pdf"])],
    )
    created_at = models.DateTimeField("Создан", auto_now_add=True)
    updated_at = models.DateTimeField("Изменён", auto_now=True)

    class Meta:
        verbose_name = "Договор"
        verbose_name_plural = "Договоры"
        ordering = ("-starts_on", "number")

    def __str__(self) -> str:
        return f"№ {self.number} — {self.tenant}"

    def save(self, *args, **kwargs):
        if not self.area and self.premises_id:
            self.area = self.premises.area
        super().save(*args, **kwargs)

    def clean(self):
        errors = {}
        if self.premises_id and self.area:
            building = self.premises.building
            if self.area > building.total_area:
                errors["area"] = "Площадь договора больше общей площади здания."
            elif self.area > building.share_base_area:
                errors["area"] = "Площадь договора больше площади сдачи здания."
        if self.rent_basis == self.RentBasis.AREA_RATE and not self.rent_rate:
            errors["rent_rate"] = "Укажите ставку за м²."
        if self.rent_basis == self.RentBasis.SHARE_OF_TOTAL and not self.building_total_rent:
            errors["building_total_rent"] = "Укажите общую арендную плату здания."
        if self.rent_basis == self.RentBasis.FIXED and not self.fixed_rent_amount:
            errors["fixed_rent_amount"] = "Укажите фиксированную сумму аренды за месяц."
        if errors:
            raise ValidationError(errors)

    @property
    def building(self):
        return self.premises.building

    @property
    def share_ratio(self) -> Decimal:
        """Коэффициент занимаемой площади: площадь договора / выбранная база."""
        if not self.premises_id or not self.area:
            return Decimal("0")
        base_area = self.premises.building.share_base_area
        if not base_area:
            return Decimal("0")
        return (self.area / base_area).quantize(Decimal("0.00000001"))

    @property
    def share_percent(self) -> Decimal:
        return (self.share_ratio * 100).quantize(Decimal("0.01"))

    @property
    def utility_share_ratio(self) -> Decimal:
        """Доля для коммунальных услуг «по площади»: от площади сдачи здания."""
        if not self.premises_id or not self.area:
            return Decimal("0")
        building = self.premises.building
        base_area = building.rentable_area or building.total_area
        if not base_area:
            return Decimal("0")
        return (self.area / base_area).quantize(Decimal("0.00000001"))

    @property
    def utility_share_percent(self) -> Decimal:
        return (self.utility_share_ratio * 100).quantize(Decimal("0.01"))

    @property
    def needs_closing_documents(self) -> bool:
        if not self.tenant_id:
            return False
        return self.tenant.needs_closing_documents

    @property
    def monthly_rent(self) -> Decimal:
        """Плановая арендная плата за месяц (без коммунальных услуг)."""
        if self.rent_basis == self.RentBasis.FIXED:
            amount = self.fixed_rent_amount or Decimal("0")
        elif self.rent_basis == self.RentBasis.SHARE_OF_TOTAL:
            amount = (self.building_total_rent or Decimal("0")) * self.share_ratio
        else:
            amount = (self.area or Decimal("0")) * (self.rent_rate or Decimal("0"))
        return amount.quantize(Decimal("0.01"))

    @property
    def accrual_schedule(self) -> str:
        """Человекочитаемый график начисления: «1 числа каждого месяца»."""
        return f"{self.accrual_day} числа каждого месяца"

    @property
    def equipment_monthly_total(self) -> Decimal:
        """Суммарная аренда оборудования по действующим строкам договора."""
        return sum(
            (item.monthly_amount for item in self.equipment_items.filter(is_active=True)),
            Decimal("0"),
        )

    def next_accrual_date(self, today: date | None = None) -> date | None:
        """Ближайшая дата автоматического начисления аренды (для действующего договора)."""
        if self.status != self.Status.ACTIVE:
            return None
        today = today or timezone.localdate()
        candidate = today.replace(day=self.accrual_day)
        if candidate < today:
            candidate = (today.replace(day=1) + timedelta(days=32)).replace(day=self.accrual_day)
        candidate = max(candidate, self.starts_on)
        if self.ends_on and candidate > self.ends_on:
            return None
        return candidate

    def is_active_on(self, period) -> bool:
        if self.status != self.Status.ACTIVE:
            return False
        return self.starts_on <= period and (self.ends_on is None or self.ends_on >= period)
