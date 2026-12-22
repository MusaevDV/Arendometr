from django.conf import settings
from django.contrib.auth.models import AbstractUser
from django.db import models

from .permissions import (
    ALL_PERMISSIONS,
    PERMISSION_CODES,
    PERMISSION_LABELS,
    ROLE_DEFAULT_PERMISSIONS,
)


class User(AbstractUser):
    """Пользователь системы: арендодатель или арендатор."""

    class Role(models.TextChoices):
        LANDLORD = "landlord", "Арендодатель"
        TENANT = "tenant", "Арендатор"

    role = models.CharField(
        "Роль", max_length=20, choices=Role.choices, default=Role.LANDLORD
    )
    patronymic = models.CharField("Отчество", max_length=150, blank=True)
    phone = models.CharField("Телефон", max_length=32, blank=True)

    class Meta:
        verbose_name = "Пользователь"
        verbose_name_plural = "Пользователи"

    def __str__(self) -> str:
        return self.display_name

    def get_full_name(self) -> str:
        """ФИО в русском порядке: фамилия, имя, отчество."""
        parts = [
            (self.last_name or "").strip(),
            (self.first_name or "").strip(),
            (self.patronymic or "").strip(),
        ]
        return " ".join(part for part in parts if part) or self.username

    @property
    def display_name(self) -> str:
        """Короткое имя для интерфейса: Фамилия И.О."""
        last_name = (self.last_name or "").strip()
        initials = "".join(
            f"{part[0].upper()}."
            for part in ((self.first_name or "").strip(), (self.patronymic or "").strip())
            if part
        )
        if last_name and initials:
            return f"{last_name} {initials}"
        return self.get_full_name()

    @property
    def is_tenant(self) -> bool:
        return self.role == self.Role.TENANT

    @property
    def is_landlord(self) -> bool:
        return self.role == self.Role.LANDLORD


class OwnerMembership(models.Model):
    """Связь пользователя с контуром собственника.

    Один пользователь относится к одному собственнику; роли и права задаются
    здесь, а доступ к конкретным зданиям — через ``buildings``.
    """

    class Role(models.TextChoices):
        OWNER = "owner", "Владелец"
        BUILDING_MANAGER = "building_manager", "Управляющий зданием"
        MANAGER = "manager", "Менеджер"
        ACCOUNTANT = "accountant", "Бухгалтер"
        VIEWER = "viewer", "Наблюдатель"

    user = models.OneToOneField(
        settings.AUTH_USER_MODEL,
        verbose_name="Пользователь",
        on_delete=models.CASCADE,
        related_name="owner_membership",
    )
    owner = models.ForeignKey(
        "buildings.Landlord",
        verbose_name="Собственник",
        on_delete=models.CASCADE,
        related_name="memberships",
    )
    role = models.CharField(
        "Роль",
        max_length=20,
        choices=Role.choices,
        default=Role.MANAGER,
    )
    buildings = models.ManyToManyField(
        "buildings.Building",
        verbose_name="Доступные здания",
        blank=True,
        related_name="staff_memberships",
    )
    permissions = models.JSONField(
        "Права",
        default=None,
        null=True,
        blank=True,
        help_text="Если пусто — используются права роли по умолчанию",
    )
    created_at = models.DateTimeField("Создано", auto_now_add=True)
    updated_at = models.DateTimeField("Изменено", auto_now=True)

    class Meta:
        verbose_name = "Сотрудник собственника"
        verbose_name_plural = "Сотрудники собственника"
        ordering = ("owner", "user__username")

    def __str__(self) -> str:
        return f"{self.user} — {self.owner} ({self.get_role_display()})"

    @property
    def is_owner(self) -> bool:
        return self.role == self.Role.OWNER

    def effective_permissions(self) -> set[str]:
        if self.is_owner:
            return set(ALL_PERMISSIONS)
        if self.permissions is None:
            return set(ROLE_DEFAULT_PERMISSIONS.get(self.role, ()))
        if not isinstance(self.permissions, (list, tuple, set)):
            return set()
        return {code for code in self.permissions if code in ALL_PERMISSIONS}

    def has_permission(self, code: str) -> bool:
        return code in self.effective_permissions()

    @property
    def permission_labels(self) -> list[str]:
        permissions = self.effective_permissions()
        return [
            PERMISSION_LABELS[code]
            for code in PERMISSION_CODES
            if code in permissions
        ]
