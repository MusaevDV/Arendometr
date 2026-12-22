from datetime import date
from decimal import Decimal

import tempfile
from io import StringIO

from django.core.exceptions import ValidationError
from django.core.files.base import ContentFile
from django.core.management import call_command
from django.core.management.base import CommandError
from django.test import TestCase, override_settings

from buildings.models import Building, Landlord, Premises
from contracts.models import Contract, Tenant
from documents.models import ClosingDocument
from documents.services import build_documents, send_invoice_email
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

from .models import Accrual, Payment, PaymentRequest
from .services import (
    PaymentRequestError,
    accrue_due,
    build_accrual,
    build_month,
    build_rent_accrual,
    confirm_payment_request,
    create_payment_request,
    month_start,
    reject_payment_request,
)

PERIOD = date(2026, 11, 1)
PREV = date(2026, 10, 1)


class BillingBase(TestCase):
    def setUp(self):
        self.landlord = Landlord.objects.create(
            kind=Landlord.Kind.IP, name="ИП Смирнов", inn="770123456789"
        )
        self.building = Building.objects.create(
            landlord=self.landlord, name="БЦ", address="Москва", total_area=Decimal("1000.00")
        )
        self.premises = Premises.objects.create(
            building=self.building, number="101", area=Decimal("100.00")
        )
        self.electricity = UtilityService.objects.create(
            building=self.building,
            kind=UtilityService.Kind.ELECTRICITY,
            name="Электроэнергия",
            allocation=UtilityService.Allocation.METER,
            unit="кВт·ч",
            tariff=Decimal("5.0000"),
        )
        self.heating = UtilityService.objects.create(
            building=self.building,
            kind=UtilityService.Kind.HEATING,
            name="Отопление",
            allocation=UtilityService.Allocation.AREA_SHARE,
            unit="Гкал",
        )
        self.tenant = Tenant.objects.create(kind=Tenant.Kind.IP, name="Петров")
        self.contract = Contract.objects.create(
            number="1",
            signed_on=date(2026, 1, 10),
            starts_on=date(2026, 1, 1),
            tenant=self.tenant,
            premises=self.premises,
            area=Decimal("100.00"),
            rent_rate=Decimal("1000.00"),
        )
        self.meter = Meter.objects.create(
            premises=self.premises,
            service=self.electricity,
            serial_number="E-1",
            initial_value=Decimal("100.000"),
        )

    def add_readings(self, current="1200.000", previous="1000.000"):
        MeterReading.objects.create(
            meter=self.meter, period=PREV, value=Decimal(previous)
        )
        MeterReading.objects.create(
            meter=self.meter, period=PERIOD, value=Decimal(current)
        )


class AccrualCalculationTests(BillingBase):
    def test_rent_and_metered_and_area_share(self):
        self.add_readings()
        ServiceCharge.objects.create(service=self.heating, period=PERIOD, amount=Decimal("50000.00"))

        accrual = build_accrual(self.contract, PERIOD)

        self.assertEqual(accrual.rent_amount, Decimal("100000.00"))
        # 200 кВт·ч × 5 ₽
        self.assertEqual(accrual.lines.get(kind="utility", service=self.electricity).amount, Decimal("1000.00"))
        # 10% от 50 000 ₽
        self.assertEqual(accrual.lines.get(kind="utility", service=self.heating).amount, Decimal("5000.00"))
        self.assertEqual(accrual.utilities_amount, Decimal("6000.00"))
        self.assertEqual(accrual.total_amount, Decimal("106000.00"))
        self.assertEqual(accrual.area_share, Decimal("0.10000000"))

    def test_first_reading_counts_from_initial_value(self):
        MeterReading.objects.create(meter=self.meter, period=PERIOD, value=Decimal("150.000"))
        accrual = build_accrual(self.contract, PERIOD)
        line = accrual.lines.get(service=self.electricity)
        self.assertEqual(line.quantity, Decimal("50.000"))
        self.assertEqual(line.amount, Decimal("250.00"))

    def test_monthly_tariff_overrides_base_for_metered_service(self):
        self.add_readings()
        UtilityTariff.objects.create(
            service=self.electricity,
            period=PERIOD,
            tariff=Decimal("7.5000"),
        )
        accrual = build_accrual(self.contract, PERIOD)
        line = accrual.lines.get(service=self.electricity)
        self.assertEqual(line.unit_price, Decimal("7.5000"))
        self.assertEqual(line.amount, Decimal("1500.00"))
        self.assertEqual(
            self.electricity.tariff_for_period(date(2026, 12, 1)),
            Decimal("5.0000"),
        )

    def test_no_reading_no_utility_line(self):
        accrual = build_accrual(self.contract, PERIOD)
        self.assertFalse(accrual.lines.filter(service=self.electricity).exists())
        self.assertEqual(accrual.utilities_amount, Decimal("0.00"))

    def test_share_of_total_rent(self):
        self.contract.rent_basis = Contract.RentBasis.SHARE_OF_TOTAL
        self.contract.building_total_rent = Decimal("500000.00")
        self.contract.save()
        accrual = build_accrual(self.contract, PERIOD)
        self.assertEqual(accrual.rent_amount, Decimal("50000.00"))

    def test_rebuild_issued_accrual_requires_force(self):
        accrual = build_accrual(self.contract, PERIOD)
        accrual.issue()
        with self.assertRaises(ValueError):
            build_accrual(self.contract, PERIOD)
        rebuilt = build_accrual(self.contract, PERIOD, force=True)
        self.assertEqual(rebuilt.lines.count(), 1)

    def test_build_month_skips_inactive_contracts(self):
        self.contract.status = Contract.Status.TERMINATED
        self.contract.save()
        accruals, errors = build_month(PERIOD)
        self.assertEqual(accruals, [])
        self.assertEqual(errors, [])

    def test_build_month_respects_contract_end(self):
        self.contract.ends_on = date(2026, 9, 30)
        self.contract.save()
        accruals, _ = build_month(PERIOD)
        self.assertEqual(accruals, [])


class ReadingValidationTests(BillingBase):
    def test_reading_lower_than_previous_is_rejected(self):
        self.add_readings(current="1200.000", previous="1000.000")
        bad = MeterReading(meter=self.meter, period=date(2026, 12, 1), value=Decimal("900.000"))
        with self.assertRaises(ValidationError):
            bad.full_clean()

    def test_period_must_be_first_day(self):
        reading = MeterReading(meter=self.meter, period=date(2026, 11, 15), value=Decimal("1100.000"))
        with self.assertRaises(ValidationError):
            reading.full_clean()

    def test_consumption_uses_previous_reading(self):
        self.add_readings()
        current = MeterReading.objects.get(period=PERIOD)
        self.assertEqual(current.consumption, Decimal("200.000"))


@override_settings(MEDIA_ROOT=tempfile.mkdtemp())
class DocumentTests(BillingBase):
    def test_ip_gets_upd_and_invoice(self):
        accrual = build_accrual(self.contract, PERIOD)
        documents = build_documents(accrual)
        self.assertEqual(len(documents), 2)
        kinds = {document.kind for document in documents}
        self.assertEqual(kinds, {ClosingDocument.Kind.UPD, ClosingDocument.Kind.INVOICE})
        for document in documents:
            self.assertTrue(document.file)
            self.assertTrue(document.pdf_file.name.endswith(".pdf"))
            document.pdf_file.open("rb")
            self.assertTrue(document.pdf_file.read().startswith(b"%PDF"))
            document.pdf_file.close()
            self.assertEqual(document.total_amount, accrual.total_amount)

    def test_individual_gets_invoice_without_upd(self):
        self.tenant.kind = Tenant.Kind.INDIVIDUAL
        self.tenant.save()
        accrual = build_accrual(self.contract, PERIOD)
        documents = build_documents(accrual)
        self.assertEqual(len(documents), 1)
        self.assertEqual(documents[0].kind, ClosingDocument.Kind.INVOICE)
        self.assertEqual(documents[0].accrual, accrual)
        self.assertTrue(documents[0].file)
        self.assertTrue(documents[0].pdf_file)

    def test_facsimile_is_embedded_in_invoice(self):
        self.landlord.signature_image.save(
            "signature.png", ContentFile(b"signature-bytes"), save=True
        )
        self.landlord.stamp_image.save("stamp.png", ContentFile(b"stamp-bytes"), save=True)
        accrual = build_accrual(self.contract, PERIOD)
        invoice = next(
            document
            for document in build_documents(accrual)
            if document.kind == ClosingDocument.Kind.INVOICE
        )
        invoice.file.open("rb")
        html = invoice.file.read().decode("utf-8")
        invoice.file.close()
        self.assertIn("data:image/png;base64,", html)
        self.assertIn("c2lnbmF0dXJlLWJ5dGVz", html)
        self.assertIn('alt="Подпись"', html)
        self.assertIn('alt="Печать"', html)

    @override_settings(
        MAILERS={
            "default": {
                "BACKEND": "django.core.mail.backends.locmem.EmailBackend",
            }
        }
    )
    def test_invoice_email_contains_breakdown_and_attachment(self):
        from django.core import mail

        mail.outbox = []
        self.tenant.email = "tenant@example.com"
        self.tenant.save(update_fields=["email"])
        self.add_readings()
        ServiceCharge.objects.create(
            service=self.heating, period=PERIOD, amount=Decimal("50000.00")
        )
        accrual = build_accrual(self.contract, PERIOD)
        invoice = next(
            document
            for document in build_documents(accrual)
            if document.kind == ClosingDocument.Kind.INVOICE
        )
        sent, note = send_invoice_email(invoice)
        self.assertTrue(sent)
        self.assertEqual(len(mail.outbox), 1)
        message = mail.outbox[0]
        self.assertEqual(message.to, ["tenant@example.com"])
        self.assertIn("Электроэнергия", message.body)
        self.assertIn("Отопление", message.body)
        self.assertIn("Аренда", message.body)
        self.assertEqual(len(message.attachments), 1)
        filename, content, mimetype = message.attachments[0]
        self.assertTrue(filename.endswith(".pdf"))
        self.assertEqual(mimetype, "application/pdf")
        self.assertTrue(content.startswith(b"%PDF"))
        invoice.refresh_from_db()
        self.assertIsNotNone(invoice.emailed_at)
        self.assertEqual(invoice.emailed_to, "tenant@example.com")
        sent_again, note_again = send_invoice_email(invoice)
        self.assertFalse(sent_again)
        self.assertIn("уже отправлялся", note_again)
        self.assertEqual(len(mail.outbox), 1)

    def test_vat_for_vat_payer(self):
        self.landlord.is_vat_payer = True
        self.landlord.save()
        accrual = build_accrual(self.contract, PERIOD)
        accrual.total_amount = Decimal("120000.00")
        document = build_documents(accrual)[0]
        # 20/120 от 120 000
        self.assertEqual(document.vat_amount, Decimal("20000.00"))


class PaymentRequestTests(BillingBase):
    def setUp(self):
        from accounts.models import OwnerMembership, User

        super().setUp()
        self.owner_user = User.objects.create_user(
            username="payment_owner", password="x", role=User.Role.LANDLORD
        )
        OwnerMembership.objects.create(
            user=self.owner_user,
            owner=self.landlord,
            role=OwnerMembership.Role.OWNER,
        )
        self.accrual = build_accrual(self.contract, PERIOD)

    def test_request_waits_for_owner_and_payment_uses_report_date(self):
        payment_request = create_payment_request(
            self.accrual,
            Decimal("5000.00"),
            user=self.tenant.user,
            reported_on=date(2026, 11, 15),
        )
        self.assertEqual(payment_request.status, PaymentRequest.Status.PENDING)
        self.assertFalse(Payment.objects.filter(contract=self.contract).exists())
        self.assertEqual(self.accrual.debt, self.accrual.total_amount)

        confirmed = confirm_payment_request(payment_request.pk, self.owner_user)
        self.assertEqual(confirmed.status, PaymentRequest.Status.CONFIRMED)
        self.assertEqual(confirmed.payment.paid_on, date(2026, 11, 15))
        self.assertEqual(confirmed.payment.amount, Decimal("5000.00"))
        self.assertEqual(confirmed.reviewed_by, self.owner_user)
        self.assertEqual(self.accrual.debt, self.accrual.total_amount - Decimal("5000.00"))

        with self.assertRaises(PaymentRequestError):
            confirm_payment_request(payment_request.pk, self.owner_user)

    def test_rejected_request_does_not_create_payment(self):
        payment_request = create_payment_request(
            self.accrual, Decimal("5000.00"), user=self.tenant.user
        )
        rejected = reject_payment_request(payment_request.pk, self.owner_user)
        self.assertEqual(rejected.status, PaymentRequest.Status.REJECTED)
        self.assertIsNone(rejected.payment)
        self.assertFalse(Payment.objects.filter(contract=self.contract).exists())


class BuildingMeterTests(BillingBase):
    """Газ: общедомовой счётчик справочно, сумма по зданию делится по площади."""

    def make_gas(self, with_readings=True):
        gas = UtilityService.objects.create(
            building=self.building,
            kind=UtilityService.Kind.GAS,
            name="Газ",
            allocation=UtilityService.Allocation.AREA_SHARE,
            unit="м³",
            tariff=Decimal("8.5000"),
        )
        meter = BuildingMeter.objects.create(
            service=gas, serial_number="G-1", initial_value=Decimal("0")
        )
        if with_readings:
            BuildingMeterReading.objects.create(meter=meter, period=PREV, value=Decimal("1000"))
            BuildingMeterReading.objects.create(meter=meter, period=PERIOD, value=Decimal("1200"))
        return gas, meter

    def test_area_share_uses_rentable_area_and_manual_total(self):
        self.building.rentable_area = Decimal("500.00")
        self.building.save(update_fields=["rentable_area"])
        gas, _ = self.make_gas()
        ServiceCharge.objects.create(
            service=gas, period=PERIOD, amount=Decimal("10000.00")
        )
        accrual = build_accrual(self.contract, PERIOD)
        line = accrual.lines.get(service=gas)
        # 100 м² / 500 м² площади сдачи = 20%; 10 000 ₽ × 20% = 2 000 ₽
        self.assertEqual(line.amount, Decimal("2000.00"))
        self.assertEqual(line.unit, "%")
        self.assertEqual(line.quantity, Decimal("20.000"))
        self.assertIn("20.00%", line.description)
        self.assertIn("200.000 м³ по общедомовому счётчику", line.description)
        self.assertEqual(accrual.area_share, Decimal("0.10000000"))

    def test_building_meter_alone_does_not_create_area_share_charge(self):
        gas, _ = self.make_gas()
        self.assertEqual(gas.tariff, Decimal("0"))
        accrual = build_accrual(self.contract, PERIOD)
        self.assertFalse(accrual.lines.filter(service=gas).exists())

    def test_gas_falls_back_to_manual_charge(self):
        gas, _ = self.make_gas(with_readings=False)
        ServiceCharge.objects.create(service=gas, period=PERIOD, amount=Decimal("10000.00"))
        accrual = build_accrual(self.contract, PERIOD)
        self.assertEqual(accrual.lines.get(service=gas).amount, Decimal("1000.00"))

    def test_no_gas_line_without_meter_or_charge(self):
        gas, _ = self.make_gas(with_readings=False)
        accrual = build_accrual(self.contract, PERIOD)
        self.assertFalse(accrual.lines.filter(service=gas).exists())

    def test_building_reading_cannot_decrease(self):
        _, meter = self.make_gas()
        bad = BuildingMeterReading(meter=meter, period=date(2026, 12, 1), value=Decimal("900"))
        with self.assertRaises(ValidationError):
            bad.full_clean()


class FixedRentTests(BillingBase):
    def test_fixed_rent_is_used_in_accrual(self):
        self.contract.rent_basis = Contract.RentBasis.FIXED
        self.contract.fixed_rent_amount = Decimal("50000.00")
        self.contract.save()

        self.assertEqual(self.contract.monthly_rent, Decimal("50000.00"))
        accrual = build_accrual(self.contract, PERIOD)
        self.assertEqual(accrual.rent_amount, Decimal("50000.00"))
        line = accrual.lines.get(kind="rent")
        self.assertEqual(line.amount, Decimal("50000.00"))
        self.assertEqual(line.unit, "мес.")

    def test_fixed_rent_requires_amount(self):
        self.contract.rent_basis = Contract.RentBasis.FIXED
        self.contract.fixed_rent_amount = Decimal("0")
        with self.assertRaises(ValidationError):
            self.contract.full_clean()


class AutoAccrualTests(BillingBase):
    def setUp(self):
        super().setUp()
        self.contract.accrual_day = 5
        self.contract.save(update_fields=["accrual_day"])

    def test_waits_until_accrual_day(self):
        created, skipped, errors = accrue_due(date(2026, 11, 4))
        self.assertEqual(created, [])
        self.assertEqual(errors, [])
        self.assertFalse(Accrual.objects.filter(period=PERIOD).exists())

        created, skipped, errors = accrue_due(date(2026, 11, 5))
        self.assertEqual(errors, [])
        self.assertEqual(len(created), 1)
        self.assertEqual(created[0].period, PERIOD)
        self.assertEqual(created[0].status, Accrual.Status.DRAFT)
        self.assertEqual(created[0].rent_amount, Decimal("100000.00"))
        self.assertIn("автоматически", created[0].note)

    def test_repeated_run_is_safe(self):
        first, _, _ = accrue_due(date(2026, 11, 5))
        second, skipped, _ = accrue_due(date(2026, 11, 20))

        self.assertEqual(len(first), 1)
        self.assertEqual(second, [])
        self.assertEqual(skipped, [self.contract])
        self.assertEqual(Accrual.objects.filter(period=PERIOD).count(), 1)

    def test_does_not_touch_issued_accrual(self):
        accrual = build_accrual(self.contract, PERIOD)
        accrual.issue()

        created, skipped, errors = accrue_due(date(2026, 11, 10))
        self.assertEqual(created, [])
        self.assertEqual(skipped, [self.contract])
        self.assertEqual(errors, [])
        self.assertEqual(Accrual.objects.get(pk=accrual.pk).status, Accrual.Status.ISSUED)

    def test_other_day_and_inactive_contracts_are_skipped(self):
        later = Contract.objects.create(
            number="2",
            signed_on=date(2026, 1, 10),
            starts_on=date(2026, 1, 1),
            tenant=self.tenant,
            premises=self.premises,
            area=Decimal("100.00"),
            rent_rate=Decimal("1000.00"),
            accrual_day=10,
        )
        terminated = Contract.objects.create(
            number="3",
            signed_on=date(2026, 1, 10),
            starts_on=date(2026, 1, 1),
            tenant=self.tenant,
            premises=self.premises,
            area=Decimal("100.00"),
            rent_rate=Decimal("1000.00"),
            accrual_day=1,
            status=Contract.Status.TERMINATED,
        )

        created, _, _ = accrue_due(date(2026, 11, 6))
        self.assertEqual([accrual.contract for accrual in created], [self.contract])
        self.assertFalse(Accrual.objects.filter(contract=later).exists())
        self.assertFalse(Accrual.objects.filter(contract=terminated).exists())

    def test_next_accrual_date(self):
        contract = self.contract
        contract.accrual_day = 1
        self.assertEqual(contract.next_accrual_date(date(2026, 11, 20)), date(2026, 12, 1))

        contract.accrual_day = 25
        self.assertEqual(contract.next_accrual_date(date(2026, 11, 20)), date(2026, 11, 25))

        contract.status = Contract.Status.TERMINATED
        self.assertIsNone(contract.next_accrual_date(date(2026, 11, 20)))

    def test_not_accrued_before_contract_starts(self):
        self.contract.accrual_day = 1
        self.contract.starts_on = date(2026, 11, 15)
        self.contract.save(update_fields=["accrual_day", "starts_on"])

        created, _, _ = accrue_due(date(2026, 11, 10))
        self.assertEqual(created, [])
        self.assertFalse(Accrual.objects.filter(period=PERIOD).exists())

        created, _, _ = accrue_due(date(2026, 11, 15))
        self.assertEqual(len(created), 1)

    def test_next_accrual_date_not_before_contract_starts(self):
        self.contract.accrual_day = 1
        self.contract.starts_on = date(2026, 12, 15)
        self.contract.save(update_fields=["accrual_day", "starts_on"])
        self.assertEqual(
            self.contract.next_accrual_date(date(2026, 11, 20)), date(2026, 12, 15)
        )


class EquipmentBillingTests(BillingBase):
    def setUp(self):
        super().setUp()
        self.coffee = Equipment.objects.create(
            name="Кофемашина Jura",
            category="Бытовая техника",
            inventory_number="INV-001",
            monthly_rate=Decimal("5000.00"),
        )

    def test_equipment_is_added_to_accrual(self):
        ContractEquipment.objects.create(
            contract=self.contract, equipment=self.coffee, starts_on=date(2026, 1, 1)
        )

        accrual = build_accrual(self.contract, PERIOD)

        self.assertEqual(accrual.rent_amount, Decimal("100000.00"))
        self.assertEqual(accrual.equipment_amount, Decimal("5000.00"))
        self.assertEqual(accrual.total_amount, Decimal("105000.00"))
        line = accrual.lines.get(kind="equipment")
        self.assertEqual(line.equipment, self.coffee)
        self.assertEqual(line.quantity, 1)
        self.assertEqual(line.unit, "шт.")
        self.assertEqual(line.amount, Decimal("5000.00"))
        self.assertIn("Кофемашина", line.description)

    def test_quantity_and_contract_rate(self):
        ContractEquipment.objects.create(
            contract=self.contract, equipment=self.coffee,
            quantity=2, monthly_rate=Decimal("4500.00"),
            starts_on=date(2026, 1, 1),
        )

        accrual = build_accrual(self.contract, PERIOD)

        self.assertEqual(accrual.equipment_amount, Decimal("9000.00"))
        line = accrual.lines.get(kind="equipment")
        self.assertEqual(line.quantity, 2)
        self.assertEqual(line.unit_price, Decimal("4500.00"))
        self.assertEqual(line.amount, Decimal("9000.00"))

    def test_inactive_equipment_is_not_billed(self):
        ContractEquipment.objects.create(
            contract=self.contract, equipment=self.coffee, is_active=False,
            starts_on=date(2026, 1, 1),
        )

        accrual = build_accrual(self.contract, PERIOD)

        self.assertEqual(accrual.equipment_amount, Decimal("0.00"))
        self.assertFalse(accrual.lines.filter(kind="equipment").exists())

    def test_rate_defaults_from_equipment_card(self):
        item = ContractEquipment.objects.create(
            contract=self.contract, equipment=self.coffee, starts_on=date(2026, 1, 1)
        )
        self.assertEqual(item.monthly_rate, Decimal("5000.00"))
        self.assertEqual(item.monthly_amount, Decimal("5000.00"))

    def test_fixed_rent_plus_equipment(self):
        self.contract.rent_basis = Contract.RentBasis.FIXED
        self.contract.fixed_rent_amount = Decimal("50000.00")
        self.contract.save()
        ContractEquipment.objects.create(
            contract=self.contract, equipment=self.coffee, starts_on=date(2026, 1, 1)
        )

        accrual = build_accrual(self.contract, PERIOD)

        self.assertEqual(accrual.rent_amount, Decimal("50000.00"))
        self.assertEqual(accrual.equipment_amount, Decimal("5000.00"))
        self.assertEqual(accrual.total_amount, Decimal("55000.00"))

    def test_equipment_active_lease(self):
        ContractEquipment.objects.create(
            contract=self.contract, equipment=self.coffee, starts_on=date(2026, 1, 1)
        )
        self.assertTrue(self.coffee.is_rented)
        self.assertEqual(self.coffee.active_lease.contract, self.contract)

    def test_equipment_cannot_be_rented_twice(self):
        ContractEquipment.objects.create(
            contract=self.contract, equipment=self.coffee, starts_on=date(2026, 1, 1)
        )
        other = Contract.objects.create(
            number="2",
            signed_on=date(2026, 1, 10),
            starts_on=date(2026, 1, 1),
            tenant=self.tenant,
            premises=self.premises,
            area=Decimal("100.00"),
            rent_rate=Decimal("1000.00"),
        )
        duplicate = ContractEquipment(contract=other, equipment=self.coffee)
        with self.assertRaises(ValidationError):
            duplicate.full_clean()


class RentOnlyAccrualTests(BillingBase):
    def setUp(self):
        super().setUp()
        self.coffee = Equipment.objects.create(
            name="Кофемашина", monthly_rate=Decimal("5000.00")
        )
        ContractEquipment.objects.create(
            contract=self.contract, equipment=self.coffee, starts_on=date(2026, 1, 1)
        )

    def test_rent_only_keeps_utilities_and_equipment(self):
        ServiceCharge.objects.create(
            service=self.heating, period=PERIOD, amount=Decimal("50000.00")
        )
        build_accrual(self.contract, PERIOD)

        updated = build_rent_accrual(self.contract, PERIOD)

        self.assertEqual(updated.rent_amount, Decimal("100000.00"))
        self.assertEqual(updated.equipment_amount, Decimal("5000.00"))
        self.assertEqual(updated.utilities_amount, Decimal("5000.00"))
        self.assertEqual(updated.total_amount, Decimal("110000.00"))
        self.assertEqual(updated.lines.filter(kind="rent").count(), 1)
        self.assertEqual(updated.lines.filter(kind="equipment").count(), 1)
        self.assertEqual(updated.lines.filter(kind="utility").count(), 1)

    def test_rent_only_requires_force_for_issued(self):
        accrual = build_rent_accrual(self.contract, PERIOD)
        accrual.issue()

        with self.assertRaises(ValueError):
            build_rent_accrual(self.contract, PERIOD)

        updated = build_rent_accrual(self.contract, PERIOD, force=True)
        self.assertEqual(updated.status, Accrual.Status.ISSUED)
        self.assertEqual(updated.rent_amount, Decimal("100000.00"))

    def test_command_creates_range_of_rent_accruals(self):
        call_command(
            "accrue_rent",
            contract=self.contract.number,
            period_from="2026-06",
            period_to="2026-08",
            stdout=StringIO(),
        )

        periods = list(
            self.contract.accruals.order_by("period").values_list("period", flat=True)
        )
        self.assertEqual(periods, [date(2026, 6, 1), date(2026, 7, 1), date(2026, 8, 1)])
        for accrual in self.contract.accruals.all():
            self.assertEqual(accrual.rent_amount, Decimal("100000.00"))
            self.assertEqual(accrual.utilities_amount, Decimal("0.00"))

    def test_command_dry_run_writes_nothing(self):
        call_command(
            "accrue_rent",
            contract=self.contract.number,
            period_from="2026-06",
            period_to="2026-08",
            dry_run=True,
            stdout=StringIO(),
        )

        self.assertFalse(self.contract.accruals.exists())


class EquipmentPeriodTests(BillingBase):
    def setUp(self):
        super().setUp()
        self.coffee = Equipment.objects.create(
            name="Кофемашина", monthly_rate=Decimal("5000.00")
        )

    def test_not_billed_before_start(self):
        ContractEquipment.objects.create(
            contract=self.contract, equipment=self.coffee,
            starts_on=date(2026, 12, 1),
        )
        accrual = build_accrual(self.contract, PERIOD)
        self.assertEqual(accrual.equipment_amount, Decimal("0.00"))
        self.assertFalse(accrual.lines.filter(kind="equipment").exists())

    def test_not_billed_after_end(self):
        ContractEquipment.objects.create(
            contract=self.contract, equipment=self.coffee,
            starts_on=date(2026, 1, 1), ends_on=date(2026, 10, 31),
        )
        accrual = build_accrual(self.contract, PERIOD)
        self.assertEqual(accrual.equipment_amount, Decimal("0.00"))

    def test_billed_in_start_month(self):
        ContractEquipment.objects.create(
            contract=self.contract, equipment=self.coffee,
            starts_on=date(2026, 11, 15),
        )
        accrual = build_accrual(self.contract, PERIOD)
        self.assertEqual(accrual.equipment_amount, Decimal("5000.00"))


    def test_command_rejects_period_before_contract_start(self):
        with self.assertRaises(CommandError):
            call_command(
                "accrue_rent",
                contract=self.contract.number,
                period_from="2025-12",
                period_to="2026-01",
                stdout=StringIO(),
            )
