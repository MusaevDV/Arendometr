"""Демонстрационные данные: одно здание, три арендатора (ООО, ИП, физлицо).

Запуск: python manage.py seed_demo
Повторный запуск безопасен — данные ищутся по уникальным ключам.
"""

from datetime import date, timedelta
from decimal import Decimal

from django.contrib.auth import get_user_model
from django.core.management.base import BaseCommand
from django.db import transaction

from accounts.models import OwnerMembership
from billing.models import Payment
from billing.services import build_month, month_start
from buildings.models import Building, Landlord, Premises
from contracts.models import Contract, Tenant, TenantMembership
from documents.services import build_documents
from metering.models import (
    BuildingMeter,
    BuildingMeterReading,
    Meter,
    MeterReading,
    ServiceCharge,
    UtilityService,
)

User = get_user_model()

DEMO_PASSWORD = "demo12345"


def prev_month(value: date) -> date:
    return month_start(value - timedelta(days=1))


class Command(BaseCommand):
    help = "Создать демонстрационные данные «Арендометра»."

    @transaction.atomic
    def handle(self, *args, **options):
        landlord, _ = Landlord.objects.get_or_create(
            inn="770123456789",
            defaults={
                "kind": Landlord.Kind.IP,
                "name": "ИП Смирнов Алексей Петрович",
                "ogrnip": "321770000123456",
                "legal_address": "г. Москва, ул. Лесная, д. 10",
                "phone": "+7 495 000-00-00",
                "email": "rent@example.com",
                "bank_name": "АО «Банк»",
                "bik": "044525225",
                "account": "40802810100000012345",
                "is_vat_payer": False,
            },
        )

        building, _ = Building.objects.get_or_create(
            name="Бизнес-центр «Меридиан»",
            defaults={
                "landlord": landlord,
                "address": "г. Москва, ул. Лесная, д. 10",
                "total_area": Decimal("1200.00"),
                "floors": 4,
                "built_year": 2018,
            },
        )

        electricity, _ = UtilityService.objects.get_or_create(
            building=building,
            name="Электроэнергия",
            defaults={
                "kind": UtilityService.Kind.ELECTRICITY,
                "allocation": UtilityService.Allocation.METER,
                "unit": "кВт·ч",
                "tariff": Decimal("7.5000"),
            },
        )
        heating, _ = UtilityService.objects.get_or_create(
            building=building,
            name="Отопление",
            defaults={
                "kind": UtilityService.Kind.HEATING,
                "allocation": UtilityService.Allocation.AREA_SHARE,
                "unit": "Гкал",
            },
        )

        gas, _ = UtilityService.objects.get_or_create(
            building=building,
            name="Газ",
            defaults={
                "kind": UtilityService.Kind.GAS,
                "allocation": UtilityService.Allocation.AREA_SHARE,
                "unit": "м³",
                "tariff": Decimal("8.5000"),
            },
        )
        building_gas_meter, _ = BuildingMeter.objects.get_or_create(
            service=gas,
            defaults={"serial_number": "Г-0001", "initial_value": Decimal("0.000")},
        )

        premises_data = [
            ("101", 2, Decimal("85.00")),
            ("102", 2, Decimal("120.00")),
            ("103", 3, Decimal("60.00")),
        ]
        premises = {}
        for number, floor, area in premises_data:
            obj, _ = Premises.objects.get_or_create(
                building=building, number=number, defaults={"floor": floor, "area": area}
            )
            premises[number] = obj

        tenants_data = [
            ("llc", "Ромашка", "ООО «Ромашка»", "7701234567", "770101001", "101"),
            ("ip", "Петров Пётр Петрович", "ИП Петров П.П.", "770987654321", "", "102"),
            ("individual", "Иванов Иван Иванович", "Иванов И.И.", "", "", "103"),
        ]
        rates = {"101": Decimal("900.00"), "102": Decimal("800.00"), "103": Decimal("750.00")}
        contracts = {}
        for index, (kind, name, short, inn, kpp, room) in enumerate(tenants_data, start=1):
            tenant, _ = Tenant.objects.get_or_create(
                name=name,
                defaults={
                    "owner": landlord,
                    "kind": kind,
                    "short_name": short,
                    "inn": inn,
                    "kpp": kpp,
                    "phone": f"+7 900 000-00-0{index}",
                    "email": f"tenant{index}@example.com",
                },
            )
            username = f"tenant{index}"
            user, created = User.objects.get_or_create(
                username=username,
                defaults={
                    "role": User.Role.TENANT,
                    "first_name": short.split(" ")[0],
                    "email": f"tenant{index}@example.com",
                },
            )
            if created:
                user.set_password(DEMO_PASSWORD)
                user.save()
            if tenant.user_id != user.id:
                tenant.user = user
                tenant.save(update_fields=["user"])
            TenantMembership.objects.get_or_create(
                user=user,
                defaults={
                    "tenant": tenant,
                    "role": TenantMembership.Role.DIRECTOR,
                    "is_primary": True,
                    "phone": tenant.phone,
                },
            )

            contract, _ = Contract.objects.get_or_create(
                number=f"АР-2026-{index:02d}",
                defaults={
                    "tenant": tenant,
                    "premises": premises[room],
                    "area": premises[room].area,
                    "signed_on": date(2026, 1, 15),
                    "starts_on": date(2026, 2, 1),
                    "rent_basis": Contract.RentBasis.AREA_RATE,
                    "rent_rate": rates[room],
                    "payment_day": 10,
                },
            )
            contracts[room] = contract

        period = prev_month(date.today())
        before = prev_month(period)

        for room, contract in contracts.items():
            meter, _ = Meter.objects.get_or_create(
                premises=contract.premises,
                service=electricity,
                serial_number=f"E-{room}",
                defaults={"initial_value": Decimal("1000.000")},
            )
            for reading_period, value in ((before, Decimal("1500.000")), (period, Decimal("2150.000"))):
                MeterReading.objects.get_or_create(
                    meter=meter,
                    period=reading_period,
                    defaults={"value": value, "taken_on": reading_period.replace(day=28)},
                )

        for reading_period, value in (
            (before, Decimal("5000.000")),
            (period, Decimal("5300.000")),
        ):
            BuildingMeterReading.objects.get_or_create(
                meter=building_gas_meter,
                period=reading_period,
                defaults={"value": value, "taken_on": reading_period.replace(day=28)},
            )

        ServiceCharge.objects.get_or_create(
            service=heating,
            period=period,
            defaults={"amount": Decimal("120000.00"), "comment": "Счёт теплоснабжающей организации"},
        )

        accruals, _ = build_month(period)
        documents = 0
        for accrual in accruals:
            accrual.issue()
            documents += len(build_documents(accrual))

        first = contracts["101"]
        Payment.objects.get_or_create(
            contract=first,
            paid_on=period.replace(day=15),
            defaults={"amount": Decimal("10000.00"), "purpose": "Частичная оплата"},
        )

        admin_user, created = User.objects.get_or_create(
            username="admin",
            defaults={
                "role": User.Role.LANDLORD,
                "is_staff": True,
                "is_superuser": True,
                "email": "admin@example.com",
            },
        )
        if created:
            admin_user.set_password(DEMO_PASSWORD)
            admin_user.save()
        OwnerMembership.objects.get_or_create(
            user=admin_user,
            defaults={"owner": landlord, "role": OwnerMembership.Role.OWNER},
        )

        self.stdout.write(self.style.SUCCESS("Демо-данные готовы."))
        self.stdout.write(f"Здание: {building.name}, помещений: {len(premises)}")
        self.stdout.write(f"Договоров: {len(contracts)}, начислений: {len(accruals)}, документов: {documents}")
        self.stdout.write(f"Админ: admin / {DEMO_PASSWORD}")
        self.stdout.write(f"Арендаторы: tenant1, tenant2, tenant3 / {DEMO_PASSWORD}")
