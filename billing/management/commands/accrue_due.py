from datetime import datetime

from django.core.management.base import BaseCommand, CommandError
from django.utils import timezone

from billing import services
from billing.models import Accrual


class Command(BaseCommand):
    help = (
        "Начислить аренду по договорам, у которых наступил день начисления. "
        "Повторный запуск безопасен."
    )

    def add_arguments(self, parser):
        parser.add_argument(
            "--date",
            help="Проверить начисления на дату в формате ГГГГ-ММ-ДД (по умолчанию сегодня).",
        )
        parser.add_argument(
            "--dry-run",
            action="store_true",
            help="Только показать, по каким договорам будет начисление, ничего не создавая.",
        )

    def handle(self, *args, **options):
        if options["date"]:
            try:
                today = datetime.strptime(options["date"], "%Y-%m-%d").date()
            except ValueError as exc:
                raise CommandError("Дата указывается в формате ГГГГ-ММ-ДД, например 2026-12-01.") from exc
        else:
            today = timezone.localdate()

        if options["dry_run"]:
            period = services.month_start(today)
            due = services.due_contracts_for(today)
            pending = [
                contract
                for contract in due
                if not Accrual.objects.filter(contract=contract, period=period).exists()
            ]
            self.stdout.write(f"Дата проверки: {today:%d.%m.%Y} (режим проверки)")
            self.stdout.write(f"Будет начислено договоров: {len(pending)}")
            for contract in pending:
                self.stdout.write(
                    f"  ~ договор № {contract.number}: {contract.monthly_rent} ₽ "
                    f"за {period:%m.%Y}, день {contract.accrual_day}"
                )
            return

        created, skipped, errors = services.accrue_due(today)

        self.stdout.write(f"Дата проверки: {today:%d.%m.%Y}")
        self.stdout.write(f"Начислено договоров: {len(created)}")
        for accrual in created:
            self.stdout.write(
                f"  + договор № {accrual.contract.number}: "
                f"{accrual.rent_amount} ₽ за {accrual.period:%m.%Y}"
            )
        if skipped:
            self.stdout.write(f"Уже начислено ранее: {len(skipped)}")
        for error in errors:
            self.stdout.write(self.style.WARNING(f"Пропущено: {error}"))
