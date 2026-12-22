"""Расчёт потребления по счётчикам."""

from decimal import Decimal

from django.utils import timezone

from .models import (
    BuildingMeterReading,
    MeterReading,
    SupplierReadingSubmission,
    UtilityService,
)

SUPPLIER_READING_KINDS = (
    UtilityService.Kind.ELECTRICITY,
    UtilityService.Kind.GAS,
)


class SupplierReadingError(Exception):
    """Нельзя отметить передачу показаний поставщикам."""


def supplier_reading_buildings(building_ids=None):
    """Здания, по которым есть активные услуги электроэнергии или газа."""
    from buildings.models import Building

    queryset = Building.objects.filter(
        services__is_active=True,
        services__kind__in=SUPPLIER_READING_KINDS,
    ).distinct()
    if building_ids is not None:
        queryset = queryset.filter(pk__in=building_ids)
    return queryset


def supplier_submission_map(period, building_ids):
    return {
        submission.building_id: submission
        for submission in (
            SupplierReadingSubmission.objects.filter(
                period=period, building_id__in=building_ids
            )
            .select_related("submitted_by")
            .order_by("pk")
        )
    }


def mark_supplier_readings_submitted(building, period, user):
    """Отметить передачу показаний; повторное нажатие безопасно."""
    from accounts.access import accessible_buildings

    membership = getattr(user, "owner_membership", None)
    if membership is None or not membership.has_permission("metering"):
        raise SupplierReadingError("Нет прав на передачу показаний поставщикам.")
    if not accessible_buildings(membership).filter(pk=building.pk).exists():
        raise SupplierReadingError("Это здание вам недоступно.")

    month = period.replace(day=1)
    submission, _ = SupplierReadingSubmission.objects.get_or_create(
        building=building,
        period=month,
    )
    if submission.submitted_at is not None:
        return submission, False
    submission.submitted_at = timezone.now()
    submission.submitted_by = user
    submission.save(update_fields=["submitted_at", "submitted_by"])
    return submission, True


def reading_for(meter, period):
    """Показание счётчика за конкретный период или None."""
    return MeterReading.objects.filter(meter=meter, period=period).first()


def previous_value(meter, period):
    """База для расчёта: предыдущее показание либо начальные показания счётчика."""
    previous = (
        MeterReading.objects.filter(meter=meter, period__lt=period).order_by("-period").first()
    )
    if previous is not None:
        return previous.value
    return meter.initial_value


def consumption_for(meter, period):
    """Расход по счётчику за период. None — если показаний за период нет."""
    current = reading_for(meter, period)
    if current is None:
        return None
    return current.value - previous_value(meter, period)


def total_consumption(premises, service, period) -> tuple[Decimal, int]:
    """Суммарный расход по всем активным счётчикам помещения.

    Возвращает (количество, сколько счётчиков учтено).
    """
    total = Decimal("0")
    counted = 0
    meters = premises.meters.filter(service=service, is_active=True)
    for meter in meters:
        value = consumption_for(meter, period)
        if value is None:
            continue
        total += value
        counted += 1
    return total, counted


def building_consumption(service, period):
    """Расход по общедомовому счётчику услуги за период.

    None — если счётчика нет, он неактивен или показаний за период нет
    (тогда биллинг использует ручную общую стоимость по зданию).
    """
    meter = getattr(service, "building_meter", None)
    if meter is None or not meter.is_active:
        return None
    reading = BuildingMeterReading.objects.filter(meter=meter, period=period).first()
    if reading is None:
        return None
    return reading.consumption
