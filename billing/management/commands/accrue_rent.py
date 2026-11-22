from datetime import datetime

from django.core.management.base import BaseCommand, CommandError
from django.utils import timezone

from billing.models import Accrual
from billing.services import build_rent_accrual, month_end, month_start
from contracts.models import Contract


def parse_month(value: str, option: str):
    try:
        return datetime.strptime(value, "%Y-%m").date().replace(day=1)
    except ValueError as exc:
        raise CommandError(
            f"{option} указывается в формате ГГГГ-ММ, например 2026-06."
        ) from exc


class Command(BaseCommand):
    help = (
        "Начислить только аренду помещения за диапазон месяцев (без коммунальных услуг). "
        "Существующие строки оборудования и коммунальных услуг сохраняются."
    )

    def add_arguments(self, parser):
        parser.add_argument(
            "--contract",
            required=True,
            help="Номер договора (например, АР-2026-01) или его id.",
        )
        parser.add_argument(
            "--from",
            dest="period_from",
            help="Первый месяц в формате ГГГГ-ММ. По умолчанию — месяц начала договора.",
        )
        parser.add_argument(
            "--to",
            dest="period_to",
            help="Последний месяц в формате ГГГГ-ММ. По умолчанию — текущий месяц.",
        )
        parser.add_argument(
            "--force",
            action="store_true",
            help="Обновлять даже уже выставленные начисления.",
        )
        parser.add_argument(
            "--dry-run",
            action="store_true",
            help="Только показать, что будет сделано, ничего не записывая.",
        )

    def get_contract(self, value: str) -> Contract:
        contract = None
        if value.isdigit():
            contract = Contract.objects.filter(pk=int(value)).first()
        if contract is None:
            contract = Contract.objects.filter(number=value).first()
        if contract is None:
            raise CommandError(f"Договор «{value}» не найден.")
        return contract

    def handle(self, *args, **options):
        contract = self.get_contract(options["contract"])
        if contract.status != Contract.Status.ACTIVE:
            raise CommandError(f"Договор {contract.number} не действует — начисление не создаётся.")

        start = (
            parse_month(options["period_from"], "--from")
            if options["period_from"]
            else month_start(contract.starts_on)
        )
        end = (
            parse_month(options["period_to"], "--to")
            if options["period_to"]
            else month_start(timezone.localdate())
        )
        if contract.ends_on and end > month_start(contract.ends_on):
            end = month_start(contract.ends_on)
        if start < month_start(contract.starts_on):
            raise CommandError(
                f"Начало периода раньше начала действия договора "
                f"({contract.starts_on:%m.%Y})."
            )
        if start > end:
            raise CommandError("Месяц начала больше месяца окончания.")

        self.stdout.write(
            f"Договор № {contract.number} ({contract.tenant}), "
            f"аренда {contract.monthly_rent} ₽/мес, период {start:%m.%Y}–{end:%m.%Y}"
        )
        if options["dry_run"]:
            self.stdout.write("Режим проверки: изменения не сохраняются.")

        created = updated = skipped = 0
        warnings: list[str] = []
        period = start
        while period <= end:
            exists = Accrual.objects.filter(contract=contract, period=period).exists()
            if options["dry_run"]:
                action = "обновить" if exists else "создать"
                self.stdout.write(f"  ~ {period:%m.%Y}: {action}, {contract.monthly_rent} ₽")
                period = month_end(period)
                continue
            try:
                accrual = build_rent_accrual(contract, period, force=options["force"])
            except ValueError as exc:
                skipped += 1
                self.stdout.write(self.style.WARNING(f"  ! {period:%m.%Y}: {exc}"))
                period = month_end(period)
                continue
            if exists:
                updated += 1
            else:
                created += 1
            self.stdout.write(
                f"  + {period:%m.%Y}: {accrual.rent_amount} ₽, статус {accrual.get_status_display()}"
            )
            if accrual.status == Accrual.Status.ISSUED:
                warnings.append(f"{period:%m.%Y}: начисление выставлено")
            period = month_end(period)

        if not options["dry_run"]:
            self.stdout.write(
                f"Создано: {created}, обновлено: {updated}, пропущено: {skipped}."
            )
        if warnings:
            self.stdout.write(self.style.WARNING(
                "Не забудьте перегенерировать закрывающие документы: " + "; ".join(warnings)
            ))
