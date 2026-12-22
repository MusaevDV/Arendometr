from datetime import timedelta
from decimal import Decimal

from asgiref.sync import async_to_sync
from django.test import TestCase
from django.utils import timezone

from accounts.models import User
from contracts.models import Tenant
from maxbot import services
from maxbot.models import MaxLinkToken


class RoleTests(TestCase):
    def test_role_follows_membership_and_rejects_inactive(self):
        from accounts.models import OwnerMembership
        from buildings.models import Landlord

        owner = Landlord.objects.create(
            kind=Landlord.Kind.IP, name="ИП Владелец"
        )
        staff = User.objects.create_user(
            "owner_staff", password="x", role=User.Role.LANDLORD
        )
        membership = OwnerMembership.objects.create(
            user=staff, owner=owner, role=OwnerMembership.Role.MANAGER
        )
        self.assertEqual(services._role_for(staff), services.ROLE_LANDLORD)
        staff.is_active = False
        staff.save(update_fields=["is_active"])
        self.assertEqual(services._role_for(staff), services.ROLE_GUEST)
        membership.delete()
        orphan = User.objects.create_user(
            "orphan_landlord", password="x", role=User.Role.LANDLORD
        )
        self.assertEqual(services._role_for(orphan), services.ROLE_GUEST)

    def test_tenant_membership_gives_tenant_role_and_display_name(self):
        from contracts.models import Tenant, TenantMembership

        tenant = Tenant.objects.create(kind=Tenant.Kind.IP, name="ИП Арендатор")
        staff = User.objects.create_user(
            "tenant_staff", password="x", role=User.Role.LANDLORD
        )
        TenantMembership.objects.create(
            tenant=tenant, user=staff, role=TenantMembership.Role.ACCOUNTANT
        )
        self.assertEqual(services._role_for(staff), services.ROLE_TENANT)
        self.assertEqual(services._display_name(staff), tenant.display_name)

    def test_membership_user_sees_tenant_contracts(self):
        from datetime import date
        from decimal import Decimal

        from buildings.models import Building, Premises
        from contracts.models import Contract, Tenant, TenantMembership

        tenant = Tenant.objects.create(kind=Tenant.Kind.IP, name="ИП Арендатор")
        staff = User.objects.create_user(
            "member_reader", password="x", role=User.Role.LANDLORD
        )
        TenantMembership.objects.create(
            tenant=tenant, user=staff, role=TenantMembership.Role.EMPLOYEE
        )
        building = Building.objects.create(
            name="БЦ", address="Москва", total_area=Decimal("1000.00")
        )
        premises = Premises.objects.create(
            building=building, number="1", area=Decimal("100.00")
        )
        contract = Contract.objects.create(
            number="M-1", signed_on=date(2026, 1, 1),
            starts_on=date(2026, 1, 1), tenant=tenant, premises=premises,
            area=Decimal("100.00"), rent_rate=Decimal("1000.00"),
        )
        contracts = async_to_sync(services.tenant_contracts)(staff)
        self.assertEqual([item.pk for item in contracts], [contract.pk])


class ConsumeLinkTests(TestCase):
    def setUp(self):
        self.user = User.objects.create_user("t1", password="x", role=User.Role.TENANT)
        self.tenant = Tenant.objects.create(kind=Tenant.Kind.IP, name="ИП Тест", user=self.user)

    def test_binds_account(self):
        link = services.create_tenant_link(self.tenant)
        account = services.consume_link(link.token, 12345)
        self.assertEqual(account.user, self.user)
        link.refresh_from_db()
        self.assertIsNotNone(link.used_at)

    def test_expired_link_rejected(self):
        link = services.create_tenant_link(self.tenant)
        MaxLinkToken.objects.filter(pk=link.pk).update(
            expires_at=timezone.now() - timedelta(minutes=1)
        )
        with self.assertRaises(services.LinkError):
            services.consume_link(link.token, 12345)

    def test_second_use_rejected(self):
        link = services.create_tenant_link(self.tenant)
        services.consume_link(link.token, 12345)
        with self.assertRaises(services.LinkError):
            services.consume_link(link.token, 99999)

class ContractCardTests(TestCase):
    """Карточка договора не должна ходить в БД из async-хендлера."""

    def setUp(self):
        from datetime import date
        from decimal import Decimal

        from buildings.models import Building, Premises
        from contracts.models import Contract
        from equipment.models import ContractEquipment, Equipment

        self.user = User.objects.create_user("card_tenant", password="x", role=User.Role.TENANT)
        tenant = Tenant.objects.create(kind=Tenant.Kind.IP, name="Карточка", user=self.user)
        building = Building.objects.create(
            name="БЦ", address="ул. Тестовая, 1", total_area=Decimal("1000")
        )
        premises = Premises.objects.create(building=building, number="1", area=Decimal("50"))
        contract = Contract.objects.create(
            number="АР-ТЕСТ",
            signed_on=date(2026, 1, 1),
            starts_on=date(2026, 1, 1),
            tenant=tenant,
            premises=premises,
            area=Decimal("50"),
            rent_rate=Decimal("1000"),
        )
        equipment = Equipment.objects.create(name="Кондиционер", monthly_rate=Decimal("500"))
        ContractEquipment.objects.create(
            contract=contract,
            equipment=equipment,
            quantity=2,
            monthly_rate=Decimal("500"),
        )

    def test_card_renders_without_queries(self):
        from django.db import connection
        from django.test.utils import CaptureQueriesContext

        from maxbot import services, ui

        contracts = async_to_sync(services.tenant_contracts)(self.user)
        with CaptureQueriesContext(connection) as queries:
            card = ui.contract_card(contracts[0])

        self.assertEqual(len(queries), 0, "карточка договора не должна делать запросы")
        self.assertIn("АР-ТЕСТ", card)
        self.assertIn("Оборудование: 1 000,00 ₽", card)
        self.assertIn("Файл договора не загружен", card)

    def test_card_marks_uploaded_file(self):
        from django.core.files.base import ContentFile

        from maxbot import services, ui

        contract = async_to_sync(services.tenant_contracts)(self.user)[0]
        contract.file.save("test.pdf", ContentFile(b"%PDF-1.4 test"), save=True)
        try:
            self.assertIn("Файл договора: PDF", ui.contract_card(contract))
        finally:
            contract.file.delete(save=True)


class ReadingValueTests(TestCase):
    def test_accepts_comma_and_spaces(self):
        self.assertEqual(services.parse_reading_value("1 234,5"), Decimal("1234.5"))

    def test_rejects_text(self):
        with self.assertRaises(services.ReadingError):
            services.parse_reading_value("привет")

    def test_rejects_lower_than_base(self):
        with self.assertRaises(services.ReadingError):
            services.check_reading_value(Decimal("10"), Decimal("20"))

    def test_rejects_huge_number(self):
        with self.assertRaises(services.ReadingError):
            services.check_reading_value(Decimal("200000"), Decimal("0"))


class SaveReadingTests(TestCase):
    def setUp(self):
        from datetime import date

        from buildings.models import Building, Premises
        from contracts.models import Contract
        from metering.models import Meter, UtilityService

        self.user = User.objects.create_user(
            "reading_tenant", password="x", role=User.Role.TENANT
        )
        tenant = Tenant.objects.create(kind=Tenant.Kind.IP, name="Показания", user=self.user)
        building = Building.objects.create(
            name="БЦ", address="ул. Вторая, 2", total_area=Decimal("1000")
        )
        premises = Premises.objects.create(building=building, number="5", area=Decimal("30"))
        Contract.objects.create(
            number="АР-ЧТ",
            signed_on=date(2026, 1, 1),
            starts_on=date(2026, 1, 1),
            tenant=tenant,
            premises=premises,
            area=Decimal("30"),
        )
        service = UtilityService.objects.create(
            building=building,
            kind=UtilityService.Kind.ELECTRICITY,
            name="Электричество",
        )
        self.meter = Meter.objects.create(
            premises=premises,
            service=service,
            serial_number="E-1",
            initial_value=Decimal("100"),
        )

    def test_saves_reading(self):
        reading = async_to_sync(services.save_reading)(
            self.user, self.meter.pk, Decimal("150")
        )
        self.assertEqual(reading.submitted_by, self.user)
        self.assertEqual(reading.value, Decimal("150"))

    def test_rejects_lower_value(self):
        with self.assertRaises(services.ReadingError):
            async_to_sync(services.save_reading)(self.user, self.meter.pk, Decimal("50"))

    def test_rejects_duplicate(self):
        async_to_sync(services.save_reading)(self.user, self.meter.pk, Decimal("150"))
        with self.assertRaises(services.ReadingError):
            async_to_sync(services.save_reading)(self.user, self.meter.pk, Decimal("160"))

    def test_rejects_foreign_meter(self):
        other = User.objects.create_user(
            "other_tenant", password="x", role=User.Role.TENANT
        )
        with self.assertRaises(services.ReadingError):
            async_to_sync(services.save_reading)(other, self.meter.pk, Decimal("150"))
