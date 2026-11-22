from django.contrib.auth.models import AbstractUser
from django.db import models


class User(AbstractUser):
    """Пользователь системы: арендодатель или арендатор."""

    class Role(models.TextChoices):
        LANDLORD = "landlord", "Арендодатель"
        TENANT = "tenant", "Арендатор"

    role = models.CharField(
        "Роль", max_length=20, choices=Role.choices, default=Role.LANDLORD
    )
    phone = models.CharField("Телефон", max_length=32, blank=True)

    class Meta:
        verbose_name = "Пользователь"
        verbose_name_plural = "Пользователи"

    def __str__(self) -> str:
        return self.get_full_name() or self.username

    @property
    def is_tenant(self) -> bool:
        return self.role == self.Role.TENANT

    @property
    def is_landlord(self) -> bool:
        return self.role == self.Role.LANDLORD
