import tempfile
from datetime import date
from decimal import Decimal

from django.contrib.auth import get_user_model
from django.test import TestCase, override_settings
from django.urls import reverse

from billing.models import Accrual, AccrualLine, Payment
from billing.services import build_accrual
from buildings.models import Building, Landlord, Premises
from contracts.models import Contract, Tenant
from documents.models import ClosingDocument
from metering.models import (
    BuildingMeter,
    BuildingMeterReading,
    Meter,
    MeterReading,
    UtilityService,
)

PERIOD = date(2026, 11, 1)
PREV = date(2026, 10, 1)


@override_settings(MEDIA_ROOT=tempfile.mkdtemp())
class ManageBase(TestCase):
    @classmethod
    def setUpTestData(cls):
        User = get_user_model()
        cls.landlord_user = User.objects.create_user(
            username="owner", password="pass12345", role=User.Role.LANDLORD
        )
        cls.tenant_user = User.objects.create_user(
            username="tenant", password="pass12345", role=User.Role.TENANT
        )
        landlord = Landlord.objects.create(
            kind=Landlord.Kind.IP, name="ИП Смирнов", inn="770123456789"
        )
        cls.building = Building.objects.create(
            landlord=landlord, name="БЦ «Меридиан»", address="Москва",
            total_area=Decimal("1000.00"),
        )
        cls.premises = Premises.objects.create(
            building=cls.building, number="101", area=Decimal("100.00")
        )
        cls.electricity = UtilityService.objects.create(
            building=cls.building, kind=UtilityService.Kind.ELECTRICITY,
            name="Электроэнергия", allocation=UtilityService.Allocation.METER,
            unit="кВт·ч", tariff=Decimal("5.0000"),
        )
        cls.gas = UtilityService.objects.create(
            building=cls.building, kind=UtilityService.Kind.GAS,
            name="Газ", allocation=UtilityService.Allocation.AREA_SHARE,
            unit="м³", tariff=Decimal("8.5000"),
        )
        cls.meter = Meter.objects.create(
            premises=cls.premises, service=cls.electricity,
            serial_number="E-1", initial_value=Decimal("100"),
        )
        cls.gas_meter = BuildingMeter.objects.create(
            service=cls.gas, serial_number="G-1", initial_value=Decimal("0")
        )
        MeterReading.objects.create(meter=cls.meter, period=PREV, value=Decimal("1000"))
        BuildingMeterReading.objects.create(
            meter=cls.gas_meter, period=PREV, value=Decimal("1000")
        )

        cls.tenant = Tenant.objects.create(kind=Tenant.Kind.IP, name="Петров")
        cls.tenant.user = cls.tenant_user
        cls.tenant.save(update_fields=["user"])
        cls.contract = Contract.objects.create(
            number="1", signed_on=date(2026, 1, 1), starts_on=date(2026, 1, 1),
            tenant=cls.tenant, premises=cls.premises, area=Decimal("100.00"),
            rent_rate=Decimal("1000.00"), accrual_day=5,
        )


class ManageAccessTests(ManageBase):
    def test_anonymous_redirected_to_login(self):
        response = self.client.get(reverse("manage:dashboard"))
        self.assertEqual(response.status_code, 302)
        self.assertIn("login", response.url)

    def test_tenant_redirected_to_portal(self):
        self.client.force_login(self.tenant_user)
        response = self.client.get(reverse("manage:dashboard"))
        self.assertRedirects(response, reverse("portal:dashboard"))

    def test_landlord_opens_dashboard(self):
        self.client.force_login(self.landlord_user)
        response = self.client.get(reverse("manage:dashboard"))
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "Панель управления")
        self.assertContains(response, "Занято площади")


class ReadingsTests(ManageBase):
    def test_page_lists_individual_and_building_meters(self):
        self.client.force_login(self.landlord_user)
        response = self.client.get(reverse("manage:readings"), {"period": "2026-11"})
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "Электроэнергия")
        self.assertContains(response, "Газ")
        self.assertContains(response, "Общедомовые счётчики")

    def test_bulk_save_both_meters(self):
        self.client.force_login(self.landlord_user)
        response = self.client.post(
            reverse("manage:readings"),
            {
                "period": "2026-11",
                "kind": "all",
                f"meter_{self.meter.pk}": "1200",
                f"bmeter_{self.gas_meter.pk}": "1300",
            },
        )
        self.assertEqual(response.status_code, 302)
        self.assertEqual(
            MeterReading.objects.get(meter=self.meter, period=PERIOD).value,
            Decimal("1200"),
        )
        self.assertEqual(
            BuildingMeterReading.objects.get(meter=self.gas_meter, period=PERIOD).value,
            Decimal("1300"),
        )

    def test_value_lower_than_previous_is_rejected(self):
        self.client.force_login(self.landlord_user)
        response = self.client.post(
            reverse("manage:readings"),
            {
                "period": "2026-11",
                "kind": "all",
                f"meter_{self.meter.pk}": "900",
            },
            follow=True,
        )
        self.assertContains(response, "меньше предыдущего")
        self.assertFalse(MeterReading.objects.filter(period=PERIOD).exists())

    def test_filter_by_gas(self):
        self.client.force_login(self.landlord_user)
        response = self.client.get(reverse("manage:readings"), {"period": "2026-11", "kind": "gas"})
        self.assertContains(response, "Газ")
        self.assertNotContains(response, "Индивидуальные счётчики")


class AccrualTests(ManageBase):
    def test_manual_accrual_creates_rent_line(self):
        self.client.force_login(self.landlord_user)
        response = self.client.post(
            reverse("manage:accrual_create"),
            {"contract": self.contract.pk, "period": "2026-11", "mode": "manual",
             "rent_amount": "50000", "note": "ручное"},
        )
        self.assertEqual(response.status_code, 302)
        accrual = Accrual.objects.get(contract=self.contract, period=PERIOD)
        self.assertEqual(accrual.total_amount, Decimal("50000.00"))
        line = accrual.lines.get(kind=AccrualLine.Kind.RENT)
        self.assertIn("вручную", line.description)

    def test_auto_accrual_includes_utilities(self):
        MeterReading.objects.create(meter=self.meter, period=PERIOD, value=Decimal("1200"))
        BuildingMeterReading.objects.create(
            meter=self.gas_meter, period=PERIOD, value=Decimal("1300")
        )
        self.client.force_login(self.landlord_user)
        self.client.post(
            reverse("manage:accrual_create"),
            {"contract": self.contract.pk, "period": "2026-11", "mode": "auto"},
        )
        accrual = Accrual.objects.get(contract=self.contract, period=PERIOD)
        # 100 000 аренды + 200 кВт·ч × 5 + 300 м³ × 8,5 × 10%
        self.assertEqual(accrual.rent_amount, Decimal("100000.00"))
        self.assertEqual(accrual.utilities_amount, Decimal("1255.00"))
        self.assertEqual(accrual.total_amount, Decimal("101255.00"))

    def test_issue_creates_documents_for_ip(self):
        accrual = build_accrual(self.contract, PERIOD)
        self.client.force_login(self.landlord_user)
        response = self.client.post(reverse("manage:accrual_issue", args=[accrual.pk]))
        self.assertEqual(response.status_code, 302)
        self.assertEqual(accrual.documents.count(), 2)
        self.assertEqual(
            set(accrual.documents.values_list("kind", flat=True)),
            {ClosingDocument.Kind.UPD, ClosingDocument.Kind.INVOICE},
        )

    def test_payment_reduces_debt(self):
        accrual = build_accrual(self.contract, PERIOD)
        self.client.force_login(self.landlord_user)
        self.client.post(
            reverse("manage:payment_create", args=[accrual.pk]),
            {"amount": "10000", "paid_on": "2026-11-20"},
        )
        accrual.refresh_from_db()
        self.assertEqual(accrual.paid_amount, Decimal("10000.00"))
        self.assertEqual(
            accrual.debt, accrual.total_amount - Decimal("10000.00")
        )
        self.assertTrue(Payment.objects.filter(accrual=accrual).exists())

    def test_add_manual_line_recalcs_total(self):
        accrual = build_accrual(self.contract, PERIOD)
        before = accrual.total_amount
        self.client.force_login(self.landlord_user)
        self.client.post(
            reverse("manage:accrual_add_line", args=[accrual.pk]),
            {"kind": "utility", "description": "Разовое", "amount": "1500"},
        )
        accrual.refresh_from_db()
        self.assertEqual(accrual.total_amount, before + Decimal("1500.00"))


class AdminAccrualTests(ManageBase):
    def test_admin_action_adds_rent_line_to_zero_accrual(self):
        User = get_user_model()
        admin = User.objects.create_superuser(
            username="root", password="pass12345", email="root@example.com"
        )
        accrual = Accrual.objects.create(
            contract=self.contract, period=PERIOD, area_share=self.contract.share_ratio
        )
        self.assertEqual(accrual.total_amount, Decimal("0.00"))
        self.client.force_login(admin)
        self.client.post(
            reverse("admin:billing_accrual_changelist"),
            {"action": "add_rent", "_selected_action": [accrual.pk]},
            follow=True,
        )
        accrual.refresh_from_db()
        self.assertEqual(accrual.rent_amount, Decimal("100000.00"))
        self.assertEqual(accrual.total_amount, Decimal("100000.00"))

    def test_line_amount_from_quantity_and_price(self):
        accrual = Accrual.objects.create(contract=self.contract, period=PERIOD)
        line = AccrualLine.objects.create(
            accrual=accrual, kind=AccrualLine.Kind.RENT, description="Аренда",
            quantity=Decimal("2"), unit_price=Decimal("1000"), amount=Decimal("0"),
        )
        self.assertEqual(line.amount, Decimal("2000.00"))
