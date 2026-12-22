from decimal import Decimal

from django.core.exceptions import ValidationError
from django.core.validators import MinValueValidator
from django.db import models
from django.utils import timezone

MONEY = Decimal("0.01")


class Equipment(models.Model):
    """Оборудование, которое арендодатель может передавать вместе с помещением.

    Например, кофемашина, принтер, кондиционер. Единица учёта — один
    инвентарный объект; количество в договоре задаётся отдельно.
    """

    name = models.CharField("Название", max_length=150)
    owner = models.ForeignKey(
        "buildings.Landlord",
        verbose_name="Собственник",
        on_delete=models.PROTECT,
        related_name="equipment",
        null=True,
        blank=True,
        help_text="Контур собственника, которому принадлежит оборудование",
    )
    category = models.CharField("Категория", max_length=80, blank=True)
    inventory_number = models.CharField("Инвентарный номер", max_length=64, blank=True)
    serial_number = models.CharField("Серийный номер", max_length=64, blank=True)
    purchase_price = models.DecimalField(
        "Стоимость, ₽", max_digits=14, decimal_places=2, default=Decimal("0")
    )
    monthly_rate = models.DecimalField(
        "Аренда, ₽/мес", max_digits=12, decimal_places=2, default=Decimal("0"),
        help_text="Ставка по умолчанию для новых договоров",
    )
    note = models.TextField("Примечание", blank=True)
    is_archived = models.BooleanField("В архиве", default=False, db_index=True)
    archived_at = models.DateTimeField("Архивировано", null=True, blank=True)
    created_at = models.DateTimeField("Создано", auto_now_add=True)
    updated_at = models.DateTimeField("Изменено", auto_now=True)

    class Meta:
        verbose_name = "Оборудование"
        verbose_name_plural = "Оборудование"
        ordering = ("name",)

    def __str__(self) -> str:
        if self.inventory_number:
            return f"{self.name} (инв. {self.inventory_number})"
        return self.name

    @property
    def active_lease(self) -> "ContractEquipment | None":
        """Действующая привязка к договору, если оборудование сейчас в аренде."""
        return (
            self.contract_items.filter(is_active=True, contract__status="active")
            .select_related("contract", "contract__tenant")
            .first()
        )

    @property
    def is_rented(self) -> bool:
        return self.active_lease is not None

    def archive(self):
        self.is_archived = True
        self.archived_at = timezone.now()
        self.save(update_fields=["is_archived", "archived_at", "updated_at"])

    def restore(self):
        self.is_archived = False
        self.archived_at = None
        self.save(update_fields=["is_archived", "archived_at", "updated_at"])


class ContractEquipment(models.Model):
    """Строка договора: какое оборудование и по какой ставке передаётся арендатору."""

    contract = models.ForeignKey(
        "contracts.Contract",
        verbose_name="Договор",
        on_delete=models.CASCADE,
        related_name="equipment_items",
    )
    equipment = models.ForeignKey(
        Equipment,
        verbose_name="Оборудование",
        on_delete=models.PROTECT,
        related_name="contract_items",
    )
    quantity = models.PositiveSmallIntegerField(
        "Количество", default=1, validators=[MinValueValidator(1)]
    )
    monthly_rate = models.DecimalField(
        "Аренда, ₽/мес за ед.", max_digits=12, decimal_places=2, default=Decimal("0"),
        help_text="Если оставить 0 — подставится ставка из карточки оборудования",
    )
    starts_on = models.DateField(
        "Начало аренды оборудования", default=timezone.localdate,
        help_text="С какого месяца оборудование начинает попадать в начисления",
    )
    ends_on = models.DateField(
        "Окончание аренды оборудования", null=True, blank=True,
        help_text="Можно оставить пустым, если срок не определён",
    )
    is_active = models.BooleanField(
        "В аренде", default=True,
        help_text="Снимите галочку, когда оборудование вернули: в следующие начисления оно не попадёт",
    )
    note = models.CharField("Примечание", max_length=255, blank=True)
    created_at = models.DateTimeField("Создано", auto_now_add=True)

    class Meta:
        verbose_name = "Оборудование в договоре"
        verbose_name_plural = "Оборудование в договорах"
        ordering = ("equipment__name",)
        constraints = [
            models.UniqueConstraint(
                fields=["contract", "equipment"], name="uniq_contract_equipment"
            ),
        ]

    def __str__(self) -> str:
        return f"{self.equipment} × {self.quantity} — {self.contract}"

    def clean(self):
        super().clean()
        errors = {}
        if self.ends_on and self.starts_on and self.ends_on < self.starts_on:
            errors["ends_on"] = "Окончание аренды не может быть раньше начала."
        if self.is_active and self.equipment_id:
            busy = (
                ContractEquipment.objects.filter(
                    equipment_id=self.equipment_id,
                    is_active=True,
                    contract__status="active",
                )
                .exclude(pk=self.pk)
                .exists()
            )
            if busy:
                errors["equipment"] = (
                    "Это оборудование уже передано по другому действующему договору."
                )
        if errors:
            raise ValidationError(errors)

    def save(self, *args, **kwargs):
        if not self.monthly_rate and self.equipment_id:
            self.monthly_rate = self.equipment.monthly_rate
        super().save(*args, **kwargs)

    @property
    def monthly_amount(self) -> Decimal:
        return (self.quantity * self.monthly_rate).quantize(MONEY)
