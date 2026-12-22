"""Планировщик автоматических начислений аренды.

Запускается отдельным процессом в docker compose (сервис `scheduler`).
Раз в минуту проверяет, не наступил ли у какого-либо договора день начисления,
и создаёт начисление за текущий месяц. Повторные проверки безопасны.
"""

import signal
import time

from django.core.management.base import BaseCommand
from django.db import close_old_connections
from django.utils import timezone

from billing import services
from notifications.services import send_reminders


class Command(BaseCommand):
    help = "Постоянно проверять наступления дня начисления и создавать начисления."

    def add_arguments(self, parser):
        parser.add_argument(
            "--interval",
            type=int,
            default=60,
            help="Интервал проверки в секундах (по умолчанию 60).",
        )
        parser.add_argument(
            "--once",
            action="store_true",
            help="Выполнить одну проверку и выйти (для отладки).",
        )

    def handle(self, *args, **options):
        interval = max(options["interval"], 5)
        stop = False
        last_reminders_date = None

        def request_stop(signum, frame):  # noqa: ARG001 - сигнатура обработчика
            nonlocal stop
            stop = True

        signal.signal(signal.SIGTERM, request_stop)
        signal.signal(signal.SIGINT, request_stop)

        self.stdout.write(
            f"Планировщик начислений запущен, интервал {interval} с, "
            f"часовой пояс {timezone.get_current_timezone_name()}."
        )

        while not stop:
            close_old_connections()
            try:
                created, _skipped, errors = services.accrue_due()
            except Exception as exc:  # noqa: BLE001 - планировщик не должен падать
                self.stderr.write(f"Ошибка проверки начислений: {exc}")
            else:
                for accrual in created:
                    self.stdout.write(
                        f"Начислено: договор № {accrual.contract.number}, "
                        f"{accrual.rent_amount} ₽ за {accrual.period:%m.%Y}"
                    )
                for error in errors:
                    self.stderr.write(f"Пропущено: {error}")

            today = timezone.localdate()
            if last_reminders_date != today:
                try:
                    reminders = send_reminders(today)
                except Exception as exc:  # noqa: BLE001 - планировщик не должен падать
                    self.stderr.write(f"Ошибка напоминаний: {exc}")
                else:
                    if reminders:
                        self.stdout.write(f"Создано уведомлений: {len(reminders)}")
                last_reminders_date = today

            if options["once"]:
                break

            # Спим короткими шагами, чтобы быстро реагировать на остановку контейнера.
            waited = 0
            while waited < interval and not stop:
                time.sleep(1)
                waited += 1

        self.stdout.write("Планировщик начислений остановлен.")
