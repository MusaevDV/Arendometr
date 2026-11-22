from django.conf import settings
from django.db import models


class MaxAccount(models.Model):
    max_user_id = models.BigIntegerField("ID пользователя MAX", unique=True)
    user = models.OneToOneField(
        settings.AUTH_USER_MODEL,
        verbose_name="Пользователь",
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name="max_account",
    )
    linked_at = models.DateTimeField("Привязан", null=True, blank=True)
    last_seen_at = models.DateTimeField("Был активен", null=True, blank=True)

    class Meta:
        verbose_name = "MAX-аккаунт"
        verbose_name_plural = "MAX-аккаунты"

    def __str__(self) -> str:
        return f"{self.max_user_id} → {self.user or 'не привязан'}"


class MaxLinkToken(models.Model):
    class Kind(models.TextChoices):
        TENANT = "tenant", "Арендатор"
        EMPLOYEE = "employee", "Сотрудник"
        LANDLORD = "landlord", "Арендодатель"

    token = models.CharField("Токен", max_length=64, unique=True)
    kind = models.CharField("Тип", max_length=20, choices=Kind.choices, default=Kind.TENANT)
    tenant = models.ForeignKey(
        "contracts.Tenant",
        verbose_name="Арендатор",
        null=True,
        blank=True,
        on_delete=models.CASCADE,
        related_name="max_links",
    )
    user = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        verbose_name="Пользователь",
        null=True,
        blank=True,
        on_delete=models.CASCADE,
        related_name="max_links",
    )
    created_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        verbose_name="Создал",
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name="+",
    )
    created_at = models.DateTimeField("Создан", auto_now_add=True)
    expires_at = models.DateTimeField("Действует до")
    used_at = models.DateTimeField("Использован", null=True, blank=True)
    used_by = models.BigIntegerField("MAX user_id", null=True, blank=True)

    class Meta:
        verbose_name = "Ссылка-приглашение"
        verbose_name_plural = "Ссылки-приглашения"
        ordering = ("-created_at",)

    def __str__(self) -> str:
        return f"{self.get_kind_display()}: {self.token[:8]}…"


class MaxState(models.Model):
    """Текущий шаг диалога: переживает перезапуск процесса."""

    max_user_id = models.BigIntegerField("ID пользователя MAX", unique=True)
    state = models.CharField("Состояние", max_length=40, blank=True)
    data = models.JSONField("Данные", default=dict)
    updated_at = models.DateTimeField("Обновлено", auto_now=True)

    class Meta:
        verbose_name = "Состояние диалога"
        verbose_name_plural = "Состояния диалогов"

    def __str__(self) -> str:
        return f"{self.max_user_id}: {self.state or 'idle'}"
