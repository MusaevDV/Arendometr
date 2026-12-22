from django.core.management.base import BaseCommand
from django.utils import timezone

from notifications.services import send_reminders


class Command(BaseCommand):
    help = "Создать напоминания арендаторам о показаниях и просроченной оплате."

    def handle(self, *args, **options):
        created = send_reminders()
        self.stdout.write(f"Создано уведомлений: {len(created)} ({timezone.localdate():%d.%m.%Y}).")
