"""Расчёт ежемесячных начислений.

Правила:
* аренда — площадь × ставка ₽/м² либо доля площади × общая аренда здания;
* услуги с распределением «по счётчику» — расход × тариф;
* услуги с распределением «по доле площади» — общая стоимость по зданию ×
  коэффициент занимаемой площади (площадь договора / общая площадь здания).
"""

from datetime import date
from decimal import Decimal

from django.db import transaction
from django.db.models import Q
from django.utils import timezone

from contracts.models import Contract
from metering.models import ServiceCharge, UtilityService
from metering.services import building_consumption, total_consumption

from .models import Accrual, AccrualLine

MONEY = Decimal("0.01")
PERCENT = Decimal("0.001")


def month_start(value: date | None = None) -> date:
    value = value or timezone.localdate()
    return value.replace(day=1)


def month_end(period: date) -> date:
    if period.month == 12:
        return period.replace(year=period.year + 1, month=1, day=1)
    return period.replace(month=period.month + 1, day=1)


def add_rent_line(accrual: Accrual) -> AccrualLine:
    contract = accrual.contract
    premises = contract.premises
    if contract.rent_basis == Contract.RentBasis.FIXED:
        quantity = Decimal("1")
        unit_price = contract.fixed_rent_amount
        description = f"Аренда помещения {premises.number} за месяц (фиксированная плата)"
        unit = "мес."
    elif contract.rent_basis == Contract.RentBasis.SHARE_OF_TOTAL:
        quantity = (contract.share_ratio * 100).quantize(PERCENT)
        unit_price = (contract.building_total_rent / 100).quantize(Decimal("0.0001"))
        description = (
            f"Аренда помещения {premises.number} "
            f"(доля {contract.share_percent}% от общей аренды здания)"
        )
        unit = "%"
    else:
        quantity = contract.area
        unit_price = contract.rent_rate
        description = f"Аренда помещения {premises.number}, {contract.area} м²"
        unit = "м²"
    return AccrualLine.objects.create(
        accrual=accrual,
        kind=AccrualLine.Kind.RENT,
        description=description,
        quantity=quantity,
        unit=unit,
        unit_price=unit_price,
        amount=contract.monthly_rent,
    )


def _equipment_lines(accrual: Accrual) -> list[AccrualLine]:
    """Строки аренды оборудования, привязанного к договору."""
    lines: list[AccrualLine] = []
    period = accrual.period
    items = (
        accrual.contract.equipment_items.filter(
            is_active=True, starts_on__lt=month_end(period)
        )
        .filter(Q(ends_on__isnull=True) | Q(ends_on__gte=period))
        .select_related("equipment")
        .order_by("equipment__name")
    )
    for item in items:
        amount = item.monthly_amount
        if amount == 0:
            continue
        description = f"Аренда оборудования: {item.equipment.name}"
        if item.equipment.inventory_number:
            description += f" (инв. {item.equipment.inventory_number})"
        lines.append(
            AccrualLine.objects.create(
                accrual=accrual,
                kind=AccrualLine.Kind.EQUIPMENT,
                equipment=item.equipment,
                description=description,
                quantity=item.quantity,
                unit="шт.",
                unit_price=item.monthly_rate,
                amount=amount,
            )
        )
    return lines


def _utility_lines(accrual: Accrual) -> list[AccrualLine]:
    contract = accrual.contract
    share = contract.share_ratio
    lines: list[AccrualLine] = []

    services = UtilityService.objects.filter(
        building=contract.premises.building, is_active=True
    ).order_by("kind", "name")

    for service in services:
        if service.allocation == UtilityService.Allocation.METER:
            quantity, counted = total_consumption(contract.premises, service, accrual.period)
            if not counted:
                continue
            amount = (quantity * service.tariff).quantize(MONEY)
            if amount == 0:
                continue
            lines.append(
                AccrualLine.objects.create(
                    accrual=accrual,
                    kind=AccrualLine.Kind.UTILITY,
                    service=service,
                    description=f"{service.name} — по счётчику",
                    quantity=quantity,
                    unit=service.unit,
                    unit_price=service.tariff,
                    amount=amount,
                )
            )
        else:
            # 1) общедомовой счётчик: расход × тариф = стоимость по зданию;
            # 2) иначе — ручная общая стоимость (например, счёт теплосети).
            consumption = building_consumption(service, accrual.period)
            detail = ""
            if consumption is not None and service.tariff:
                total_cost = (consumption * service.tariff).quantize(MONEY)
                detail = f" ({consumption} {service.unit} по общедомовому счётчику)"
            else:
                charge = ServiceCharge.objects.filter(
                    service=service, period=accrual.period
                ).first()
                if charge is None or not charge.amount:
                    continue
                total_cost = charge.amount
            amount = (total_cost * share).quantize(MONEY)
            if amount == 0:
                continue
            lines.append(
                AccrualLine.objects.create(
                    accrual=accrual,
                    kind=AccrualLine.Kind.UTILITY,
                    service=service,
                    description=(
                        f"{service.name} — {contract.share_percent}% "
                        f"от {total_cost} ₽{detail}"
                    ),
                    quantity=(share * 100).quantize(PERCENT),
                    unit="%",
                    unit_price=(total_cost / 100).quantize(Decimal("0.0001")),
                    amount=amount,
                )
            )
    return lines


@transaction.atomic
def build_accrual(contract: Contract, period: date, *, force: bool = False) -> Accrual:
    """Сформировать (или пересчитать) начисление по договору за месяц."""
    period = month_start(period)
    accrual, _ = Accrual.objects.select_for_update().get_or_create(
        contract=contract,
        period=period,
        defaults={"area_share": contract.share_ratio},
    )
    if accrual.status == Accrual.Status.ISSUED and not force:
        raise ValueError(
            f"Начисление по договору {contract.number} за {period:%m.%Y} уже выставлено"
        )

    accrual.area_share = contract.share_ratio
    accrual.lines.all().delete()
    accrual.save(update_fields=["area_share"])

    add_rent_line(accrual)
    _equipment_lines(accrual)
    _utility_lines(accrual)
    accrual.recalc_totals()
    return accrual


@transaction.atomic
def build_rent_accrual(contract: Contract, period: date, *, force: bool = False) -> Accrual:
    """Сформировать/обновить только строку аренды помещения за месяц.

    Коммунальные услуги и оборудование не трогаются: их можно ввести отдельно
    или пересчитать полным ``build_accrual``. Удобно для начисления аренды
    задним числом с начала действия договора.
    """
    period = month_start(period)
    if contract.monthly_rent <= 0:
        raise ValueError(f"У договора {contract.number} не указана арендная плата")

    accrual, _ = Accrual.objects.select_for_update().get_or_create(
        contract=contract,
        period=period,
        defaults={"area_share": contract.share_ratio},
    )
    if accrual.status == Accrual.Status.ISSUED and not force:
        raise ValueError(
            f"Начисление по договору {contract.number} за {period:%m.%Y} уже выставлено"
        )

    accrual.area_share = contract.share_ratio
    accrual.save(update_fields=["area_share"])
    accrual.lines.filter(kind=AccrualLine.Kind.RENT).delete()
    add_rent_line(accrual)
    accrual.recalc_totals()
    return accrual


def active_contracts_for(period: date, *, building_ids=None):
    period = month_start(period)
    contracts = Contract.objects.filter(
        status=Contract.Status.ACTIVE,
        starts_on__lt=month_end(period),
    ).filter(Q(ends_on__isnull=True) | Q(ends_on__gte=period))
    if building_ids is not None:
        contracts = contracts.filter(premises__building_id__in=building_ids)
    return contracts


def build_month(
    period: date, *, force: bool = False, building_ids=None
) -> tuple[list[Accrual], list[str]]:
    """Начислить за месяц по всем действующим договорам."""
    period = month_start(period)
    accruals: list[Accrual] = []
    errors: list[str] = []
    for contract in active_contracts_for(period, building_ids=building_ids).select_related(
        "tenant", "premises"
    ):
        try:
            accruals.append(build_accrual(contract, period, force=force))
        except ValueError as exc:
            errors.append(str(exc))
    return accruals, errors


def due_contracts_for(today: date | None = None):
    """Действующие договоры, у которых наступил день начисления в текущем месяце."""
    today = today or timezone.localdate()
    period = month_start(today)
    return active_contracts_for(period).filter(
        accrual_day__lte=today.day,
        starts_on__lte=today,
    )


def accrue_due(today: date | None = None) -> tuple[list[Accrual], list[Contract], list[str]]:
    """Начислить аренду по договорам, у которых наступил день начисления.

    Запускается планировщиком ежедневно (а также может вызываться вручную).
    Повторные запуски безопасны: если начисление за месяц уже есть, договор
    пропускается. Начисление создаётся черновиком — арендодатель позже добавляет
    коммунальные услуги и выставляет документы.

    Возвращает (созданные начисления, пропущенные договоры, ошибки).
    """
    today = today or timezone.localdate()
    period = month_start(today)
    created: list[Accrual] = []
    skipped: list[Contract] = []
    errors: list[str] = []

    for contract in due_contracts_for(today).select_related(
        "tenant", "premises", "premises__building"
    ):
        if Accrual.objects.filter(contract=contract, period=period).exists():
            skipped.append(contract)
            continue
        try:
            accrual = build_accrual(contract, period)
        except ValueError as exc:
            errors.append(f"Договор № {contract.number}: {exc}")
            continue
        accrual.note = f"Аренда за {period:%m.%Y} начислена автоматически"
        accrual.save(update_fields=["note"])
        created.append(accrual)

    return created, skipped, errors
