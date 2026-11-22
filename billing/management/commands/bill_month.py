from datetime import datetime, timedelta

from django.core.management.base import BaseCommand, CommandError

from billing.services import build_month, month_start
from documents.services import build_documents


class Command(BaseCommand):
    help = "Сформировать начисления по всем действующим договорам за месяц."

    def add_arguments(self, parser):
        parser.add_argument(
            "--period",
            help="Месяц в формате ГГГГ-ММ. По умолчанию — предыдущий месяц.",
        )
        parser.add_argument(
            "--issue",
            action="store_true",
            help="Сразу выставить начисления и сформировать закрывающие документы (для ИП и юрлиц).",
        )
        parser.add_argument(
            "--force",
            action="store_true",
            help="Пересчитать даже уже выставленные начисления.",
        )

    def handle(self, *args, **options):
        if options["period"]:
            try:
                period = datetime.strptime(options["period"], "%Y-%m").date()
            except ValueError as exc:
                raise CommandError("Период указывается в формате ГГГГ-ММ, например 2026-11.") from exc
        else:
            period = month_start(month_start() - timedelta(days=1))

        period = month_start(period)
        accruals, errors = build_month(period, force=options["force"])

        documents = 0
        if options["issue"]:
            for accrual in accruals:
                accrual.issue()
                documents += len(build_documents(accrual))

        self.stdout.write(f"Период: {period:%m.%Y}")
        self.stdout.write(f"Начислений сформировано: {len(accruals)}")
        if options["issue"]:
            self.stdout.write(f"Документов сформировано: {documents}")
        for error in errors:
            self.stdout.write(self.style.WARNING(f"Пропущено: {error}"))
