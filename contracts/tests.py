from datetime import date
from decimal import Decimal

from django.contrib.auth import get_user_model
from django.test import TestCase
from django.urls import reverse

from .models import Tenant


class TenantAccountActionTests(TestCase):
    def setUp(self):
        User = get_user_model()
        self.admin = User.objects.create_superuser(
            username="root", password="pass12345", email="root@example.com"
        )
        self.tenant = Tenant.objects.create(kind=Tenant.Kind.IP, name="Петров", email="petrov@example.com")

    def test_action_creates_linked_user(self):
        self.client.force_login(self.admin)
        response = self.client.post(
            reverse("admin:contracts_tenant_changelist"),
            {"action": "create_user_account", "_selected_action": [self.tenant.pk]},
            follow=True,
        )
        self.assertEqual(response.status_code, 200)
        self.tenant.refresh_from_db()
        self.assertIsNotNone(self.tenant.user)
        self.assertEqual(self.tenant.user.username, "petrov")
        self.assertEqual(self.tenant.user.role, get_user_model().Role.TENANT)


class ContractAdminTests(TestCase):
    def setUp(self):
        User = get_user_model()
        self.admin = User.objects.create_superuser(
            username="root2", password="pass12345", email="root2@example.com"
        )

    def test_add_contract_page_renders(self):
        self.client.force_login(self.admin)
        response = self.client.get(reverse("admin:contracts_contract_add"))
        self.assertEqual(response.status_code, 200)
