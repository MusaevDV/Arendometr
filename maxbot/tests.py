from datetime import timedelta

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