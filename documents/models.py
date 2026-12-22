from django.db import models
from django.utils import timezone


class ClosingDocument(models.Model):
    """Закрывающий документ по начислению (только для ИП и юрлиц)."""

    class Kind(models.TextChoices):
        UPD = "upd", "УПД"
        INVOICE = "invoice", "Счёт на оплату"

    accrual = models.ForeignKey(
        "billing.Accrual", verbose_name="Начисление", on_delete=models.CASCADE, related_name="documents"
    )
    kind = models.CharField("Тип документа", max_length=20, choices=Kind.choices)
    number = models.CharField("Номер", max_length=64)
    doc_date = models.DateField("Дата документа", default=timezone.localdate)
    total_amount = models.DecimalField("Сумма, ₽", max_digits=14, decimal_places=2, default=0)
    vat_amount = models.DecimalField("В том числе НДС, ₽", max_digits=14, decimal_places=2, default=0)
    file = models.FileField("Файл", upload_to="documents/%Y/%m/", blank=True)
    pdf_file = models.FileField("PDF", upload_to="documents/%Y/%m/", blank=True)
    emailed_at = models.DateTimeField("Отправлен на email", null=True, blank=True)
    emailed_to = models.CharField("Адресаты email", max_length=500, blank=True)
    max_sent_at = models.DateTimeField("Отправлен в MAX", null=True, blank=True)
    max_sent_to = models.CharField("Адресаты MAX", max_length=500, blank=True)
    created_at = models.DateTimeField("Создан", auto_now_add=True)

    class Meta:
        verbose_name = "Закрывающий документ"
        verbose_name_plural = "Закрывающие документы"
        ordering = ("-doc_date", "kind")
        constraints = [
            models.UniqueConstraint(fields=["accrual", "kind"], name="uniq_document_kind"),
        ]

    def __str__(self) -> str:
        return f"{self.get_kind_display()} {self.number}"

    @property
    def filename(self) -> str:
        return f"{self.get_kind_display()}-{self.number}.html"

    @property
    def pdf_filename(self) -> str:
        return f"{self.get_kind_display()}-{self.number.replace('/', '_')}.pdf"
