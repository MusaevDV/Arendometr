from datetime import date, timedelta
from decimal import Decimal
import tempfile
from unittest.mock import AsyncMock, patch

from asgiref.sync import async_to_sync
from django.test import TestCase, override_settings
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


@override_settings(MEDIA_ROOT=tempfile.mkdtemp(), MAX_BOT_TOKEN="test-token")
class MaxDeliveryTests(TestCase):
    def setUp(self):
        from datetime import date

        from billing.services import build_accrual
        from buildings.models import Building, Landlord, Premises
        from contracts.models import Contract
        from documents.models import ClosingDocument
        from documents.services import build_documents
        from maxbot.models import MaxAccount

        self.user = User.objects.create_user(
            "max_tenant", password="x", role=User.Role.TENANT
        )
        tenant = Tenant.objects.create(kind=Tenant.Kind.IP, name="MAX-арендатор", user=self.user)
        landlord = Landlord.objects.create(kind=Landlord.Kind.IP, name="MAX-владелец")
        building = Building.objects.create(
            landlord=landlord, name="MAX-БЦ", address="Москва", total_area=Decimal("1000")
        )
        premises = Premises.objects.create(building=building, number="1", area=Decimal("50"))
        contract = Contract.objects.create(
            number="MAX-1",
            signed_on=date(2026, 1, 1),
            starts_on=date(2026, 1, 1),
            tenant=tenant,
            premises=premises,
            area=Decimal("50"),
            rent_rate=Decimal("1000"),
        )
        accrual = build_accrual(contract, date(2026, 11, 1))
        documents = build_documents(accrual)
        self.invoice = next(
            document
            for document in documents
            if document.kind == ClosingDocument.Kind.INVOICE
        )
        self.account = MaxAccount.objects.create(user=self.user, max_user_id=123456)

    def test_invoice_is_sent_to_linked_max_account(self):
        from maxbot.delivery import send_invoice_to_max

        with patch(
            "maxbot.delivery._send_document_async", new_callable=AsyncMock
        ) as send:
            sent, note = send_invoice_to_max(self.invoice)
        self.assertTrue(sent)
        self.assertIn("Счёт отправлен в MAX", note)
        send.assert_awaited_once()
        args = send.await_args.args
        self.assertEqual(args[0], 123456)
        self.assertIn("Счёт на оплату", args[1])
        self.assertTrue(args[3].endswith(".pdf"))
        self.invoice.refresh_from_db()
        self.assertIsNotNone(self.invoice.max_sent_at)
        self.assertEqual(self.invoice.max_sent_to, "123456")

        with patch(
            "maxbot.delivery._send_document_async", new_callable=AsyncMock
        ) as send_again:
            sent_again, note_again = send_invoice_to_max(self.invoice)
        self.assertFalse(sent_again)
        self.assertIn("уже отправлялся", note_again)
        send_again.assert_not_awaited()

    def test_invoice_without_max_account_is_skipped(self):
        from maxbot.delivery import send_invoice_to_max
        from maxbot.models import MaxAccount

        MaxAccount.objects.filter(pk=self.account.pk).delete()
        with patch(
            "maxbot.delivery._send_document_async", new_callable=AsyncMock
        ) as send:
            sent, note = send_invoice_to_max(self.invoice)
        self.assertFalse(sent)
        self.assertIn("нет привязанного MAX", note)
        send.assert_not_awaited()

    def test_text_notification_is_delivered_to_linked_max(self):
        from maxbot.delivery import send_text_to_user

        with patch(
            "maxbot.delivery._send_text_async", new_callable=AsyncMock
        ) as send:
            self.assertTrue(send_text_to_user(self.user, "Привет из Арендометра"))
        send.assert_awaited_once_with(123456, "Привет из Арендометра")

    def test_notification_center_marks_max_delivery(self):
        from notifications.models import Notification
        from notifications.services import notify_users

        with patch(
            "maxbot.delivery._send_text_async", new_callable=AsyncMock
        ) as send:
            created = notify_users(
                [self.user],
                kind=Notification.Kind.SYSTEM,
                title="Проверка MAX",
                message="Текст уведомления",
                send_email_notification=False,
            )
        self.assertEqual(len(created), 1)
        send.assert_awaited_once()
        notification = Notification.objects.get(pk=created[0].pk)
        self.assertIsNotNone(notification.max_sent_at)


class MaxStatementTests(TestCase):
    def setUp(self):
        from accounts.models import OwnerMembership
        from billing.models import Accrual
        from buildings.models import Building, Landlord, Premises
        from contracts.models import Contract

        self.user = User.objects.create_user(
            "statement_tenant", password="x", role=User.Role.TENANT
        )
        self.tenant = Tenant.objects.create(kind=Tenant.Kind.IP, name="Отчётный арендатор", user=self.user)
        self.landlord = Landlord.objects.create(kind=Landlord.Kind.IP, name="Отчётный владелец")
        building = Building.objects.create(
            landlord=self.landlord, name="Отчётный БЦ", address="Москва", total_area=Decimal("1000")
        )
        premises = Premises.objects.create(building=building, number="1", area=Decimal("50"))
        self.contract = Contract.objects.create(
            number="R-1",
            signed_on=date(2026, 1, 1),
            starts_on=date(2026, 1, 1),
            tenant=self.tenant,
            premises=premises,
            area=Decimal("50"),
            rent_rate=Decimal("1000"),
        )
        self.owner_user = User.objects.create_user(
            "statement_owner", password="x", role=User.Role.LANDLORD
        )
        OwnerMembership.objects.create(
            user=self.owner_user,
            owner=self.landlord,
            role=OwnerMembership.Role.OWNER,
        )
        self.accrual = Accrual.objects.create(
            contract=self.contract,
            period=date(2026, 11, 1),
            total_amount=Decimal("10000.00"),
        )

    def test_statement_window_covers_twelve_months(self):
        self.assertEqual(
            services.statement_window(date(2026, 12, 22)),
            (date(2026, 1, 1), date(2026, 12, 1)),
        )

    def test_accrual_table_12_contains_month_rows_and_total(self):
        from billing.models import Accrual
        from maxbot import ui

        Accrual.objects.create(
            contract=self.contract,
            period=date(2025, 12, 1),
            total_amount=Decimal("999.00"),
        )
        Accrual.objects.create(
            contract=self.contract,
            period=date(2026, 2, 1),
            total_amount=Decimal("2000.00"),
        )
        with patch(
            "maxbot.services.statement_window",
            return_value=(date(2026, 1, 1), date(2026, 12, 1)),
        ):
            rows = async_to_sync(services.tenant_accruals_12)(self.user)
        self.assertEqual({row.period for row in rows}, {date(2026, 2, 1), date(2026, 11, 1)})
        text = ui.accruals_table_12(rows, date(2026, 1, 1), date(2026, 12, 1))
        self.assertIn("11.2026", text)
        self.assertIn("Итого начислено", text)
        self.assertNotIn("999,00", text)

    def test_reconciliation_uses_confirmed_payments_and_opening_balance(self):
        from billing.models import Accrual, Payment, PaymentRequest

        Accrual.objects.create(
            contract=self.contract,
            period=date(2025, 12, 1),
            total_amount=Decimal("1000.00"),
        )
        Payment.objects.create(
            contract=self.contract, amount=Decimal("500.00"), paid_on=date(2025, 12, 10)
        )
        Accrual.objects.create(
            contract=self.contract,
            period=date(2026, 1, 1),
            total_amount=Decimal("2000.00"),
        )
        Payment.objects.create(
            contract=self.contract, amount=Decimal("1500.00"), paid_on=date(2026, 2, 10)
        )
        PaymentRequest.objects.create(
            tenant=self.tenant,
            contract=self.contract,
            amount=Decimal("3000.00"),
            reported_on=date(2026, 3, 10),
            created_by=self.user,
        )
        with patch(
            "maxbot.services.statement_window",
            return_value=(date(2026, 1, 1), date(2026, 12, 1)),
        ):
            result = async_to_sync(services.tenant_reconciliation)(self.user, self.contract.pk)
        self.assertEqual(result.opening_balance, Decimal("500.00"))
        self.assertEqual(result.accrued, Decimal("12000.00"))
        self.assertEqual(result.paid, Decimal("1500.00"))
        self.assertEqual(result.closing_balance, Decimal("11000.00"))
        self.assertEqual(len(result.rows), 12)
        self.assertEqual(result.rows[1].paid, Decimal("1500.00"))

    def test_report_images_are_valid_png(self):
        from io import BytesIO

        from PIL import Image

        from maxbot import report_images

        with patch(
            "maxbot.services.statement_window",
            return_value=(date(2026, 1, 1), date(2026, 12, 1)),
        ):
            accruals = async_to_sync(services.tenant_accruals_12)(self.user)
            reconciliation = async_to_sync(services.tenant_reconciliation)(
                self.user, self.contract.pk
            )
        for image_bytes in (
            report_images.accruals_report_image(
                accruals, date(2026, 1, 1), date(2026, 12, 1)
            ),
            report_images.payments_report_image([], date(2026, 1, 1), date(2026, 12, 1)),
            report_images.reconciliation_report_image(reconciliation),
        ):
            image = Image.open(BytesIO(image_bytes))
            self.assertEqual(image.format, "PNG")
            self.assertGreaterEqual(image.width, 1000)

    def test_tenant_request_and_owner_confirmation_uses_report_date(self):
        from billing.models import Payment

        payment_request = async_to_sync(services.tenant_create_payment_request)(
            self.user,
            self.accrual.pk,
            Decimal("5000.00"),
            reported_on=date(2026, 11, 15),
        )
        self.assertEqual(payment_request.status, "pending")
        self.assertFalse(Payment.objects.filter(contract=self.contract).exists())
        pending = async_to_sync(services.owner_pending_payment_requests)(self.owner_user)
        self.assertEqual([request.pk for request in pending], [payment_request.pk])

        confirmed = async_to_sync(services.owner_confirm_payment_request)(
            self.owner_user, payment_request.pk
        )
        self.assertEqual(confirmed.status, "confirmed")
        self.assertEqual(confirmed.payment.paid_on, date(2026, 11, 15))
        self.assertEqual(confirmed.payment.amount, Decimal("5000.00"))

    def test_payment_amount_parser_accepts_russian_format(self):
        self.assertEqual(services.parse_payment_amount("50 000,50"), Decimal("50000.50"))
        with self.assertRaises(services.PaymentRequestError):
            services.parse_payment_amount("0")


@override_settings(MAX_BOT_TOKEN="test-token")
class SupplierReadingReminderTests(TestCase):
    def setUp(self):
        from accounts.models import OwnerMembership
        from buildings.models import Building, Landlord
        from metering.models import UtilityService
        from maxbot.models import MaxAccount

        self.owner = Landlord.objects.create(kind=Landlord.Kind.IP, name="Владелец")
        self.owner_user = User.objects.create_user(
            "supplier_owner", password="x", role=User.Role.LANDLORD
        )
        OwnerMembership.objects.create(
            user=self.owner_user, owner=self.owner, role=OwnerMembership.Role.OWNER
        )
        self.manager = User.objects.create_user(
            "building_manager", password="x", role=User.Role.LANDLORD
        )
        self.membership = OwnerMembership.objects.create(
            user=self.manager,
            owner=self.owner,
            role=OwnerMembership.Role.BUILDING_MANAGER,
        )
        self.building = Building.objects.create(
            landlord=self.owner, name="БЦ", address="Москва", total_area=Decimal("1000")
        )
        self.membership.buildings.set([self.building])
        UtilityService.objects.create(
            building=self.building,
            kind=UtilityService.Kind.ELECTRICITY,
            name="Электроэнергия",
            unit="кВт·ч",
        )
        MaxAccount.objects.create(user=self.manager, max_user_id=555001)

    def test_building_manager_defaults_to_metering_permission(self):
        self.assertEqual(self.membership.effective_permissions(), {"metering"})

    @patch("maxbot.delivery._send_keyboard_async", new_callable=AsyncMock)
    def test_reminder_sent_on_25th_once_with_button(self, send):
        from metering.models import SupplierReadingSubmission
        from notifications.services import send_reminders

        send_reminders(date(2026, 11, 24))
        send.assert_not_awaited()

        send_reminders(date(2026, 11, 25))
        send.assert_awaited_once()
        max_user_id, text, keyboard = send.await_args.args
        self.assertEqual(max_user_id, 555001)
        self.assertIn("БЦ", text)
        self.assertIn("11.2026", text)
        payloads = [button.payload for row in keyboard for button in row]
        self.assertIn(
            f"landlord:supplier:submit:{self.building.pk}:2026-11", payloads
        )
        submission = SupplierReadingSubmission.objects.get(
            building=self.building, period=date(2026, 11, 1)
        )
        self.assertIsNotNone(submission.reminder_sent_at)

        send_reminders(date(2026, 11, 26))
        self.assertEqual(send.await_count, 1)

    def test_manager_marks_submission_and_owner_sees_status(self):
        from django.urls import reverse

        from metering.services import mark_supplier_readings_submitted

        submission, changed = mark_supplier_readings_submitted(
            self.building, date(2026, 11, 1), self.manager
        )
        self.assertTrue(changed)
        self.assertEqual(submission.submitted_by, self.manager)
        self.assertIsNotNone(submission.submitted_at)

        again, changed_again = mark_supplier_readings_submitted(
            self.building, date(2026, 11, 1), self.manager
        )
        self.assertFalse(changed_again)
        self.assertEqual(again.pk, submission.pk)

        self.client.force_login(self.owner_user)
        response = self.client.get(reverse("manage:readings"), {"period": "2026-11"})
        self.assertContains(response, "показания переданы поставщикам энергоносителей")

    @patch("maxbot.delivery._send_text_async", new_callable=AsyncMock)
    def test_owner_gets_max_notice_after_manager_marks(self, send):
        from maxbot.models import MaxAccount
        from metering.services import mark_supplier_readings_submitted
        from notifications.services import notify_supplier_readings_submitted

        MaxAccount.objects.create(user=self.owner_user, max_user_id=555002)
        submission, _ = mark_supplier_readings_submitted(
            self.building, date(2026, 11, 1), self.manager
        )
        self.assertEqual(notify_supplier_readings_submitted(submission), 1)
        send.assert_awaited_once()
        self.assertEqual(send.await_args.args[0], 555002)
        self.assertIn("Показания поставщикам энергоносителей переданы", send.await_args.args[1])
