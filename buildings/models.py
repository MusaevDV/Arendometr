from decimal import Decimal

from django.core.validators import MinValueValidator
from django.db import models


class Landlord(models.Model):
    """Арендодатель — собственник зданий, от его имени формируются документы."""

    class Kind(models.TextChoices):
        IP = "ip", "ИП"
        LLC = "llc", "ООО"
        INDIVIDUAL = "individual", "Физлицо"

    kind = models.CharField("Организационная форма", max_length=20, choices=Kind.choices, default=Kind.IP)
    name = models.CharField("Наименование / ФИО", max_length=255)
    inn = models.CharField("ИНН", max_length=12, blank=True)
    kpp = models.CharField("КПП", max_length=9, blank=True)
    ogrnip = models.CharField("ОГРНИП / ОГРН", max_length=15, blank=True)
    legal_address = models.CharField("Юридический адрес", max_length=255, blank=True)
    phone = models.CharField("Телефон", max_length=32, blank=True)
    email = models.EmailField("E-mail", blank=True)
    bank_name = models.CharField("Банк", max_length=255, blank=True)
    bik = models.CharField("БИК", max_length=9, blank=True)
    account = models.CharField("Расчётный счёт", max_length=20, blank=True)
    is_vat_payer = models.BooleanField("Плательщик НДС", default=False)

    class Meta:
        verbose_name = "Арендодатель"
        verbose_name_plural = "Арендодатели"

    def __str__(self) -> str:
        return self.name


class Building(models.Model):
    """Здание: общая площадь — база для расчёта доли арендатора."""

    landlord = models.ForeignKey(
        Landlord,
        verbose_name="Арендодатель",
        on_delete=models.PROTECT,
        related_name="buildings",
        null=True,
        blank=True,
    )
    name = models.CharField("Название", max_length=150)
    address = models.CharField("Адрес", max_length=255)
    total_area = models.DecimalField(
        "Общая площадь, м²",
        max_digits=12,
        decimal_places=2,
        validators=[MinValueValidator(Decimal("0.01"))],
    )
    floors = models.PositiveSmallIntegerField("Этажей", null=True, blank=True)
    built_year = models.PositiveSmallIntegerField("Год постройки", null=True, blank=True)
    plan = models.FileField("План здания", upload_to="plans/buildings/", blank=True)
    comment = models.TextField("Примечание", blank=True)

    class Meta:
        verbose_name = "Здание"
        verbose_name_plural = "Здания"
        ordering = ("name",)

    def __str__(self) -> str:
        return self.name

    @property
    def premises_area(self) -> Decimal:
        """Суммарная площадь помещений, заведённых в карточке здания."""
        return self.premises.aggregate(total=models.Sum("area"))["total"] or Decimal("0")

    @property
    def free_area(self) -> Decimal:
        """Площадь, не занятая действующими договорами."""
        occupied = self.premises.filter(contracts__status="active").aggregate(
            total=models.Sum("contracts__area")
        )["total"] or Decimal("0")
        return self.total_area - occupied


class Premises(models.Model):
    """Помещение внутри здания."""

    building = models.ForeignKey(
        Building, verbose_name="Здание", on_delete=models.CASCADE, related_name="premises"
    )
    number = models.CharField("Номер / название", max_length=64)
    floor = models.IntegerField("Этаж", null=True, blank=True)
    area = models.DecimalField(
        "Площадь, м²",
        max_digits=12,
        decimal_places=2,
        validators=[MinValueValidator(Decimal("0.01"))],
    )
    plan = models.FileField("План помещения", upload_to="plans/premises/", blank=True)
    description = models.TextField("Описание", blank=True)
    is_active = models.BooleanField("Активно", default=True)

    class Meta:
        verbose_name = "Помещение"
        verbose_name_plural = "Помещения"
        ordering = ("building", "number")
        constraints = [
            models.UniqueConstraint(fields=["building", "number"], name="uniq_premises_number"),
        ]

    def __str__(self) -> str:
        return f"{self.building.name}, помещение {self.number}"

    @property
    def area_share_ratio(self) -> Decimal:
        """Доля помещения в общей площади здания (0…1)."""
        if not self.building.total_area:
            return Decimal("0")
        return (self.area / self.building.total_area).quantize(Decimal("0.00000001"))

    @property
    def area_share_percent(self) -> Decimal:
        return (self.area_share_ratio * 100).quantize(Decimal("0.01"))
