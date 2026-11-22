"""Расчёт потребления по счётчикам."""

from decimal import Decimal

from .models import BuildingMeterReading, MeterReading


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
