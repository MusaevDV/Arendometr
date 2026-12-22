import re
import tempfile
from datetime import date
from decimal import Decimal
from unittest.mock import patch

from django.contrib.auth import get_user_model
from django.core.exceptions import ValidationError
from django.core.files.uploadedfile import SimpleUploadedFile
from django.core.files.storage import default_storage
from django.test import TestCase, override_settings
from django.urls import reverse

from accounts.models import OwnerMembership
from billing.models import (
    Accrual,
    AccrualLine,
    Payment,
    PaymentRequest,
    Supplier,
    SupplierInvoice,
    SupplierPayment,
    TaxCharge,
)
from billing.receivables import contract_receivables
from billing.services import build_accrual
from buildings.models import Building, BuildingDocument, LandPlot, Landlord, Premises
from contracts.models import Contract, DadataPartyCache, Tenant, TenantMembership
from contracts.tests import dadata_llc_response
from documents.models import ClosingDocument
from documents.services import build_documents
from equipment.models import ContractEquipment, Equipment
from metering.models import (
    BuildingMeter,
    BuildingMeterReading,
    Meter,
    MeterReading,
    ServiceCharge,
    UtilityService,
    UtilityTariff,
)
from notifications.models import Notification
from notifications.services import send_reminders

from .forms import ContractEquipmentForm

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
        cls.landlord = landlord
        cls.owner_membership = OwnerMembership.objects.create(
            user=cls.landlord_user,
            owner=landlord,
            role=OwnerMembership.Role.OWNER,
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

        cls.tenant = Tenant.objects.create(
            kind=Tenant.Kind.IP, name="Петров", owner=landlord
        )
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

    def test_landlord_without_membership_has_no_panel_access(self):
        User = get_user_model()
        stranger = User.objects.create_user(
            username="stranger", password="pass12345", role=User.Role.LANDLORD
        )
        self.client.force_login(stranger)
        response = self.client.get(reverse("manage:dashboard"))
        self.assertEqual(response.status_code, 403)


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
        ServiceCharge.objects.create(
            service=self.gas, period=PERIOD, amount=Decimal("2550.00")
        )
        self.client.force_login(self.landlord_user)
        self.client.post(
            reverse("manage:accrual_create"),
            {"contract": self.contract.pk, "period": "2026-11", "mode": "auto"},
        )
        accrual = Accrual.objects.get(contract=self.contract, period=PERIOD)
        # 100 000 аренды + 200 кВт·ч × 5 + 10% от 2 550 ₽ по площади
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


class ManagePanelUrls:
    def panel_urls(self):
        return [
            reverse("manage:dashboard"),
            reverse("manage:buildings"),
            reverse("manage:building_create"),
            reverse("manage:building_detail", args=[self.building.pk]),
            reverse("manage:building_edit", args=[self.building.pk]),
            reverse("manage:building_passport", args=[self.building.pk]),
            reverse("manage:premises"),
            reverse("manage:premise_create"),
            reverse("manage:premise_edit", args=[self.premises.pk]),
            reverse("manage:tenants"),
            reverse("manage:tenant_create"),
            reverse("manage:tenant_detail", args=[self.tenant.pk]),
            reverse("manage:tenant_edit", args=[self.tenant.pk]),
            reverse("manage:contracts"),
            reverse("manage:contract_create"),
            reverse("manage:contract_detail", args=[self.contract.pk]),
            reverse("manage:contract_edit", args=[self.contract.pk]),
            reverse("manage:contract_equipment_create", args=[self.contract.pk]),
            reverse("manage:equipment"),
            reverse("manage:equipment_create"),
            reverse("manage:services"),
            reverse("manage:service_create"),
            reverse("manage:service_edit", args=[self.electricity.pk]),
            reverse("manage:service_tariffs", args=[self.electricity.pk]),
            reverse("manage:meters"),
            reverse("manage:meter_create"),
            reverse("manage:meter_edit", args=[self.meter.pk]),
            reverse("manage:building_meter_create"),
            reverse("manage:building_meter_edit", args=[self.gas_meter.pk]),
            reverse("manage:readings"),
            reverse("manage:building_charges"),
            reverse("manage:accruals"),
            reverse("manage:accrual_create"),
            reverse("manage:payments"),
            reverse("manage:payment_new"),
            reverse("manage:receivables"),
            reverse("manage:receivables_export"),
            reverse("manage:payables"),
            reverse("manage:payable_create"),
            reverse("manage:suppliers"),
            reverse("manage:supplier_create"),
            reverse("manage:taxes"),
            reverse("manage:tax_create"),
            reverse("manage:reports"),
            reverse("manage:report_accruals_csv"),
            reverse("manage:report_payments_csv"),
            reverse("manage:report_payables_csv"),
            reverse("manage:report_taxes_csv"),
            reverse("manage:documents"),
            reverse("manage:landlords"),
            reverse("manage:landlord_edit", args=[self.landlord.pk]),
            reverse("manage:team"),
            reverse("manage:team_create"),
            reverse("manage:team_edit", args=[self.owner_membership.pk]),
        ]


class PanelAccessTests(ManagePanelUrls, ManageBase):
    def test_login_page_links_to_landlord_panel(self):
        response = self.client.get(reverse("login"))
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, f'href="{reverse("manage:dashboard")}"')
        self.assertNotContains(response, f'href="{reverse("admin:index")}"')

    def test_anonymous_redirected_to_login(self):
        for url in self.panel_urls():
            with self.subTest(url=url):
                response = self.client.get(url)
                self.assertEqual(response.status_code, 302)
                self.assertIn("/login/", response.url)

    def test_tenant_redirected_to_portal(self):
        self.client.force_login(self.tenant_user)
        for url in self.panel_urls():
            with self.subTest(url=url):
                response = self.client.get(url)
                self.assertEqual(response.status_code, 302)
                self.assertEqual(response.url, reverse("portal:dashboard"))


class PanelPagesTests(ManagePanelUrls, ManageBase):
    @classmethod
    def setUpTestData(cls):
        super().setUpTestData()
        cls.accrual = build_accrual(cls.contract, PERIOD)
        cls.equipment = Equipment.objects.create(
            name="Кофемашина", category="Техника", inventory_number="K-1",
            purchase_price=Decimal("50000.00"), monthly_rate=Decimal("3000.00"),
            owner=cls.landlord,
        )
        cls.contract_equipment = ContractEquipment.objects.create(
            contract=cls.contract, equipment=cls.equipment,
            quantity=1, monthly_rate=Decimal("3000.00"), starts_on=date(2026, 1, 1),
        )
        ServiceCharge.objects.create(
            service=cls.gas, period=PERIOD, amount=Decimal("1000.00"), comment="Тест"
        )
        cls.document = build_documents(cls.accrual)[0]
        Payment.objects.create(
            contract=cls.contract, accrual=cls.accrual, paid_on=date(2026, 11, 15),
            amount=Decimal("1000.00"), purpose="Тест", created_by=cls.landlord_user,
        )

    def test_landlord_pages_render(self):
        self.client.force_login(self.landlord_user)
        urls = self.panel_urls() + [
            reverse("manage:contract_equipment_edit", args=[self.contract.pk, self.contract_equipment.pk]),
            reverse("manage:equipment_edit", args=[self.equipment.pk]),
            reverse("manage:accrual_detail", args=[self.accrual.pk]),
            reverse("manage:document_view", args=[self.document.pk]),
        ]
        for url in urls:
            with self.subTest(url=url):
                response = self.client.get(url)
                self.assertEqual(response.status_code, 200)

    def test_key_pages_have_expected_content(self):
        self.client.force_login(self.landlord_user)
        self.assertContains(self.client.get(reverse("manage:buildings")), "БЦ «Меридиан»")
        self.assertContains(
            self.client.get(reverse("manage:contract_detail", args=[self.contract.pk])),
            "Оборудование в договоре",
        )
        self.assertContains(
            self.client.get(reverse("manage:building_detail", args=[self.building.pk])),
            "Услуги и тарифы",
        )
        self.assertContains(
            self.client.get(reverse("manage:accruals")),
            "Сформировать начисления за месяц",
        )
        self.assertContains(
            self.client.get(reverse("manage:readings")),
            "Индивидуальные счётчики",
        )

    def test_icon_sprite_and_script_are_rendered(self):
        self.client.force_login(self.landlord_user)
        response = self.client.get(reverse("manage:dashboard"))
        self.assertContains(response, 'class="ui-sprite"')
        self.assertContains(response, 'ui-icon')
        self.assertContains(response, "js/ui.js")

    def test_manage_sidebar_links_to_tenant_login(self):
        self.client.force_login(self.landlord_user)
        response = self.client.get(reverse("manage:dashboard"))
        self.assertContains(
            response,
            f'href="{reverse("login")}?next={reverse("portal:dashboard")}"',
        )
        self.assertNotContains(response, "Кабинет арендатора ↗")


class BuildingPanelTests(ManageBase):
    def setUp(self):
        self.client.force_login(self.landlord_user)

    def test_building_create_and_edit(self):
        response = self.client.post(
            reverse("manage:building_create"),
            {
                "name": "Склад", "address": "Москва, Складская 1",
                "total_area": "500.00", "floors": "1", "built_year": "2000",
                "landlord": self.landlord.pk, "comment": "Тестовое здание",
            },
        )
        self.assertEqual(response.status_code, 302)
        building = Building.objects.get(name="Склад")
        self.assertEqual(building.total_area, Decimal("500.00"))
        self.assertEqual(building.landlord, self.landlord)

        response = self.client.post(
            reverse("manage:building_edit", args=[building.pk]),
            {
                "name": "Склад № 2", "address": "Москва, Складская 1",
                "total_area": "600.00", "floors": "1", "built_year": "2001",
                "landlord": self.landlord.pk, "comment": "",
            },
        )
        self.assertEqual(response.status_code, 302)
        building.refresh_from_db()
        self.assertEqual(building.name, "Склад № 2")
        self.assertEqual(building.total_area, Decimal("600.00"))

    def test_premise_create_and_edit(self):
        response = self.client.post(
            reverse("manage:premise_create"),
            {
                "building": self.building.pk, "number": "202", "floor": "2",
                "area": "150.00", "is_active": "on", "description": "Угловое",
            },
        )
        self.assertEqual(response.status_code, 302)
        premise = Premises.objects.get(building=self.building, number="202")
        self.assertEqual(premise.area, Decimal("150.00"))

        response = self.client.post(
            reverse("manage:premise_edit", args=[premise.pk]),
            {
                "building": self.building.pk, "number": "202", "floor": "2",
                "area": "160.00", "is_active": "on", "description": "",
            },
        )
        self.assertEqual(response.status_code, 302)
        premise.refresh_from_db()
        self.assertEqual(premise.area, Decimal("160.00"))

    def test_utility_services_and_meters(self):
        response = self.client.post(
            reverse("manage:service_create"),
            {
                "building": self.building.pk, "kind": "heating",
                "name": "Отопление", "allocation": "area_share",
                "unit": "Гкал", "tariff": "2500.0000", "is_active": "on",
            },
        )
        self.assertEqual(response.status_code, 302)
        heating = UtilityService.objects.get(building=self.building, name="Отопление")
        self.assertEqual(heating.tariff, Decimal("0"))
        self.assertEqual(heating.unit, "Гкал")

        response = self.client.post(
            reverse("manage:service_edit", args=[heating.pk]),
            {
                "building": self.building.pk, "kind": "heating",
                "name": "Отопление здания", "allocation": "area_share",
                "unit": "Гкал", "tariff": "2600.0000", "is_active": "on",
            },
        )
        self.assertEqual(response.status_code, 302)
        heating.refresh_from_db()
        self.assertEqual(heating.name, "Отопление здания")
        self.assertEqual(heating.tariff, Decimal("0"))

        response = self.client.post(
            reverse("manage:meter_create"),
            {
                "premises": self.premises.pk, "service": self.electricity.pk,
                "serial_number": "E-2", "initial_value": "10.000",
                "is_active": "on",
            },
        )
        self.assertEqual(response.status_code, 302)
        self.assertTrue(Meter.objects.filter(serial_number="E-2").exists())

        response = self.client.post(
            reverse("manage:building_meter_create"),
            {
                "service": heating.pk, "serial_number": "H-1",
                "initial_value": "0.000", "is_active": "on",
            },
        )
        self.assertEqual(response.status_code, 302)
        self.assertTrue(BuildingMeter.objects.filter(service=heating).exists())

    def test_service_monthly_tariff_page(self):
        response = self.client.get(
            reverse("manage:service_tariffs", args=[self.electricity.pk])
        )
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "Тарифы по месяцам")
        response = self.client.post(
            reverse("manage:service_tariffs", args=[self.electricity.pk]),
            {"period": "2026-11", "tariff": "6.2500"},
        )
        self.assertEqual(response.status_code, 302)
        tariff = UtilityTariff.objects.get(
            service=self.electricity, period=PERIOD
        )
        self.assertEqual(tariff.tariff, Decimal("6.2500"))
        # Повторный ввод месяца заменяет тариф, а не плодит дубли.
        self.client.post(
            reverse("manage:service_tariffs", args=[self.electricity.pk]),
            {"period": "2026-11", "tariff": "7.0000"},
        )
        self.assertEqual(
            UtilityTariff.objects.filter(
                service=self.electricity, period=PERIOD
            ).count(),
            1,
        )
        self.assertEqual(
            UtilityTariff.objects.get(
                service=self.electricity, period=PERIOD
            ).tariff,
            Decimal("7.0000"),
        )

    def test_area_share_form_hides_unit_and_tariff_note(self):
        response = self.client.get(
            reverse("manage:service_edit", args=[self.gas.pk])
        )
        self.assertContains(response, "service-area-note")
        self.assertContains(response, "площадь сдачи здания")
        self.assertContains(response, "По площади")

    def test_equipment_and_landlord_forms(self):
        response = self.client.post(
            reverse("manage:equipment_create"),
            {
                "name": "Принтер", "category": "Оргтехника",
                "inventory_number": "P-1", "serial_number": "SN-1",
                "purchase_price": "30000.00", "monthly_rate": "1500.00",
                "note": "",
            },
        )
        self.assertEqual(response.status_code, 302)
        equipment = Equipment.objects.get(name="Принтер")
        self.assertEqual(equipment.owner, self.landlord)

        response = self.client.post(
            reverse("manage:equipment_edit", args=[equipment.pk]),
            {
                "name": "Принтер лазерный", "category": "Оргтехника",
                "inventory_number": "P-1", "serial_number": "SN-1",
                "purchase_price": "30000.00", "monthly_rate": "1700.00",
                "note": "",
            },
        )
        self.assertEqual(response.status_code, 302)
        equipment.refresh_from_db()
        self.assertEqual(equipment.monthly_rate, Decimal("1700.00"))

        response = self.client.post(
            reverse("manage:landlord_edit", args=[self.landlord.pk]),
            {
                "kind": "ip", "name": "ИП Смирнов Алексей Петрович",
                "inn": "7700000001", "is_vat_payer": "on",
            },
        )
        self.assertEqual(response.status_code, 302)
        self.landlord.refresh_from_db()
        self.assertEqual(self.landlord.inn, "7700000001")
        self.assertTrue(self.landlord.is_vat_payer)

    def test_equipment_archive_hides_it_and_keeps_history(self):
        from equipment.admin import EquipmentAdmin

        self.assertIn("restore_selected", EquipmentAdmin.actions)
        equipment = Equipment.objects.create(
            name="Архивный принтер",
            owner=self.landlord,
            monthly_rate=Decimal("1000.00"),
        )
        response = self.client.post(
            reverse("manage:equipment_archive", args=[equipment.pk]),
            follow=True,
        )
        self.assertEqual(response.status_code, 200)
        equipment.refresh_from_db()
        self.assertTrue(equipment.is_archived)
        self.assertIsNotNone(equipment.archived_at)
        self.assertNotContains(
            self.client.get(reverse("manage:equipment")), "Архивный принтер"
        )
        form = ContractEquipmentForm(owner=self.landlord)
        self.assertNotIn(equipment, form.fields["equipment"].queryset)
        equipment.restore()
        equipment.refresh_from_db()
        self.assertFalse(equipment.is_archived)
        self.assertIsNone(equipment.archived_at)
        self.assertIn(equipment, ContractEquipmentForm(owner=self.landlord).fields["equipment"].queryset)

    def test_equipment_in_active_lease_cannot_be_archived(self):
        equipment = Equipment.objects.create(
            name="Арендованный кондиционер",
            owner=self.landlord,
            monthly_rate=Decimal("1000.00"),
        )
        ContractEquipment.objects.create(
            contract=self.contract,
            equipment=equipment,
            quantity=1,
            monthly_rate=Decimal("1000.00"),
            starts_on=date(2026, 1, 1),
        )
        self.client.post(
            reverse("manage:equipment_archive", args=[equipment.pk])
        )
        equipment.refresh_from_db()
        self.assertFalse(equipment.is_archived)

    def test_building_charges_saved(self):
        response = self.client.post(
            reverse("manage:building_charges"),
            {
                "period": "2026-11",
                f"charge_{self.gas.pk}": "1234.56",
                f"comment_{self.gas.pk}": "Счёт теплосети",
            },
        )
        self.assertEqual(response.status_code, 302)
        charge = ServiceCharge.objects.get(service=self.gas, period=PERIOD)
        self.assertEqual(charge.amount, Decimal("1234.56"))
        self.assertEqual(charge.comment, "Счёт теплосети")

    def test_building_detail_shows_premise_meters(self):
        response = self.client.get(
            reverse("manage:building_detail", args=[self.building.pk])
        )
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "E-1")
        self.assertContains(response, "Электроэнергия")


class BuildingPassportTests(ManageBase):
    def setUp(self):
        self.client.force_login(self.landlord_user)

    def test_building_edit_saves_passport_fields(self):
        response = self.client.post(
            reverse("manage:building_edit", args=[self.building.pk]),
            {
                "name": self.building.name,
                "address": self.building.address,
                "total_area": "1000.00",
                "rentable_area": "800.00",
                "share_base": "rentable_area",
                "fias_id": "fias-77-0001",
                "cadastral_number": "77:01:0001001:12",
                "registry_number": "REG-12",
                "floors": "3",
                "built_year": "2001",
                "comment": "",
            },
        )
        self.assertEqual(response.status_code, 302)
        building = Building.objects.get(pk=self.building.pk)
        self.assertEqual(building.rentable_area, Decimal("800.00"))
        self.assertEqual(building.share_base, Building.ShareBase.RENTABLE_AREA)
        self.assertEqual(building.fias_id, "fias-77-0001")
        self.assertEqual(building.cadastral_number, "77:01:0001001:12")
        self.assertEqual(building.registry_number, "REG-12")
        self.assertEqual(building.share_base_area, Decimal("800.00"))

    def test_share_base_controls_share_ratio_and_contract_validation(self):
        self.building.rentable_area = Decimal("500.00")
        self.building.share_base = Building.ShareBase.RENTABLE_AREA
        self.building.save()
        building = Building.objects.get(pk=self.building.pk)
        premise = Premises.objects.get(pk=self.premises.pk)
        contract = Contract.objects.get(pk=self.contract.pk)
        self.assertEqual(building.share_base_area, Decimal("500.00"))
        self.assertEqual(premise.area_share_ratio, Decimal("0.20000000"))
        self.assertEqual(contract.share_ratio, Decimal("0.20000000"))
        contract.area = Decimal("600.00")
        with self.assertRaises(ValidationError) as ctx:
            contract.full_clean()
        self.assertIn(
            "Площадь договора больше площади сдачи здания.",
            ctx.exception.message_dict["area"],
        )

    def test_passport_page_renders_identifiers_and_records(self):
        self.building.fias_id = "fias-77-0001"
        self.building.cadastral_number = "77:01:0001001:12"
        self.building.save()
        plot = LandPlot.objects.create(
            building=self.building,
            name="Участок под парковку",
            cadastral_number="77:01:0001001:55",
            area=Decimal("1500.00"),
        )
        BuildingDocument.objects.create(
            building=self.building,
            land_plot=plot,
            kind=BuildingDocument.Kind.EGRN,
            title="Выписка ЕГРН",
        )
        response = self.client.get(
            reverse("manage:building_passport", args=[self.building.pk])
        )
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "Идентификатор ФИАС")
        self.assertContains(response, "fias-77-0001")
        self.assertContains(response, "77:01:0001001:12")
        self.assertContains(response, "Участок под парковку")
        self.assertContains(response, "77:01:0001001:55")
        self.assertContains(response, "Выписка ЕГРН")

    def test_land_plot_crud(self):
        response = self.client.post(
            reverse("manage:land_plot_create", args=[self.building.pk]),
            {
                "name": "Участок под парковку",
                "cadastral_number": "77:01:0001001:55",
                "registry_number": "",
                "area": "1500.00",
                "note": "Тестовый участок",
            },
        )
        self.assertRedirects(
            response,
            reverse("manage:building_passport", args=[self.building.pk]),
        )
        plot = LandPlot.objects.get(name="Участок под парковку")
        self.assertEqual(plot.building, self.building)
        response = self.client.post(
            reverse("manage:land_plot_edit", args=[self.building.pk, plot.pk]),
            {
                "name": "Участок под парковку",
                "cadastral_number": "77:01:0001001:55",
                "registry_number": "REG-55",
                "area": "1600.00",
                "note": "",
            },
        )
        self.assertEqual(response.status_code, 302)
        plot.refresh_from_db()
        self.assertEqual(plot.area, Decimal("1600.00"))
        self.assertEqual(plot.registry_number, "REG-55")
        response = self.client.post(
            reverse("manage:land_plot_delete", args=[self.building.pk, plot.pk])
        )
        self.assertEqual(response.status_code, 302)
        self.assertFalse(LandPlot.objects.filter(pk=plot.pk).exists())

    def test_building_document_crud_with_file(self):
        upload = SimpleUploadedFile(
            "egrn.pdf", b"%PDF-1.4 test", content_type="application/pdf"
        )
        response = self.client.post(
            reverse("manage:building_document_create", args=[self.building.pk]),
            {
                "kind": "egrn",
                "title": "Выписка ЕГРН",
                "number": "ЕГРН-42",
                "issued_on": "2026-01-15",
                "valid_until": "2027-01-15",
                "land_plot": "",
                "file": upload,
                "note": "",
            },
        )
        self.assertRedirects(
            response,
            reverse("manage:building_passport", args=[self.building.pk]),
        )
        document = BuildingDocument.objects.get(title="Выписка ЕГРН")
        self.assertEqual(document.building, self.building)
        self.assertEqual(document.kind, BuildingDocument.Kind.EGRN)
        self.assertEqual(document.issued_on, date(2026, 1, 15))
        self.assertTrue(document.file.name.endswith(".pdf"))
        file_name = document.file.name
        response = self.client.post(
            reverse(
                "manage:building_document_edit",
                args=[self.building.pk, document.pk],
            ),
            {
                "kind": "egrn",
                "title": "Выписка ЕГРН (обновлена)",
                "number": "ЕГРН-43",
                "issued_on": "2026-01-15",
                "valid_until": "2028-01-15",
                "land_plot": "",
                "note": "Новая редакция",
            },
        )
        self.assertEqual(response.status_code, 302)
        document.refresh_from_db()
        self.assertEqual(document.title, "Выписка ЕГРН (обновлена)")
        self.assertEqual(document.number, "ЕГРН-43")
        self.assertTrue(document.file)
        response = self.client.post(
            reverse(
                "manage:building_document_delete",
                args=[self.building.pk, document.pk],
            )
        )
        self.assertEqual(response.status_code, 302)
        self.assertFalse(BuildingDocument.objects.filter(pk=document.pk).exists())
        self.assertFalse(default_storage.exists(file_name))

    def test_passport_actions_require_properties_permission(self):
        User = get_user_model()
        manager = User.objects.create_user(
            username="passport_reader", password="pass12345",
            role=User.Role.LANDLORD,
        )
        membership = OwnerMembership.objects.create(
            user=manager, owner=self.landlord, role=OwnerMembership.Role.MANAGER,
            permissions=["finance"],
        )
        membership.buildings.set([self.building])
        self.client.force_login(manager)
        response = self.client.get(
            reverse("manage:building_passport", args=[self.building.pk])
        )
        self.assertEqual(response.status_code, 200)
        self.assertNotContains(response, "Добавить участок")
        self.assertEqual(
            self.client.get(
                reverse("manage:land_plot_create", args=[self.building.pk])
            ).status_code,
            403,
        )
        self.assertEqual(
            self.client.get(
                reverse("manage:building_document_create", args=[self.building.pk])
            ).status_code,
            403,
        )

    def test_premise_passport_fields_are_saved(self):
        response = self.client.post(
            reverse("manage:premise_edit", args=[self.premises.pk]),
            {
                "building": self.building.pk,
                "number": "101",
                "name": "Офис у входа",
                "cadastral_number": "77:01:0001001:101",
                "purpose": "Офис",
                "floor": "1",
                "area": "100.00",
                "is_active": "on",
                "description": "",
            },
        )
        self.assertEqual(response.status_code, 302)
        premise = Premises.objects.get(pk=self.premises.pk)
        self.assertEqual(premise.name, "Офис у входа")
        self.assertEqual(premise.cadastral_number, "77:01:0001001:101")
        self.assertEqual(premise.purpose, "Офис")

    def test_area_breakdown_includes_common_and_passage_areas(self):
        Premises.objects.create(
            building=self.building, number="О-1", name="Холл",
            area=Decimal("100.00"), area_kind=Premises.AreaKind.COMMON,
        )
        Premises.objects.create(
            building=self.building, number="П-1", name="Коридор",
            area=Decimal("50.00"), area_kind=Premises.AreaKind.PASSAGE,
        )
        response = self.client.get(
            reverse("manage:building_passport", args=[self.building.pk])
        )
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "Структура площадей")
        self.assertContains(response, "Общее помещение")
        self.assertContains(response, "Проход / коридор")
        rows = {row["code"]: row for row in response.context["area_rows"]}
        self.assertEqual(rows["common"]["area"], Decimal("100.00"))
        self.assertEqual(rows["passage"]["area"], Decimal("50.00"))
        self.assertEqual(rows["rentable"]["area"], Decimal("100.00"))
        self.assertEqual(response.context["areas_represented"], Decimal("250.00"))
        self.assertEqual(response.context["areas_unallocated"], Decimal("750.00"))

    def test_contract_form_offers_only_rentable_premises(self):
        common = Premises.objects.create(
            building=self.building, number="О-1", name="Холл",
            area=Decimal("100.00"), area_kind=Premises.AreaKind.COMMON,
        )
        response = self.client.get(reverse("manage:contract_create"))
        queryset = response.context["form"].fields["premises"].queryset
        self.assertIn(self.premises.pk, list(queryset.values_list("pk", flat=True)))
        self.assertNotIn(common.pk, list(queryset.values_list("pk", flat=True)))

    def test_cannot_make_occupied_premise_common(self):
        response = self.client.post(
            reverse("manage:premise_edit", args=[self.premises.pk]),
            {
                "building": self.building.pk,
                "number": "101",
                "area_kind": "common",
                "floor": "1",
                "area": "100.00",
                "is_active": "on",
                "description": "",
            },
        )
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "по нему есть действующий договор")
        self.premises.refresh_from_db()
        self.assertEqual(self.premises.area_kind, Premises.AreaKind.RENTABLE)


class TenantPanelTests(ManageBase):
    def setUp(self):
        self.client.force_login(self.landlord_user)

    def test_tenant_create_and_edit(self):
        response = self.client.post(
            reverse("manage:tenant_create"),
            {
                "kind": "llc", "name": "ООО Новая компания",
                "short_name": "Новая", "inn": "7712345678",
                "email": "new@example.com",
            },
        )
        self.assertEqual(response.status_code, 302)
        tenant = Tenant.objects.get(name="ООО Новая компания")
        self.assertEqual(tenant.display_name, "Новая")
        self.assertEqual(tenant.owner, self.landlord)

        response = self.client.post(
            reverse("manage:tenant_edit", args=[tenant.pk]),
            {
                "kind": "llc", "name": "ООО Новая компания",
                "short_name": "Новая-2", "inn": "7712345678",
                "email": "new@example.com",
            },
        )
        self.assertEqual(response.status_code, 302)
        tenant.refresh_from_db()
        self.assertEqual(tenant.short_name, "Новая-2")

    def test_tenant_account_created_once(self):
        User = get_user_model()
        tenant = Tenant.objects.create(
            kind=Tenant.Kind.IP, name="Клиент", email="client@example.com",
            owner=self.landlord,
        )
        response = self.client.post(
            reverse("manage:tenant_create_account", args=[tenant.pk]), follow=True
        )
        self.assertEqual(response.status_code, 200)
        tenant.refresh_from_db()
        self.assertIsNotNone(tenant.user)
        self.assertEqual(tenant.user.username, "client")
        self.assertEqual(tenant.user.role, User.Role.TENANT)
        self.assertTrue(
            TenantMembership.objects.filter(
                user=tenant.user, tenant=tenant,
                role=TenantMembership.Role.DIRECTOR,
            ).exists()
        )
        self.assertContains(response, "логин client")

        user_id = tenant.user_id
        self.client.post(reverse("manage:tenant_create_account", args=[tenant.pk]))
        tenant.refresh_from_db()
        self.assertEqual(tenant.user_id, user_id)
        self.assertEqual(User.objects.filter(username="client").count(), 1)

    def test_max_link_requires_bot_username(self):
        with override_settings(MAX_BOT_USERNAME=""):
            response = self.client.post(
                reverse("manage:tenant_max_link", args=[self.tenant.pk]),
                {"next": "detail"},
                follow=True,
            )
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "MAX-бот не настроен")


class DadataEndpointTests(ManageBase):
    def setUp(self):
        self.client.force_login(self.landlord_user)

    def test_tenant_inn_lookup_returns_fields_and_caches(self):
        with patch(
            "contracts.dadata._request_dadata", return_value=dadata_llc_response()
        ) as request:
            response = self.client.get(
                reverse("manage:inn_lookup"),
                {"scope": "tenant", "inn": "7707 083 893"},
            )
            self.assertEqual(response.status_code, 200)
            data = response.json()
            self.assertTrue(data["ok"])
            self.assertEqual(data["fields"]["kind"], "llc")
            self.assertEqual(data["fields"]["short_name"], 'ООО "РОМАШКА"')
            self.assertEqual(data["status_label"], "Действует")
            self.assertEqual(DadataPartyCache.objects.count(), 1)
            second = self.client.get(
                reverse("manage:inn_lookup"),
                {"scope": "tenant", "inn": "7707083893"},
            )
            self.assertTrue(second.json()["cached"])
            self.assertEqual(request.call_count, 1)

    def test_inn_lookup_reports_invalid_inn_and_skips_api(self):
        with patch("contracts.dadata._request_dadata") as request:
            response = self.client.get(
                reverse("manage:inn_lookup"), {"scope": "tenant", "inn": "123"}
            )
            self.assertEqual(response.status_code, 400)
            self.assertFalse(response.json()["ok"])
            self.assertIn("10 или 12", response.json()["error"])
            request.assert_not_called()

    def test_tenant_and_landlord_forms_include_lookup(self):
        for name, args in [
            ("manage:tenant_create", []),
            ("manage:tenant_edit", [self.tenant.pk]),
            ("manage:landlord_edit", [self.landlord.pk]),
        ]:
            response = self.client.get(reverse(name, args=args))
            self.assertContains(response, "Заполнить по ИНН")
            self.assertContains(response, "/manage/dadata/inn/")

    def test_tenant_form_starts_with_inn_and_offers_individual_choice(self):
        response = self.client.get(reverse("manage:tenant_create"))
        self.assertEqual(list(response.context["form"].fields)[0], "inn")
        self.assertContains(response, "ИНН физлица — уточните")
        self.assertContains(response, "data-inn-kind-choice")

    def test_saved_individual_fields_are_taken_from_local_cache(self):
        tenant = Tenant.objects.create(
            owner=self.landlord,
            kind=Tenant.Kind.INDIVIDUAL,
            name="Иванов Иван Иванович",
            inn="784806113663",
            passport="Паспорт 45 00 123456",
            address="г Москва, ул Примерная, д 1",
            phone="+7 900 123-45-67",
            email="ivanov@example.com",
            bank_name="Банк",
            bik="044525225",
            account="40817810099910004312",
        )
        with patch("contracts.dadata._request_dadata") as request:
            response = self.client.get(
                reverse("manage:inn_lookup"),
                {"scope": "tenant", "inn": "784806113663", "kind": "individual"},
            )
            self.assertEqual(response.status_code, 200)
            data = response.json()
            self.assertTrue(data["ok"])
            self.assertTrue(data["cached"])
            self.assertEqual(data["source"], "tenant")
            self.assertEqual(data["fields"]["kind"], "individual")
            self.assertEqual(data["fields"]["name"], tenant.name)
            self.assertEqual(data["fields"]["passport"], tenant.passport)
            self.assertEqual(data["fields"]["bik"], tenant.bik)
            request.assert_not_called()

    def test_unknown_individual_does_not_call_dadata(self):
        with patch("contracts.dadata._request_dadata") as request:
            response = self.client.get(
                reverse("manage:inn_lookup"),
                {"scope": "tenant", "inn": "784806113663", "kind": "individual"},
            )
            self.assertEqual(response.status_code, 400)
            self.assertFalse(response.json()["ok"])
            self.assertEqual(response.json()["code"], "manual_individual")
            request.assert_not_called()

    def test_address_party_and_bank_lookup_endpoints(self):
        with patch(
            "manage.views.suggest_address",
            return_value=[{
                "value": "г Москва, ул Вавилова, д 19",
                "unrestricted_value": "117312, г Москва, ул Вавилова, д 19",
                "fias_id": "fias-1",
                "postal_code": "117312",
            }],
        ) as address:
            response = self.client.get(
                reverse("manage:address_suggest"),
                {"scope": "building", "q": "Москва Вавилова"},
            )
        self.assertEqual(response.status_code, 200)
        self.assertTrue(response.json()["ok"])
        self.assertEqual(response.json()["suggestions"][0]["fias_id"], "fias-1")
        address.assert_called_once_with("Москва Вавилова")

        with patch(
            "manage.views.suggest_party_by_name",
            return_value=[{
                "value": "ООО «РОМАШКА»",
                "inn": "7707083893",
                "kind": "llc",
                "status_label": "Действует",
            }],
        ) as party:
            response = self.client.get(
                reverse("manage:party_suggest"),
                {"scope": "tenant", "q": "Ромашка"},
            )
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()["suggestions"][0]["inn"], "7707083893")
        party.assert_called_once_with("Ромашка")

        with patch(
            "manage.views.lookup_bank_by_bic",
            return_value={
                "found": True,
                "fields": {
                    "bank_name": "ПАО Сбербанк",
                    "bik": "044525225",
                    "corr_account": "30101810400000000225",
                },
                "status_label": "Действует",
                "message": "Банк найден.",
                "cached": False,
            },
        ) as bank:
            response = self.client.get(
                reverse("manage:bank_lookup"),
                {"scope": "tenant", "bik": "044525225"},
            )
        self.assertEqual(response.status_code, 200)
        self.assertEqual(
            response.json()["fields"]["corr_account"],
            "30101810400000000225",
        )
        bank.assert_called_once_with("044525225")

    def test_forms_load_dadata_js_for_address_bank_and_party(self):
        response = self.client.get(reverse("manage:tenant_create"))
        self.assertContains(response, "dadata-forms.js")
        self.assertContains(response, "data-dadata-address-url")
        self.assertContains(response, "data-dadata-bank-url")
        self.assertContains(response, "id_corr_account")


class ContractPanelTests(ManageBase):
    def setUp(self):
        self.client.force_login(self.landlord_user)

    def _contract_payload(self, **overrides):
        payload = {
            "number": "2",
            "tenant": self.tenant.pk,
            "premises": self.premises.pk,
            "status": "active",
            "signed_on": "2026-01-01",
            "starts_on": "2026-01-01",
            "ends_on": "",
            "area": "50.00",
            "rent_basis": "area_rate",
            "rent_rate": "1000.00",
            "building_total_rent": "0.00",
            "fixed_rent_amount": "0.00",
            "accrual_day": "10",
            "payment_day": "5",
            "deposit": "0.00",
            "comment": "",
        }
        payload.update(overrides)
        return payload

    def test_contract_create_edit_and_validation(self):
        response = self.client.post(
            reverse("manage:contract_create"), self._contract_payload()
        )
        self.assertEqual(response.status_code, 302)
        contract = Contract.objects.get(number="2")
        self.assertEqual(contract.monthly_rent, Decimal("50000.00"))

        response = self.client.post(
            reverse("manage:contract_edit", args=[contract.pk]),
            self._contract_payload(number="2", rent_rate="1200.00"),
        )
        self.assertEqual(response.status_code, 302)
        contract.refresh_from_db()
        self.assertEqual(contract.monthly_rent, Decimal("60000.00"))

        response = self.client.post(
            reverse("manage:contract_create"),
            self._contract_payload(number="3", area="2000.00"),
        )
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "Площадь договора больше общей площади здания.")
        self.assertFalse(Contract.objects.filter(number="3").exists())

    def test_contract_equipment_crud(self):
        equipment = Equipment.objects.create(
            name="Кулер", monthly_rate=Decimal("2000.00"), owner=self.landlord
        )
        response = self.client.post(
            reverse("manage:contract_equipment_create", args=[self.contract.pk]),
            {
                "equipment": equipment.pk, "quantity": "1",
                "monthly_rate": "0.00", "starts_on": "2026-01-01",
                "ends_on": "", "is_active": "on", "note": "",
            },
        )
        self.assertEqual(response.status_code, 302)
        item = ContractEquipment.objects.get(contract=self.contract, equipment=equipment)
        self.assertEqual(item.monthly_rate, Decimal("2000.00"))

        response = self.client.post(
            reverse("manage:contract_equipment_edit", args=[self.contract.pk, item.pk]),
            {
                "equipment": equipment.pk, "quantity": "2",
                "monthly_rate": "2100.00", "starts_on": "2026-01-01",
                "ends_on": "", "is_active": "on", "note": "",
            },
        )
        self.assertEqual(response.status_code, 302)
        item.refresh_from_db()
        self.assertEqual(item.quantity, 2)
        self.assertEqual(item.monthly_amount, Decimal("4200.00"))

        response = self.client.post(
            reverse("manage:contract_equipment_delete", args=[self.contract.pk, item.pk])
        )
        self.assertEqual(response.status_code, 302)
        self.assertFalse(ContractEquipment.objects.filter(pk=item.pk).exists())

    def test_contract_equipment_busy_is_rejected(self):
        equipment = Equipment.objects.create(
            name="Кондиционер", monthly_rate=Decimal("3000.00"), owner=self.landlord
        )
        ContractEquipment.objects.create(
            contract=self.contract, equipment=equipment,
            quantity=1, monthly_rate=Decimal("3000.00"), starts_on=date(2026, 1, 1),
        )
        other = Contract.objects.create(
            number="9", signed_on=date(2026, 1, 1), starts_on=date(2026, 1, 1),
            tenant=self.tenant, premises=self.premises, area=Decimal("10.00"),
            rent_rate=Decimal("1000.00"),
        )
        response = self.client.post(
            reverse("manage:contract_equipment_create", args=[other.pk]),
            {
                "equipment": equipment.pk, "quantity": "1",
                "monthly_rate": "3000.00", "starts_on": "2026-01-01",
                "ends_on": "", "is_active": "on", "note": "",
            },
        )
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "уже передано по другому действующему договору")
        self.assertFalse(
            ContractEquipment.objects.filter(contract=other, equipment=equipment).exists()
        )


class FinancePanelTests(ManageBase):
    def setUp(self):
        self.client.force_login(self.landlord_user)

    def test_payment_new_creates_payment(self):
        accrual = build_accrual(self.contract, PERIOD)
        response = self.client.post(
            reverse("manage:payment_new"),
            {
                "contract": self.contract.pk, "accrual": accrual.pk,
                "paid_on": "2026-11-20", "amount": "5000.00",
                "purpose": "Частичная оплата",
            },
        )
        self.assertEqual(response.status_code, 302)
        payment = Payment.objects.get(purpose="Частичная оплата")
        self.assertEqual(payment.contract, self.contract)
        self.assertEqual(payment.accrual, accrual)
        self.assertEqual(payment.created_by, self.landlord_user)

    def test_accrual_generate_creates_issued_accrual_with_documents(self):
        response = self.client.post(
            reverse("manage:accrual_generate"),
            {"period": "2026-11", "issue": "1"},
        )
        self.assertEqual(response.status_code, 302)
        accrual = Accrual.objects.get(contract=self.contract, period=PERIOD)
        self.assertEqual(accrual.status, Accrual.Status.ISSUED)
        self.assertEqual(accrual.total_amount, Decimal("100000.00"))
        self.assertEqual(accrual.documents.count(), 2)

    def test_accrual_issue_notifies_tenant_once(self):
        accrual = build_accrual(self.contract, PERIOD)
        response = self.client.post(
            reverse("manage:accrual_issue", args=[accrual.pk])
        )
        self.assertEqual(response.status_code, 302)
        notifications_list = Notification.objects.filter(
            user=self.tenant_user, kind=Notification.Kind.ACCRUAL
        )
        self.assertEqual(notifications_list.count(), 1)
        notification = notifications_list.get()
        self.assertIn(self.contract.number, notification.message)
        self.assertIn("Документы:", notification.message)
        self.assertEqual(
            notification.url,
            reverse("portal:accrual_detail", args=[accrual.pk]),
        )
        self.client.post(reverse("manage:accrual_issue", args=[accrual.pk]))
        self.assertEqual(
            Notification.objects.filter(
                user=self.tenant_user, kind=Notification.Kind.ACCRUAL
            ).count(),
            1,
        )

    @override_settings(
        MAILERS={
            "default": {
                "BACKEND": "django.core.mail.backends.locmem.EmailBackend",
            }
        }
    )
    def test_accrual_issue_emails_invoice_once_and_manual_resend(self):
        from django.core import mail

        mail.outbox = []
        self.tenant.email = "tenant@example.com"
        self.tenant.save(update_fields=["email"])
        accrual = build_accrual(self.contract, PERIOD)
        self.client.post(reverse("manage:accrual_issue", args=[accrual.pk]))
        invoice = accrual.documents.get(kind=ClosingDocument.Kind.INVOICE)
        self.assertIsNotNone(invoice.emailed_at)
        self.assertEqual(len(mail.outbox), 1)
        self.assertEqual(mail.outbox[0].to, ["tenant@example.com"])
        self.assertIn("счёт на оплату", mail.outbox[0].body)

        self.client.post(reverse("manage:accrual_issue", args=[accrual.pk]))
        self.assertEqual(len(mail.outbox), 1)

        response = self.client.post(
            reverse("manage:document_send_email", args=[invoice.pk]),
            {"next": reverse("manage:documents")},
        )
        self.assertRedirects(response, reverse("manage:documents"))
        self.assertEqual(len(mail.outbox), 2)

    def test_accrual_issue_passes_invoice_to_max_delivery(self):
        accrual = build_accrual(self.contract, PERIOD)
        with patch(
            "manage.views.send_invoice_to_max",
            return_value=(True, "Счёт отправлен в MAX: 1."),
        ) as send:
            self.client.post(reverse("manage:accrual_issue", args=[accrual.pk]))
        invoice = accrual.documents.get(kind=ClosingDocument.Kind.INVOICE)
        send.assert_called_once_with(invoice)

    def test_payment_request_confirmed_by_owner_uses_reported_date(self):
        accrual = build_accrual(self.contract, PERIOD)
        payment_request = PaymentRequest.objects.create(
            tenant=self.tenant,
            contract=self.contract,
            accrual=accrual,
            amount=Decimal("5000.00"),
            reported_on=date(2026, 11, 15),
            created_by=self.tenant_user,
        )
        self.client.force_login(self.landlord_user)
        page = self.client.get(reverse("manage:payments"))
        self.assertContains(page, "Заявки на оплату — ждут подтверждения")
        response = self.client.post(
            reverse("manage:payment_request_confirm", args=[payment_request.pk])
        )
        self.assertRedirects(response, reverse("manage:payments"))
        payment_request.refresh_from_db()
        self.assertEqual(payment_request.status, PaymentRequest.Status.CONFIRMED)
        self.assertEqual(payment_request.payment.paid_on, date(2026, 11, 15))
        self.assertEqual(payment_request.payment.amount, Decimal("5000.00"))


class NotificationReminderTests(ManageBase):
    @override_settings(
        MAILERS={
            "default": {
                "BACKEND": "django.core.mail.backends.locmem.EmailBackend",
            }
        }
    )
    def test_reminders_create_once_per_period_and_email(self):
        from django.core import mail

        mail.outbox = []
        self.tenant_user.email = "tenant@example.com"
        self.tenant_user.save(update_fields=["email"])
        build_accrual(self.contract, PERIOD)
        created = send_reminders(date(2026, 11, 20))
        kinds = sorted(
            notification.kind
            for notification in created
            if notification.user_id == self.tenant_user.pk
        )
        self.assertEqual(kinds, ["payment", "reading"])
        self.assertEqual(len(mail.outbox), 2)
        notification = Notification.objects.filter(
            user=self.tenant_user, kind=Notification.Kind.PAYMENT
        ).get()
        self.assertIn(self.contract.number, notification.message)
        self.assertIn("просроченная задолженность", notification.message)

        again = send_reminders(date(2026, 11, 21))
        self.assertEqual(
            [n for n in again if n.user_id == self.tenant_user.pk], []
        )
        self.assertEqual(
            Notification.objects.filter(user=self.tenant_user).count(), 2
        )


class ReceivablesTests(ManageBase):
    def setUp(self):
        self.client.force_login(self.landlord_user)

    def test_unlinked_payments_are_allocated_fifo_after_direct(self):
        previous = Accrual.objects.create(
            contract=self.contract, period=PREV, total_amount=Decimal("30000.00")
        )
        current = Accrual.objects.create(
            contract=self.contract, period=PERIOD, total_amount=Decimal("100000.00")
        )
        Payment.objects.create(
            contract=self.contract, accrual=current,
            paid_on=date(2026, 11, 15), amount=Decimal("5000.00"),
        )
        rows = contract_receivables(
            Contract.objects.filter(pk=self.contract.pk)
            .prefetch_related("accruals", "payments"),
            as_of=date(2026, 12, 31),
        )
        row = rows[0]
        residuals = {
            item["accrual"].period: item["residual"] for item in row.open_items
        }
        self.assertEqual(residuals[PREV], Decimal("30000.00"))
        self.assertEqual(residuals[PERIOD], Decimal("95000.00"))
        self.assertEqual(row.debt, Decimal("125000.00"))
        self.assertEqual(row.overdue, Decimal("125000.00"))
        self.assertEqual(row.buckets["days_61_90"], Decimal("30000.00"))
        self.assertEqual(row.buckets["days_31_60"], Decimal("95000.00"))

        Payment.objects.create(
            contract=self.contract, paid_on=date(2026, 11, 20),
            amount=Decimal("20000.00"),
        )
        rows = contract_receivables(
            Contract.objects.filter(pk=self.contract.pk)
            .prefetch_related("accruals", "payments"),
            as_of=date(2026, 12, 31),
        )
        row = rows[0]
        residuals = {
            item["accrual"].period: item["residual"] for item in row.open_items
        }
        self.assertEqual(residuals[PREV], Decimal("10000.00"))
        self.assertEqual(residuals[PERIOD], Decimal("95000.00"))
        self.assertEqual(row.debt, Decimal("105000.00"))
        self.assertEqual(previous.pk, row.open_items[0]["accrual"].pk)

    def test_due_date_uses_contract_payment_day(self):
        self.contract.payment_day = 15
        self.contract.save(update_fields=["payment_day"])
        accrual = Accrual.objects.create(
            contract=self.contract, period=date(2026, 2, 1),
            total_amount=Decimal("1000.00"),
        )
        self.assertEqual(accrual.due_date, date(2026, 2, 15))
        self.assertEqual(accrual.days_overdue(date(2026, 2, 20)), 5)

    def test_receivables_page_and_csv_export(self):
        build_accrual(self.contract, PERIOD)
        Payment.objects.create(
            contract=self.contract, paid_on=date(2026, 11, 5),
            amount=Decimal("25000.00"),
        )
        response = self.client.get(
            reverse("manage:receivables"), {"as_of": "2026-11-30"}
        )
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "Дебиторская задолженность")
        self.assertContains(response, "Петров")
        self.assertEqual(response.context["summary"]["debt"], Decimal("75000.00"))
        self.assertEqual(response.context["summary"]["overdue"], Decimal("75000.00"))
        response = self.client.get(
            reverse("manage:receivables_export"), {"as_of": "2026-11-30"}
        )
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response["Content-Type"], "text/csv; charset=utf-8")
        body = response.content.decode("utf-8-sig")
        self.assertIn("Арендатор", body)
        self.assertIn("Петров", body)
        self.assertIn("75000,00", body)


class PayablesTests(ManageBase):
    def setUp(self):
        self.client.force_login(self.landlord_user)

    def test_supplier_invoice_and_payment_flow(self):
        response = self.client.post(
            reverse("manage:supplier_create"),
            {"name": "АО Энергосбыт", "inn": "7700000111", "note": ""},
        )
        self.assertEqual(response.status_code, 302)
        supplier = Supplier.objects.get(name="АО Энергосбыт")
        self.assertEqual(supplier.owner, self.landlord)

        response = self.client.post(
            reverse("manage:payable_create"),
            {
                "supplier": supplier.pk,
                "building": self.building.pk,
                "title": "Электроэнергия за ноябрь",
                "number": "СЧ-100",
                "period": "2026-11-01",
                "issued_on": "2026-11-30",
                "due_on": "2026-12-15",
                "amount": "50000.00",
                "note": "",
            },
        )
        self.assertEqual(response.status_code, 302)
        invoice = SupplierInvoice.objects.get(title="Электроэнергия за ноябрь")
        self.assertEqual(invoice.supplier, supplier)
        self.assertEqual(invoice.building, self.building)
        self.assertEqual(invoice.debt, Decimal("50000.00"))
        detail = self.client.get(
            reverse("manage:payable_detail", args=[invoice.pk])
        )
        self.assertEqual(detail.status_code, 200)
        self.assertContains(detail, "Электроэнергия за ноябрь")
        self.assertContains(detail, "АО Энергосбыт")

        response = self.client.post(
            reverse("manage:payable_payment_create", args=[invoice.pk]),
            {"paid_on": "2026-12-01", "amount": "20000.00", "note": "Часть"},
        )
        self.assertEqual(response.status_code, 302)
        payment = SupplierPayment.objects.get(invoice=invoice)
        self.assertEqual(payment.created_by, self.landlord_user)
        invoice = SupplierInvoice.objects.get(pk=invoice.pk)
        self.assertEqual(invoice.paid_amount, Decimal("20000.00"))
        self.assertEqual(invoice.debt, Decimal("30000.00"))
        response = self.client.get(reverse("manage:payables"), {"show": "all"})
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "Электроэнергия за ноябрь")
        self.assertEqual(response.context["total_debt"], Decimal("30000.00"))

    def test_payables_actions_require_finance_permission(self):
        User = get_user_model()
        manager = User.objects.create_user(
            username="payables_reader", password="pass12345",
            role=User.Role.LANDLORD,
        )
        membership = OwnerMembership.objects.create(
            user=manager, owner=self.landlord, role=OwnerMembership.Role.MANAGER,
            permissions=["properties"],
        )
        membership.buildings.set([self.building])
        self.client.force_login(manager)
        self.assertEqual(
            self.client.get(reverse("manage:payables")).status_code, 200
        )
        self.assertEqual(
            self.client.get(reverse("manage:payable_create")).status_code, 403
        )
        self.assertEqual(
            self.client.get(reverse("manage:supplier_create")).status_code, 403
        )


class TaxesTests(ManageBase):
    def setUp(self):
        self.client.force_login(self.landlord_user)

    def test_tax_charge_create_and_mark_paid(self):
        response = self.client.post(
            reverse("manage:tax_create"),
            {
                "kind": "property",
                "title": "Налог на имущество за 2026",
                "building": self.building.pk,
                "land_plot": "",
                "period": "2026-11-01",
                "amount": "12000.00",
                "due_on": "2026-12-15",
                "paid_on": "",
                "note": "",
            },
        )
        self.assertEqual(response.status_code, 302)
        tax = TaxCharge.objects.get(title="Налог на имущество за 2026")
        self.assertEqual(tax.owner, self.landlord)
        self.assertEqual(tax.building, self.building)
        self.assertFalse(tax.is_paid)

        response = self.client.post(reverse("manage:tax_pay", args=[tax.pk]))
        self.assertEqual(response.status_code, 302)
        tax.refresh_from_db()
        self.assertTrue(tax.is_paid)
        self.assertIsNotNone(tax.paid_on)
        page = self.client.get(reverse("manage:taxes"))
        self.assertEqual(page.status_code, 200)
        self.assertContains(page, "Налог на имущество за 2026")


class ReportsTests(ManageBase):
    def setUp(self):
        self.client.force_login(self.landlord_user)

    def test_reports_page_and_csv_exports(self):
        build_accrual(self.contract, PERIOD)
        Payment.objects.create(
            contract=self.contract, paid_on=date(2026, 11, 15),
            amount=Decimal("1000.00"), purpose="Аванс",
        )
        supplier = Supplier.objects.create(
            owner=self.landlord, name="АО Энергосбыт"
        )
        SupplierInvoice.objects.create(
            supplier=supplier, building=self.building, title="Счёт за свет",
            period=PERIOD, due_on=date(2026, 11, 30), amount=Decimal("5000.00"),
        )
        TaxCharge.objects.create(
            owner=self.landlord, building=self.building,
            kind=TaxCharge.Kind.PROPERTY, title="Налог на имущество",
            period=PERIOD, amount=Decimal("700.00"),
        )
        filters = {"date_from": "2026-11-01", "date_to": "2026-11-30"}
        response = self.client.get(reverse("manage:reports"), filters)
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "Отчёты и выгрузки")
        self.assertEqual(response.context["accruals_count"], 1)
        self.assertEqual(response.context["payments_count"], 1)
        self.assertEqual(response.context["payables_count"], 1)
        self.assertEqual(response.context["taxes_count"], 1)
        self.assertEqual(response.context["accruals_total"], Decimal("100000.00"))
        self.assertEqual(response.context["payments_total"], Decimal("1000.00"))

        accruals = self.client.get(reverse("manage:report_accruals_csv"), filters)
        self.assertEqual(accruals["Content-Type"], "text/csv; charset=utf-8")
        accruals_body = accruals.content.decode("utf-8-sig")
        self.assertIn("100000,00", accruals_body)
        self.assertIn("Петров", accruals_body)
        payments = self.client.get(reverse("manage:report_payments_csv"), filters)
        self.assertIn("1000,00", payments.content.decode("utf-8-sig"))
        payables = self.client.get(reverse("manage:report_payables_csv"), filters)
        self.assertIn("АО Энергосбыт", payables.content.decode("utf-8-sig"))
        taxes = self.client.get(reverse("manage:report_taxes_csv"), filters)
        self.assertIn("Налог на имущество", taxes.content.decode("utf-8-sig"))


class TeamPanelTests(ManageBase):
    @classmethod
    def setUpTestData(cls):
        super().setUpTestData()
        cls.other_building = Building.objects.create(
            landlord=cls.landlord, name="Второе здание", address="Москва",
            total_area=Decimal("500.00"),
        )
        cls.other_premises = Premises.objects.create(
            building=cls.other_building, number="201", area=Decimal("50.00")
        )
        cls.other_tenant = Tenant.objects.create(
            kind=Tenant.Kind.LLC, name="ООО Второй арендатор", owner=cls.landlord
        )
        cls.other_contract = Contract.objects.create(
            number="2", signed_on=date(2026, 1, 1), starts_on=date(2026, 1, 1),
            tenant=cls.other_tenant, premises=cls.other_premises,
            area=Decimal("50.00"), rent_rate=Decimal("1000.00"),
        )

    def test_owner_creates_manager(self):
        self.client.force_login(self.landlord_user)
        response = self.client.post(
            reverse("manage:team_create"),
            {
                "last_name": "Иванов", "first_name": "Иван",
                "patronymic": "Иванович", "phone": "+7 900 111-22-33",
                "email": "Manager@Example.com", "role": "manager",
                "permissions": ["properties", "metering"],
                "buildings": [self.building.pk],
            },
            follow=True,
        )
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "Пароль показывается один раз")
        password = re.search(
            r"пароль: ([A-Za-z0-9]+)", response.content.decode()
        ).group(1)
        User = get_user_model()
        user = User.objects.get(username="manager@example.com")
        self.assertEqual(user.display_name, "Иванов И.И.")
        self.assertEqual(user.phone, "+7 900 111-22-33")
        membership = user.owner_membership
        self.assertEqual(membership.owner, self.landlord)
        self.assertEqual(membership.role, OwnerMembership.Role.MANAGER)
        self.assertEqual(set(membership.effective_permissions()), {"properties", "metering"})
        self.assertEqual(list(membership.buildings.all()), [self.building])
        self.client.logout()
        self.assertTrue(
            self.client.login(username="manager@example.com", password=password)
        )

    def test_manager_sees_only_assigned_building(self):
        User = get_user_model()
        manager = User.objects.create_user(
            username="manager", password="pass12345", role=User.Role.LANDLORD
        )
        membership = OwnerMembership.objects.create(
            user=manager, owner=self.landlord, role=OwnerMembership.Role.MANAGER,
            permissions=["properties", "contracts"],
        )
        membership.buildings.set([self.building])
        self.client.force_login(manager)

        self.assertEqual(
            self.client.get(reverse("manage:building_detail", args=[self.building.pk])).status_code,
            200,
        )
        self.assertEqual(
            self.client.get(reverse("manage:building_detail", args=[self.other_building.pk])).status_code,
            404,
        )
        self.assertEqual(
            self.client.get(reverse("manage:building_passport", args=[self.other_building.pk])).status_code,
            404,
        )
        buildings = self.client.get(reverse("manage:buildings"))
        self.assertContains(buildings, self.building.name)
        self.assertNotContains(buildings, self.other_building.name)
        contracts = self.client.get(reverse("manage:contracts"))
        self.assertContains(contracts, "№ 1")
        self.assertNotContains(contracts, "№ 2")
        self.assertEqual(
            self.client.get(reverse("manage:contract_detail", args=[self.other_contract.pk])).status_code,
            404,
        )
        self.assertNotContains(
            self.client.get(reverse("manage:premise_create")),
            self.other_building.name,
        )
        self.assertEqual(self.client.get(reverse("manage:team")).status_code, 403)

    def test_manager_action_permissions(self):
        User = get_user_model()
        manager = User.objects.create_user(
            username="manager2", password="pass12345", role=User.Role.LANDLORD
        )
        membership = OwnerMembership.objects.create(
            user=manager, owner=self.landlord, role=OwnerMembership.Role.MANAGER,
            permissions=["properties"],
        )
        membership.buildings.set([self.building])
        self.client.force_login(manager)

        self.assertEqual(
            self.client.get(reverse("manage:building_edit", args=[self.building.pk])).status_code,
            200,
        )
        self.assertEqual(self.client.get(reverse("manage:tenant_create")).status_code, 403)
        self.assertEqual(self.client.get(reverse("manage:accrual_create")).status_code, 403)
        self.assertEqual(self.client.get(reverse("manage:equipment_create")).status_code, 403)
        self.assertEqual(self.client.get(reverse("manage:readings")).status_code, 200)
        response = self.client.post(
            reverse("manage:readings"),
            {"period": "2026-11", "kind": "all", f"meter_{self.meter.pk}": "1001"},
        )
        self.assertEqual(response.status_code, 403)

    def test_team_edit_updates_permissions_and_last_owner_is_protected(self):
        self.client.force_login(self.landlord_user)
        User = get_user_model()
        manager = User.objects.create_user(
            username="manager3", password="pass12345", role=User.Role.LANDLORD
        )
        membership = OwnerMembership.objects.create(
            user=manager, owner=self.landlord, role=OwnerMembership.Role.MANAGER,
            permissions=["properties"],
        )
        membership.buildings.set([self.building])
        form_response = self.client.get(
            reverse("manage:team_edit", args=[membership.pk])
        )
        self.assertEqual(form_response.status_code, 200)
        self.assertEqual(
            list(form_response.context["form"]["buildings"].value()),
            [self.building.pk],
        )
        self.assertEqual(
            list(form_response.context["form"]["permissions"].value()),
            ["properties"],
        )
        response = self.client.post(
            reverse("manage:team_edit", args=[membership.pk]),
            {
                "role": "viewer", "permissions": [],
                "buildings": [self.other_building.pk],
            },
        )
        self.assertEqual(response.status_code, 302)
        membership.refresh_from_db()
        self.assertEqual(membership.role, OwnerMembership.Role.VIEWER)
        self.assertEqual(list(membership.buildings.all()), [self.other_building])

        response = self.client.post(
            reverse("manage:team_edit", args=[self.owner_membership.pk]),
            {
                "role": "manager", "permissions": ["properties"],
                "buildings": [self.building.pk],
            },
        )
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "В контуре должен остаться хотя бы один владелец")
        self.owner_membership.refresh_from_db()
        self.assertEqual(self.owner_membership.role, OwnerMembership.Role.OWNER)

    def test_team_delete_removes_access(self):
        self.client.force_login(self.landlord_user)
        User = get_user_model()
        manager = User.objects.create_user(
            username="manager4", password="pass12345", role=User.Role.LANDLORD
        )
        membership = OwnerMembership.objects.create(
            user=manager, owner=self.landlord, role=OwnerMembership.Role.MANAGER,
        )
        membership.buildings.set([self.building])
        response = self.client.post(reverse("manage:team_delete", args=[membership.pk]))
        self.assertEqual(response.status_code, 302)
        manager.refresh_from_db()
        self.assertFalse(OwnerMembership.objects.filter(pk=membership.pk).exists())
        self.assertFalse(manager.is_active)
        self.assertFalse(self.client.login(username="manager4", password="pass12345"))


class OwnerIsolationTests(ManageBase):
    @classmethod
    def setUpTestData(cls):
        super().setUpTestData()
        User = get_user_model()
        cls.other_owner = Landlord.objects.create(
            kind=Landlord.Kind.LLC, name="ООО Другой собственник"
        )
        cls.other_user = User.objects.create_user(
            username="other_owner", password="pass12345", role=User.Role.LANDLORD
        )
        OwnerMembership.objects.create(
            user=cls.other_user, owner=cls.other_owner,
            role=OwnerMembership.Role.OWNER,
        )
        cls.other_building = Building.objects.create(
            landlord=cls.other_owner, name="Чужое здание",
            address="Другой адрес", total_area=Decimal("700.00"),
        )
        cls.other_premises = Premises.objects.create(
            building=cls.other_building, number="1", area=Decimal("50.00")
        )
        cls.other_service = UtilityService.objects.create(
            building=cls.other_building, kind=UtilityService.Kind.ELECTRICITY,
            name="Чужая услуга", allocation=UtilityService.Allocation.METER,
            tariff=Decimal("5.0000"),
        )
        cls.other_tenant = Tenant.objects.create(
            kind=Tenant.Kind.LLC, name="ООО Чужой арендатор", owner=cls.other_owner
        )
        cls.other_contract = Contract.objects.create(
            number="999", signed_on=date(2026, 1, 1), starts_on=date(2026, 1, 1),
            tenant=cls.other_tenant, premises=cls.other_premises,
            area=Decimal("50.00"), rent_rate=Decimal("1000.00"),
        )
        cls.other_equipment = Equipment.objects.create(
            name="Чужое оборудование", owner=cls.other_owner,
            monthly_rate=Decimal("1000.00"),
        )

    def setUp(self):
        self.client.force_login(self.landlord_user)

    def test_other_owner_objects_are_not_accessible(self):
        self.assertEqual(
            self.client.get(reverse("manage:building_detail", args=[self.other_building.pk])).status_code,
            404,
        )
        self.assertEqual(
            self.client.get(reverse("manage:building_passport", args=[self.other_building.pk])).status_code,
            404,
        )
        self.assertEqual(
            self.client.get(reverse("manage:tenant_detail", args=[self.other_tenant.pk])).status_code,
            404,
        )
        self.assertEqual(
            self.client.get(reverse("manage:contract_detail", args=[self.other_contract.pk])).status_code,
            404,
        )
        self.assertEqual(
            self.client.get(reverse("manage:equipment_edit", args=[self.other_equipment.pk])).status_code,
            404,
        )
        self.assertEqual(
            self.client.get(reverse("manage:service_edit", args=[self.other_service.pk])).status_code,
            404,
        )
        self.assertEqual(
            self.client.get(reverse("manage:tenant_edit", args=[self.other_tenant.pk])).status_code,
            404,
        )

    def test_lists_do_not_show_other_owner_data(self):
        self.assertNotContains(
            self.client.get(reverse("manage:buildings")), self.other_building.name
        )
        self.assertNotContains(
            self.client.get(reverse("manage:tenants")), self.other_tenant.name
        )
        self.assertNotContains(
            self.client.get(reverse("manage:contracts")), "№ 999"
        )
        self.assertNotContains(
            self.client.get(reverse("manage:equipment")), self.other_equipment.name
        )
        contract_form = self.client.get(reverse("manage:contract_create"))
        self.assertContains(contract_form, self.tenant.name)
        self.assertNotContains(contract_form, self.other_tenant.name)

    def test_accrual_generate_is_limited_to_owner_buildings(self):
        response = self.client.post(
            reverse("manage:accrual_generate"), {"period": "2026-11"}
        )
        self.assertEqual(response.status_code, 302)
        self.assertTrue(
            Accrual.objects.filter(contract=self.contract, period=PERIOD).exists()
        )
        self.assertFalse(
            Accrual.objects.filter(contract=self.other_contract, period=PERIOD).exists()
        )

    def test_receivables_registry_is_limited_to_owner(self):
        build_accrual(self.contract, PERIOD)
        build_accrual(self.other_contract, PERIOD)
        response = self.client.get(
            reverse("manage:receivables"),
            {"as_of": "2026-11-30", "show": "all"},
        )
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, self.tenant.name)
        self.assertNotContains(response, self.other_tenant.name)
        export = self.client.get(
            reverse("manage:receivables_export"),
            {"as_of": "2026-11-30", "show": "all"},
        )
        self.assertNotIn(self.other_tenant.name, export.content.decode("utf-8-sig"))
        report = self.client.get(
            reverse("manage:report_accruals_csv"),
            {"date_from": "2026-11-01", "date_to": "2026-11-30"},
        )
        self.assertNotIn(self.other_tenant.name, report.content.decode("utf-8-sig"))

    def test_payables_and_taxes_are_limited_to_owner(self):
        other_supplier = Supplier.objects.create(
            owner=self.other_owner, name="Чужой поставщик"
        )
        other_invoice = SupplierInvoice.objects.create(
            supplier=other_supplier, building=self.other_building,
            title="Чужой счёт", amount=Decimal("100.00"),
        )
        other_tax = TaxCharge.objects.create(
            owner=self.other_owner, building=self.other_building,
            kind=TaxCharge.Kind.PROPERTY, title="Чужой налог",
            period=PERIOD, amount=Decimal("50.00"),
        )
        payables = self.client.get(reverse("manage:payables"), {"show": "all"})
        self.assertNotContains(payables, "Чужой счёт")
        self.assertNotContains(payables, "Чужой поставщик")
        self.assertEqual(
            self.client.get(
                reverse("manage:payable_detail", args=[other_invoice.pk])
            ).status_code,
            404,
        )
        taxes = self.client.get(reverse("manage:taxes"))
        self.assertNotContains(taxes, "Чужой налог")
        self.assertEqual(
            self.client.get(reverse("manage:tax_edit", args=[other_tax.pk])).status_code,
            404,
        )
