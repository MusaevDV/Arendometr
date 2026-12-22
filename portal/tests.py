from datetime import date, timedelta
from decimal import Decimal
import re

import tempfile

from django.contrib.auth import get_user_model
from django.test import TestCase, override_settings
from django.urls import reverse
from django.utils import timezone

from accounts.models import OwnerMembership
from billing.models import Accrual, Payment, PaymentRequest
from billing.services import build_accrual, month_start
from buildings.models import Building, Landlord, Premises
from contracts.models import Contract, Tenant, TenantMembership
from documents.services import build_documents
from metering.models import Meter, MeterReading, UtilityService
from equipment.models import ContractEquipment, Equipment
from maxbot.models import MaxLinkToken
from notifications.models import Notification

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

    def test_contract_card_uses_vertical_facts(self):
        self.client.force_login(self.user)
        response = self.client.get(reverse("portal:dashboard"))
        self.assertContains(response, 'class="facts contract-facts"')
        self.assertContains(response, "contract-period")

    def test_accrual_tables_do_not_show_per_accrual_debt(self):
        self.client.force_login(self.user)
        for view_name in ("dashboard", "accruals"):
            response = self.client.get(reverse(f"portal:{view_name}"))
            self.assertNotContains(response, "Долг</th>")
        response = self.client.get(
            reverse("portal:accrual_detail", args=[self.accrual.pk])
        )
        self.assertNotContains(response, "К оплате")

    def test_terminated_contract_archived_only_without_debt(self):
        self.contract.status = Contract.Status.TERMINATED
        self.contract.save(update_fields=["status"])
        self.client.force_login(self.user)
        response = self.client.get(reverse("portal:dashboard"))
        self.assertIn(self.contract, list(response.context["contracts"]))
        self.assertNotIn(self.contract, list(response.context["archived_contracts"]))
        self.assertContains(response, "перейдут в архив после погашения")
        response = self.client.get(reverse("portal:accruals"))
        self.assertIn(self.accrual, list(response.context["accruals"]))
        self.assertNotIn(self.accrual, list(response.context["archived_accruals"]))

        Payment.objects.create(
            contract=self.contract,
            paid_on=timezone.localdate(),
            amount=self.accrual.total_amount,
        )
        response = self.client.get(reverse("portal:dashboard"))
        self.assertNotIn(self.contract, list(response.context["contracts"]))
        self.assertIn(self.contract, list(response.context["archived_contracts"]))
        self.assertContains(response, "Архив договоров")
        response = self.client.get(reverse("portal:accruals"))
        self.assertNotIn(self.accrual, list(response.context["accruals"]))
        self.assertIn(self.accrual, list(response.context["archived_accruals"]))
        self.assertContains(response, "Архив начислений")
        response = self.client.get(reverse("portal:contracts"))
        self.assertNotIn(self.contract, list(response.context["contracts"]))
        self.assertIn(self.contract, list(response.context["archived_contracts"]))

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
        self.assertEqual(response["Content-Type"], "application/pdf")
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

    def test_payment_report_creates_pending_request(self):
        from billing.services import confirm_payment_request

        self.client.force_login(self.user)
        response = self.client.post(
            reverse("portal:payment_create"),
            {"accrual": self.accrual.pk, "amount": "5000.00"},
        )
        self.assertEqual(response.status_code, 302)
        payment_request = PaymentRequest.objects.get(accrual=self.accrual)
        self.assertEqual(payment_request.amount, Decimal("5000.00"))
        self.assertEqual(payment_request.status, PaymentRequest.Status.PENDING)
        self.assertEqual(payment_request.reported_on, timezone.localdate())
        self.assertFalse(self.accrual.payments.exists())
        self.assertEqual(self.accrual.debt, self.accrual.total_amount)

        confirmed = confirm_payment_request(payment_request.pk, self.landlord_user)
        self.assertEqual(confirmed.status, PaymentRequest.Status.CONFIRMED)
        self.assertIsNotNone(confirmed.payment)
        self.assertEqual(confirmed.payment.paid_on, timezone.localdate())
        self.assertEqual(self.accrual.debt, self.accrual.total_amount - Decimal("5000.00"))

    def test_tenant_team_page_creates_member_with_login(self):
        self.client.force_login(self.user)
        response = self.client.get(reverse("portal:team"))
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "Руководитель")
        directorship = TenantMembership.objects.get(user=self.user)
        self.assertEqual(directorship.tenant, self.tenant)
        self.assertTrue(directorship.is_director)
        self.assertTrue(directorship.is_primary)

        response = self.client.post(
            reverse("portal:team_create"),
            {
                "last_name": "Иванова", "first_name": "Анна",
                "patronymic": "Александровна",
                "email": "Accountant@Example.com", "role": "accountant",
                "position": "Главный бухгалтер", "phone": "+7 900 000-00-00",
                "is_primary": "",
            },
            follow=True,
        )
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "Пароль показывается один раз")
        password = re.search(
            r"пароль: ([A-Za-z0-9]+)", response.content.decode()
        ).group(1)
        User = get_user_model()
        staff = User.objects.get(username="accountant@example.com")
        self.assertEqual(staff.role, User.Role.TENANT)
        self.assertEqual(staff.display_name, "Иванова А.А.")
        self.assertEqual(staff.phone, "+7 900 000-00-00")
        membership = staff.tenant_membership
        self.assertEqual(membership.tenant, self.tenant)
        self.assertEqual(membership.role, TenantMembership.Role.ACCOUNTANT)
        self.assertEqual(membership.position, "Главный бухгалтер")
        self.assertEqual(membership.phone, "+7 900 000-00-00")

        self.client.logout()
        self.assertTrue(
            self.client.login(username="accountant@example.com", password=password)
        )
        self.assertEqual(self.client.get(reverse("portal:dashboard")).status_code, 200)
        self.assertEqual(self.client.get(reverse("portal:team")).status_code, 403)

    def test_tenant_roles_restrict_payment_and_team(self):
        User = get_user_model()
        accountant = User.objects.create_user(
            username="accountant", password="pass12345", role=User.Role.TENANT
        )
        TenantMembership.objects.create(
            tenant=self.tenant, user=accountant,
            role=TenantMembership.Role.ACCOUNTANT,
        )
        employee = User.objects.create_user(
            username="employee", password="pass12345", role=User.Role.TENANT
        )
        TenantMembership.objects.create(
            tenant=self.tenant, user=employee,
            role=TenantMembership.Role.EMPLOYEE,
        )
        self.client.force_login(accountant)
        response = self.client.post(
            reverse("portal:payment_create"),
            {"accrual": self.accrual.pk, "amount": "100.00"},
        )
        self.assertEqual(response.status_code, 302)
        self.assertTrue(
            PaymentRequest.objects.filter(
                accrual=self.accrual, amount=Decimal("100.00"),
                status=PaymentRequest.Status.PENDING,
            ).exists()
        )
        self.assertEqual(self.client.get(reverse("portal:team")).status_code, 403)

        self.client.force_login(employee)
        self.assertEqual(self.client.get(reverse("portal:dashboard")).status_code, 200)
        self.assertEqual(self.client.get(reverse("portal:readings")).status_code, 200)
        response = self.client.post(
            reverse("portal:payment_create"),
            {"accrual": self.accrual.pk, "amount": "100.00"},
        )
        self.assertEqual(response.status_code, 403)
        self.assertEqual(self.client.get(reverse("portal:team")).status_code, 403)

    def test_tenant_team_edit_delete_and_last_director_protection(self):
        self.client.force_login(self.user)
        self.client.get(reverse("portal:team"))
        director = TenantMembership.objects.get(user=self.user)
        User = get_user_model()
        member = User.objects.create_user(
            username="member", password="pass12345", role=User.Role.TENANT
        )
        member_membership = TenantMembership.objects.create(
            tenant=self.tenant, user=member,
            role=TenantMembership.Role.ACCOUNTANT,
        )
        response = self.client.post(
            reverse("portal:team_edit", args=[member_membership.pk]),
            {
                "role": "employee", "position": "Сотрудник",
                "phone": "+7 900 000-00-01", "is_primary": "on",
            },
        )
        self.assertEqual(response.status_code, 302)
        member_membership.refresh_from_db()
        director.refresh_from_db()
        self.assertEqual(member_membership.role, TenantMembership.Role.EMPLOYEE)
        self.assertEqual(member_membership.position, "Сотрудник")
        self.assertTrue(member_membership.is_primary)
        self.assertFalse(director.is_primary)

        response = self.client.post(
            reverse("portal:team_edit", args=[director.pk]),
            {"role": "accountant", "position": "", "phone": "", "is_primary": ""},
        )
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "хотя бы один руководитель")
        director.refresh_from_db()
        self.assertTrue(director.is_director)

        response = self.client.post(
            reverse("portal:team_delete", args=[director.pk]), follow=True
        )
        self.assertContains(response, "Нельзя удалить из команды самого себя")
        self.assertTrue(TenantMembership.objects.filter(pk=director.pk).exists())

        response = self.client.post(
            reverse("portal:team_delete", args=[member_membership.pk])
        )
        self.assertEqual(response.status_code, 302)
        member.refresh_from_db()
        director.refresh_from_db()
        self.assertFalse(member.is_active)
        self.assertFalse(
            TenantMembership.objects.filter(pk=member_membership.pk).exists()
        )
        self.assertTrue(director.is_primary)

    def test_tenant_team_is_scoped_to_tenant(self):
        self.client.force_login(self.user)
        self.client.get(reverse("portal:team"))
        own_membership = TenantMembership.objects.get(user=self.user)
        other_membership = TenantMembership.objects.create(
            tenant=self.other_tenant, user=self.other_user,
            role=TenantMembership.Role.DIRECTOR, is_primary=True,
        )
        self.client.force_login(self.other_user)
        response = self.client.get(reverse("portal:team"))
        self.assertEqual(response.status_code, 200)
        self.assertEqual(
            [membership.pk for membership in response.context["memberships"]],
            [other_membership.pk],
        )
        self.assertEqual(
            self.client.get(
                reverse("portal:team_edit", args=[own_membership.pk])
            ).status_code,
            404,
        )

    @override_settings(MAX_BOT_USERNAME="test_bot")
    def test_max_link_creates_personal_link_for_team_member(self):
        User = get_user_model()
        member = User.objects.create_user(
            username="max_member", password="pass12345", role=User.Role.TENANT
        )
        TenantMembership.objects.create(
            tenant=self.tenant, user=member,
            role=TenantMembership.Role.EMPLOYEE,
        )
        self.client.force_login(member)
        response = self.client.post(reverse("portal:max_link"))
        self.assertEqual(response.status_code, 200)
        link = MaxLinkToken.objects.get(user=member)
        self.assertIsNone(link.tenant)
        self.assertEqual(link.kind, MaxLinkToken.Kind.TENANT)

    @override_settings(
        MAILERS={
            "default": {
                "BACKEND": "django.core.mail.backends.locmem.EmailBackend",
            }
        }
    )
    def test_team_creation_sends_invitation_email(self):
        from django.core import mail

        mail.outbox = []
        self.client.force_login(self.user)
        response = self.client.post(
            reverse("portal:team_create"),
            {
                "last_name": "Сидоров", "first_name": "Иван",
                "email": "invited@example.com", "role": "employee",
                "position": "Мастер", "phone": "",
                "is_primary": "",
            },
            follow=True,
        )
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "Приглашение отправлено")
        self.assertEqual(len(mail.outbox), 1)
        message = mail.outbox[0]
        self.assertEqual(message.to, ["invited@example.com"])
        self.assertIn("Логин: invited@example.com", message.body)
        self.assertIn("Пароль: ", message.body)
        self.assertIn("Войти:", message.body)

    def test_notification_center_and_unread_count(self):
        self.client.force_login(self.user)
        Notification.objects.create(
            user=self.user,
            kind=Notification.Kind.ACCRUAL,
            title="Начисление за ноябрь",
            message="Начислено 100 000 ₽.",
        )
        response = self.client.get(reverse("portal:dashboard"))
        self.assertContains(response, "Уведомления (1)")
        response = self.client.get(reverse("portal:notifications"))
        self.assertContains(response, "Новых уведомлений: 1")
        self.assertContains(response, "Начисление за ноябрь")
        self.assertIsNotNone(Notification.objects.get(user=self.user).read_at)
        response = self.client.get(reverse("portal:dashboard"))
        self.assertNotContains(response, "Уведомления (1)")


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
