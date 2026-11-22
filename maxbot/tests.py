from datetime import timedelta

from asgiref.sync import async_to_sync
from django.test import TestCase
from django.utils import timezone

from accounts.models import User
from contracts.models import Tenant
from maxbot import services
from maxbot.models import MaxLinkToken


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
