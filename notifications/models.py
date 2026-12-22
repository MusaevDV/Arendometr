from django.conf import settings
from django.db import models


class Notification(models.Model):
    """Уведомление пользователя в личном кабинете."""

    class Kind(models.TextChoices):
        ACCRUAL = "accrual", "Начисление"
        DOCUMENT = "document", "Документ"
        READING = "reading", "Показания"
        PAYMENT = "payment", "Оплата"
        SYSTEM = "system", "Система"

    user = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        verbose_name="Пользователь",
        on_delete=models.CASCADE,
        related_name="notifications",
    )
    kind = models.CharField(
        "Тип", max_length=20, choices=Kind.choices, default=Kind.SYSTEM
    )
    title = models.CharField("Заголовок", max_length=255)
    message = models.TextField("Текст", blank=True)
    url = models.CharField("Ссылка", max_length=255, blank=True)
    key = models.CharField(
        "Ключ дедупликации", max_length=255, blank=True, db_index=True
    )
    created_at = models.DateTimeField("Создано", auto_now_add=True)
    read_at = models.DateTimeField("Прочитано", null=True, blank=True)
    email_sent_at = models.DateTimeField("Письмо отправлено", null=True, blank=True)
    max_sent_at = models.DateTimeField("Отправлено в MAX", null=True, blank=True)

    class Meta:
        verbose_name = "Уведомление"
        verbose_name_plural = "Уведомления"
        ordering = ("-created_at", "-pk")
        constraints = [
            models.UniqueConstraint(
                fields=["user", "key"],
                condition=~models.Q(key=""),
                name="uniq_notification_user_key",
            )
        ]

    def __str__(self) -> str:
        return f"{self.user}: {self.title}"

    @property
    def is_read(self) -> bool:
        return self.read_at is not None
