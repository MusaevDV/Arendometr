from datetime import date, timedelta
from decimal import Decimal

import tempfile

from django.test import TestCase, override_settings
from django.urls import reverse

from accounts.models import OwnerMembership
from billing.models import Accrual
from billing.services import build_accrual, month_start
from buildings.models import Building, Landlord, Premises
from contracts.models import Contract, Tenant
from documents.services import build_documents
from metering.models import Meter, MeterReading, UtilityService
from equipment.models import ContractEquipment, Equipment

PERIOD = date(2026, 11, 1)


@override_settings(MEDIA_ROOT=tempfile.mkdtemp())
class PortalTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.landlord = Landlord.objects.create(name="ИП Смирнов", inn="770123456789")
        cls.building = Building.objects.create(
            landlord=cls.landlord, name="БЦ", address="Москва", total_area=Decimal("1000.00")
        )
        cls.premises = Premises.objects.create(
            building=cls.building, number="101", area=Decimal("100.00")
        )
        cls.other_premises = Premises.objects.create(
            building=cls.building, number="102", area=Decimal("100.00")
        )
        cls.electricity = UtilityService.objects.create(
            building=cls.building, kind="electricity", name="Электроэнергия", tariff=Decimal("5")
        )

        cls.tenant = Tenant.objects.create(kind=Tenant.Kind.IP, name="Петров")
        cls.other_tenant = Tenant.objects.create(kind=Tenant.Kind.LLC, name="Ромашка")
        cls.contract = Contract.objects.create(
            number="1", signed_on=date(2026, 1, 1), starts_on=date(2026, 1, 1),
            tenant=cls.tenant, premises=cls.premises, area=Decimal("100.00"),
            rent_rate=Decimal("1000.00"),
        )
        cls.other_contract = Contract.objects.create(
            number="2", signed_on=date(2026, 1, 1), starts_on=date(2026, 1, 1),
            tenant=cls.other_tenant, premises=cls.other_premises, area=Decimal("100.00"),
            rent_rate=Decimal("1000.00"),
        )

        from django.contrib.auth import get_user_model

        User = get_user_model()
        cls.user = User.objects.create_user(
            username="tenant", password="pass12345", role=User.Role.TENANT
        )
        cls.tenant.user = cls.user
        cls.tenant.save(update_fields=["user"])
        cls.other_user = User.objects.create_user(
            username="other", password="pass12345", role=User.Role.TENANT
        )
        cls.other_tenant.user = cls.other_user
        cls.other_tenant.save(update_fields=["user"])
        cls.landlord_user = User.objects.create_user(
            username="owner", password="pass12345", role=User.Role.LANDLORD
        )
        OwnerMembership.objects.create(
            user=cls.landlord_user,
            owner=cls.landlord,
            role=OwnerMembership.Role.OWNER,
        )

        cls.accrual = build_accrual(cls.contract, PERIOD)
        cls.other_accrual = build_accrual(cls.other_contract, PERIOD)
        cls.documents = build_documents(cls.accrual)

    def test_dashboard_requires_login(self):
        response = self.client.get(reverse("portal:dashboard"))
        self.assertEqual(response.status_code, 302)
        self.assertIn("login", response.url)

    def test_landlord_redirected_to_manage(self):
        self.client.force_login(self.landlord_user)
        response = self.client.get(reverse("portal:dashboard"))
        self.assertRedirects(response, reverse("manage:dashboard"))

    def test_tenant_dashboard_ok(self):
        self.client.force_login(self.user)
        response = self.client.get(reverse("portal:dashboard"))
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "Петров")

    def test_dashboard_shows_accrued_debt_and_schedule(self):
        self.client.force_login(self.user)
        response = self.client.get(reverse("portal:dashboard"))
        self.assertEqual(response.context["debt"], Decimal("100000.00"))
        self.assertContains(response, "Задолженность")
        self.assertContains(response, "1 числа каждого месяца")

    def test_tenant_sees_equipment_in_contract_and_accrual(self):
        coffee = Equipment.objects.create(
            name="Кофемашина Jura", inventory_number="INV-001",
            monthly_rate=Decimal("5000.00"),
        )
        ContractEquipment.objects.create(
            contract=self.contract, equipment=coffee, starts_on=date(2026, 1, 1)
        )
        build_accrual(self.contract, PERIOD)

        self.client.force_login(self.user)
        response = self.client.get(reverse("portal:contract_detail", args=[self.contract.pk]))
        self.assertContains(response, "Кофемашина Jura")
        self.assertContains(response, "Оборудование")

        response = self.client.get(reverse("portal:accrual_detail", args=[self.accrual.pk]))
        self.assertContains(response, "Аренда оборудования: Кофемашина Jura")
        self.assertContains(response, "Оборудование")

    def test_tenant_sees_only_own_contracts(self):
        self.client.force_login(self.user)
        response = self.client.get(reverse("portal:accruals"))
        self.assertContains(response, "№ 1")
        self.assertNotContains(response, "№ 2")

    def test_foreign_accrual_is_404(self):
        self.client.force_login(self.user)
        response = self.client.get(
            reverse("portal:accrual_detail", args=[self.other_accrual.pk])
        )
        self.assertEqual(response.status_code, 404)

    def test_foreign_document_is_404(self):
        self.client.force_login(self.user)
        response = self.client.get(reverse("portal:document_view", args=[self.documents[0].pk]))
        self.assertEqual(response.status_code, 200)
        self.client.force_login(self.other_user)
        response = self.client.get(reverse("portal:document_view", args=[self.documents[0].pk]))
        self.assertEqual(response.status_code, 404)

    def test_reading_form_saves_with_user(self):
        meter = Meter.objects.create(
            premises=self.premises, service=self.electricity,
            serial_number="E-1", initial_value=Decimal("100"),
        )
        self.client.force_login(self.user)
        response = self.client.post(
            reverse("portal:reading_create") + f"?meter={meter.pk}",
            {"meter": meter.pk, "period": "2026-11", "value": "150.000", "taken_on": "2026-11-30"},
        )
        self.assertEqual(response.status_code, 302)
        reading = MeterReading.objects.get(meter=meter, period=PERIOD)
        self.assertEqual(reading.value, Decimal("150.000"))
        self.assertEqual(reading.submitted_by, self.user)

    def test_reading_cannot_be_less_than_previous(self):
        meter = Meter.objects.create(
            premises=self.premises, service=self.electricity,
            serial_number="E-2", initial_value=Decimal("100"),
        )
        current_period = month_start()
        previous_period = (current_period - timedelta(days=1)).replace(day=1)
        MeterReading.objects.create(
            meter=meter, period=previous_period, value=Decimal("500")
        )
        self.client.force_login(self.user)
        response = self.client.post(
            reverse("portal:reading_create") + f"?meter={meter.pk}",
            {
                "meter": meter.pk,
                "period": current_period.strftime("%Y-%m"),
                "value": "100.000",
                "taken_on": date.today().isoformat(),
            },
        )
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "не могут быть меньше")
        self.assertFalse(MeterReading.objects.filter(period=current_period).exists())

    def test_payment_report_creates_payment(self):
        self.client.force_login(self.user)
        response = self.client.post(
            reverse("portal:payment_create"),
            {"accrual": self.accrual.pk, "amount": "5000.00"},
        )
        self.assertEqual(response.status_code, 302)
        self.assertTrue(self.accrual.payments.filter(amount=Decimal("5000.00")).exists())
        self.assertEqual(self.accrual.debt, self.accrual.total_amount - Decimal("5000.00"))


class HealthzTests(TestCase):
    """Healthcheck должен отвечать 200 по внутреннему HTTP и в продакшене."""

    @override_settings(SECURE_SSL_REDIRECT=True)
    def test_healthz_not_redirected(self):
        response = self.client.get("/healthz/")
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json(), {"status": "ok", "database": "ok"})

    @override_settings(SECURE_SSL_REDIRECT=True)
    def test_other_paths_still_redirect_to_https(self):
        response = self.client.get("/login/")
        self.assertEqual(response.status_code, 301)
        self.assertTrue(response["Location"].startswith("https://"))
