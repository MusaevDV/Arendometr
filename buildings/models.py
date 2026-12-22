from decimal import Decimal

from django.core.exceptions import ValidationError
from django.core.validators import FileExtensionValidator, MinValueValidator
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
    corr_account = models.CharField("Корреспондентский счёт", max_length=20, blank=True)
    is_vat_payer = models.BooleanField("Плательщик НДС", default=False)
    signature_image = models.FileField(
        "Факсимиле подписи",
        upload_to="landlords/facsimile/%Y/%m/",
        blank=True,
        validators=[FileExtensionValidator(["png", "jpg", "jpeg", "webp"])],
        help_text="PNG или JPG с прозрачным фоном. Вставляется в счёт и УПД.",
    )
    stamp_image = models.FileField(
        "Факсимиле печати",
        upload_to="landlords/facsimile/%Y/%m/",
        blank=True,
        validators=[FileExtensionValidator(["png", "jpg", "jpeg", "webp"])],
        help_text="PNG или JPG с прозрачным фоном. Вставляется в счёт и УПД.",
    )

    class Meta:
        verbose_name = "Арендодатель"
        verbose_name_plural = "Арендодатели"

    def __str__(self) -> str:
        return self.name


class Building(models.Model):
    """Здание и его паспорт: площади, идентификаторы и база расчёта доли."""

    class ShareBase(models.TextChoices):
        TOTAL_AREA = "total_area", "Общая площадь здания"
        RENTABLE_AREA = "rentable_area", "Площадь, сдаваемая в аренду"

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
    rentable_area = models.DecimalField(
        "Площадь, сдаваемая в аренду, м²",
        max_digits=12,
        decimal_places=2,
        null=True,
        blank=True,
        validators=[MinValueValidator(Decimal("0.01"))],
        help_text="Площадь, фактически предлагаемая в аренду (без технических и общих зон)",
    )
    share_base = models.CharField(
        "База расчёта доли",
        max_length=20,
        choices=ShareBase.choices,
        default=ShareBase.TOTAL_AREA,
        help_text=(
            "От этой площади считается доля арендатора в аренде по доле общей "
            "выручки; для услуг «По площади» используется площадь сдачи."
        ),
    )
    fias_id = models.CharField("Идентификатор ФИАС", max_length=64, blank=True)
    cadastral_number = models.CharField(
        "Кадастровый номер здания", max_length=64, blank=True
    )
    registry_number = models.CharField(
        "Реестровый номер здания", max_length=64, blank=True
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

    def clean(self):
        errors = {}
        if self.share_base == self.ShareBase.RENTABLE_AREA and not self.rentable_area:
            errors["rentable_area"] = (
                "Укажите площадь сдачи, чтобы считать долю от неё."
            )
        if self.rentable_area and self.total_area and self.rentable_area > self.total_area:
            errors["rentable_area"] = "Площадь сдачи не может быть больше общей площади."
        if errors:
            raise ValidationError(errors)

    @property
    def share_base_area(self) -> Decimal:
        """Площадь, от которой считается доля арендатора."""
        if (
            self.share_base == self.ShareBase.RENTABLE_AREA
            and self.rentable_area is not None
        ):
            return self.rentable_area
        return self.total_area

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
        return self.share_base_area - occupied


class Premises(models.Model):
    """Помещение внутри здания."""

    class AreaKind(models.TextChoices):
        RENTABLE = "rentable", "Сдаваемое в аренду"
        COMMON = "common", "Общее помещение"
        PASSAGE = "passage", "Проход / коридор"
        TECHNICAL = "technical", "Техническое помещение"
        OTHER = "other", "Прочее"

    building = models.ForeignKey(
        Building, verbose_name="Здание", on_delete=models.CASCADE, related_name="premises"
    )
    number = models.CharField("Номер / название", max_length=64)
    name = models.CharField("Название помещения", max_length=150, blank=True)
    cadastral_number = models.CharField(
        "Кадастровый номер помещения", max_length=64, blank=True
    )
    purpose = models.CharField("Назначение", max_length=255, blank=True)
    area_kind = models.CharField(
        "Тип площади",
        max_length=20,
        choices=AreaKind.choices,
        default=AreaKind.RENTABLE,
        help_text="Проходы, общие и технические помещения не выбираются для договоров",
    )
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
        label = f"{self.building.name}, помещение {self.number}"
        if self.name:
            label += f" «{self.name}»"
        return label

    def clean(self):
        if (
            self.pk
            and self.area_kind != self.AreaKind.RENTABLE
            and self.contracts.filter(status="active").exists()
        ):
            raise ValidationError(
                "Нельзя сделать помещение общим, проходом или техническим: "
                "по нему есть действующий договор."
            )

    @property
    def area_share_ratio(self) -> Decimal:
        """Доля помещения в выбранной базе расчёта (0…1)."""
        base_area = self.building.share_base_area
        if not base_area:
            return Decimal("0")
        return (self.area / base_area).quantize(Decimal("0.00000001"))

    @property
    def area_share_percent(self) -> Decimal:
        return (self.area_share_ratio * 100).quantize(Decimal("0.01"))


class LandPlot(models.Model):
    """Земельный участок под зданием или рядом с ним."""

    building = models.ForeignKey(
        Building,
        verbose_name="Здание",
        on_delete=models.CASCADE,
        related_name="land_plots",
    )
    name = models.CharField("Название участка", max_length=150, blank=True)
    cadastral_number = models.CharField(
        "Кадастровый номер участка", max_length=64, blank=True
    )
    registry_number = models.CharField(
        "Реестровый номер участка", max_length=64, blank=True
    )
    area = models.DecimalField(
        "Площадь участка, м²",
        max_digits=12,
        decimal_places=2,
        validators=[MinValueValidator(Decimal("0.01"))],
    )
    note = models.TextField("Примечание", blank=True)

    class Meta:
        verbose_name = "Земельный участок"
        verbose_name_plural = "Земельные участки"
        ordering = ("building", "name", "pk")

    def __str__(self) -> str:
        label = self.name or self.cadastral_number or f"участок #{self.pk}"
        return f"{label} ({self.building.name})"


class BuildingDocument(models.Model):
    """Документ паспорта объекта: выписка, договор, технический план и т. п."""

    class Kind(models.TextChoices):
        EGRN = "egrn", "Выписка ЕГРН"
        LAND = "land", "Документ на земельный участок"
        POWER = "power", "Договор энергоснабжения"
        GAS = "gas", "Договор газоснабжения"
        TECH_PLAN = "tech_plan", "Технический план"
        OTHER = "other", "Прочее"

    building = models.ForeignKey(
        Building,
        verbose_name="Здание",
        on_delete=models.CASCADE,
        related_name="documents",
    )
    land_plot = models.ForeignKey(
        LandPlot,
        verbose_name="Земельный участок",
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="documents",
    )
    kind = models.CharField("Тип документа", max_length=20, choices=Kind.choices)
    title = models.CharField("Название документа", max_length=255)
    number = models.CharField("Номер документа", max_length=100, blank=True)
    issued_on = models.DateField("Дата выдачи", null=True, blank=True)
    valid_until = models.DateField("Действует до", null=True, blank=True)
    file = models.FileField(
        "Файл документа",
        upload_to="building_documents/%Y/",
        blank=True,
        validators=[
            FileExtensionValidator(
                ["pdf", "jpg", "jpeg", "png", "doc", "docx", "xls", "xlsx"]
            )
        ],
        help_text="PDF или скан; можно загрузить позже.",
    )
    note = models.TextField("Примечание", blank=True)
    created_at = models.DateTimeField("Создан", auto_now_add=True)

    class Meta:
        verbose_name = "Документ объекта"
        verbose_name_plural = "Документы объекта"
        ordering = ("building", "kind", "title", "pk")

    def __str__(self) -> str:
        return f"{self.title} — {self.building.name}"

    def clean(self):
        errors = {}
        if (
            self.land_plot_id
            and self.land_plot.building_id != self.building_id
        ):
            errors["land_plot"] = "Земельный участок относится к другому зданию."
        if self.issued_on and self.valid_until and self.valid_until < self.issued_on:
            errors["valid_until"] = "Дата окончания не может быть раньше даты выдачи."
        if errors:
            raise ValidationError(errors)
