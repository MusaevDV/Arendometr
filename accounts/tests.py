from django.contrib.auth import get_user_model
from django.test import TestCase
from django.urls import reverse

from accounts.models import OwnerMembership
from buildings.models import Landlord
from contracts.models import Tenant, TenantMembership


class UserDisplayNameTests(TestCase):
    def test_display_name_is_last_name_and_initials(self):
        User = get_user_model()
        user = User(
            username="ivanov",
            last_name="Иванов",
            first_name="Иван",
            patronymic="Иванович",
        )
        self.assertEqual(user.display_name, "Иванов И.И.")
        self.assertEqual(user.get_full_name(), "Иванов Иван Иванович")
        self.assertEqual(str(user), "Иванов И.И.")
        user.patronymic = ""
        self.assertEqual(user.display_name, "Иванов И.")
        user.last_name = ""
        self.assertEqual(user.display_name, "Иван")
        user.first_name = ""
        self.assertEqual(user.display_name, "ivanov")


class ProfileViewTests(TestCase):
    def setUp(self):
        User = get_user_model()
        self.user = User.objects.create_user(
            username="tenant@example.com",
            password="pass12345",
            email="tenant@example.com",
            first_name="Иван",
            last_name="Иванов",
            role=User.Role.TENANT,
        )

    def test_profile_requires_login(self):
        response = self.client.get(reverse("profile"))
        self.assertEqual(response.status_code, 302)
        self.assertIn("/login/", response.url)

    def test_profile_updates_fio_phone_email_and_membership_phone(self):
        tenant = Tenant.objects.create(kind=Tenant.Kind.INDIVIDUAL, name="Иванов Иван")
        membership = TenantMembership.objects.create(
            tenant=tenant,
            user=self.user,
            role=TenantMembership.Role.DIRECTOR,
            phone="",
        )
        self.client.force_login(self.user)
        response = self.client.get(reverse("profile"))
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "Личные данные")
        response = self.client.post(
            reverse("profile"),
            {
                "last_name": "Петров",
                "first_name": "Пётр",
                "patronymic": "Петрович",
                "phone": "+7 900 123-45-67",
                "email": "petr@example.com",
            },
            follow=True,
        )
        self.assertEqual(response.status_code, 200)
        self.user.refresh_from_db()
        membership.refresh_from_db()
        self.assertEqual(self.user.display_name, "Петров П.П.")
        self.assertEqual(self.user.phone, "+7 900 123-45-67")
        self.assertEqual(self.user.email, "petr@example.com")
        self.assertEqual(self.user.username, "petr@example.com")
        self.assertEqual(membership.phone, "+7 900 123-45-67")
        self.assertContains(response, "Профиль сохранён")

    def test_profile_rejects_email_already_used_by_another_user(self):
        User = get_user_model()
        User.objects.create_user(
            username="other@example.com",
            password="pass12345",
            email="other@example.com",
            role=User.Role.TENANT,
        )
        self.client.force_login(self.user)
        response = self.client.post(
            reverse("profile"),
            {
                "last_name": "Иванов",
                "first_name": "Иван",
                "patronymic": "",
                "phone": "",
                "email": "other@example.com",
            },
        )
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "Пользователь с таким email уже существует")
        self.user.refresh_from_db()
        self.assertEqual(self.user.email, "tenant@example.com")

    def test_owner_profile_uses_manage_shell(self):
        User = get_user_model()
        owner_user = User.objects.create_user(
            username="owner@example.com",
            password="pass12345",
            email="owner@example.com",
            first_name="Иван",
            last_name="Иванов",
            role=User.Role.LANDLORD,
        )
        landlord = Landlord.objects.create(name="ИП Иванов")
        OwnerMembership.objects.create(
            user=owner_user,
            owner=landlord,
            role=OwnerMembership.Role.OWNER,
        )
        self.client.force_login(owner_user)
        response = self.client.get(reverse("profile"))
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, 'data-section="profile"')
        self.assertContains(response, "Мой профиль")
        self.assertContains(response, "Иванов И.")
