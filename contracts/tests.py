from datetime import date
from datetime import timedelta
from decimal import Decimal
from unittest.mock import patch

from django.contrib.auth import get_user_model
from django.core.cache import cache
from django.test import TestCase
from django.urls import reverse
from django.utils import timezone

from .dadata import (
    DadataLookupError,
    DadataNotFound,
    DadataUnavailable,
    inn_is_valid,
    lookup_bank_by_bic,
    lookup_party_by_inn,
    normalize_inn,
    suggest_address,
    suggest_party_by_name,
)
from .models import DadataPartyCache, Tenant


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


def dadata_llc_response():
    return {
        "suggestions": [
            {
                "value": "ООО «РОМАШКА»",
                "data": {
                    "type": "LEGAL",
                    "inn": "7707083893",
                    "kpp": "773601001",
                    "ogrn": "1027700132195",
                    "name": {
                        "full_with_opf": 'ОБЩЕСТВО С ОГРАНИЧЕННОЙ ОТВЕТСТВЕННОСТЬЮ "РОМАШКА"',
                        "short_with_opf": 'ООО "РОМАШКА"',
                        "short": "РОМАШКА",
                    },
                    "address": {
                        "value": "г Москва, ул Вавилова, д 19",
                        "unrestricted_value": "117312, г Москва, ул Вавилова, д 19",
                    },
                    "management": {
                        "name": "Иванов Иван Иванович",
                        "post": "ГЕНЕРАЛЬНЫЙ ДИРЕКТОР",
                    },
                    "state": {
                        "status": "ACTIVE",
                        "actuality_date": 1796169600000,
                        "registration_date": 1423094400000,
                    },
                    "okved": "72.19",
                    "okveds": [
                        {
                            "main": True,
                            "code": "72.19",
                            "name": "Научные исследования и разработки",
                        }
                    ],
                    "finance": {"tax_system": "USN"},
                    "employee_count": 25,
                    "sites": [{"value": "romashka.example"}],
                    "phones": [{"value": "+7 900 000-00-00"}],
                    "emails": [{"value": "info@romashka.example"}],
                    "opf": {"short": "ООО"},
                },
            }
        ]
    }


class DadataLookupTests(TestCase):
    def test_inn_validation(self):
        self.assertEqual(normalize_inn(" 7707 083-893 "), "7707083893")
        self.assertTrue(inn_is_valid("7707083893"))
        self.assertTrue(inn_is_valid("784806113663"))
        self.assertFalse(inn_is_valid("7707083894"))
        self.assertFalse(inn_is_valid("12345"))

    def test_lookup_normalizes_and_caches(self):
        with patch(
            "contracts.dadata._request_dadata", return_value=dadata_llc_response()
        ) as request:
            first = lookup_party_by_inn("7707083893")
            self.assertFalse(first["cached"])
            self.assertEqual(first["fields"]["kind"], "llc")
            self.assertEqual(first["fields"]["name"], 'ОБЩЕСТВО С ОГРАНИЧЕННОЙ ОТВЕТСТВЕННОСТЬЮ "РОМАШКА"')
            self.assertEqual(first["fields"]["short_name"], 'ООО "РОМАШКА"')
            self.assertEqual(first["fields"]["kpp"], "773601001")
            self.assertEqual(first["fields"]["ogrnip"], "1027700132195")
            self.assertEqual(
                first["fields"]["address"], "117312, г Москва, ул Вавилова, д 19"
            )
            self.assertEqual(first["fields"]["registry_status"], "ACTIVE")
            self.assertEqual(first["fields"]["registration_date"], "2015-02-05")
            self.assertEqual(first["fields"]["director_name"], "Иванов Иван Иванович")
            self.assertEqual(
                first["fields"]["director_position"], "ГЕНЕРАЛЬНЫЙ ДИРЕКТОР"
            )
            self.assertEqual(first["fields"]["okved"], "72.19")
            self.assertEqual(
                first["fields"]["okved_name"], "Научные исследования и разработки"
            )
            self.assertEqual(first["fields"]["tax_system"], "УСН")
            self.assertEqual(first["fields"]["employee_count"], 25)
            self.assertEqual(first["fields"]["website"], "romashka.example")
            self.assertEqual(first["fields"]["phone"], "+7 900 000-00-00")
            self.assertEqual(first["fields"]["email"], "info@romashka.example")
            second = lookup_party_by_inn("770 708 3893")
            self.assertTrue(second["cached"])
            self.assertEqual(request.call_count, 1)
            self.assertEqual(DadataPartyCache.objects.count(), 1)

    def test_active_record_is_preferred_and_ip_is_detected(self):
        response = {
            "suggestions": [
                {
                    "data": {
                        "type": "INDIVIDUAL",
                        "inn": "784806113663",
                        "name": {
                            "full": "Иванов Иван Иванович",
                            "short_with_opf": "ИП Иванов Иван Иванович",
                        },
                        "opf": {"short": "ИП"},
                        "ogrn": "326784700190738",
                        "address": {"value": "г Санкт-Петербург"},
                        "state": {"status": "LIQUIDATED", "actuality_date": 1796169600000},
                    }
                },
                {
                    "data": {
                        "type": "INDIVIDUAL",
                        "inn": "784806113663",
                        "name": {
                            "full": "Иванов Иван Иванович",
                            "short_with_opf": "ИП Иванов Иван Иванович",
                        },
                        "opf": {"short": "ИП"},
                        "ogrn": "326784700190738",
                        "address": {"value": "г Санкт-Петербург"},
                        "state": {"status": "ACTIVE", "actuality_date": 1700000000000},
                    }
                },
            ]
        }
        with patch("contracts.dadata._request_dadata", return_value=response):
            result = lookup_party_by_inn("784806113663")
        self.assertEqual(result["fields"]["kind"], "ip")
        self.assertEqual(result["status"], "ACTIVE")
        self.assertEqual(result["fields"]["name"], "Иванов Иван Иванович")
        self.assertEqual(result["fields"]["ogrnip"], "326784700190738")
        self.assertEqual(result["variants_count"], 2)
        self.assertIn("несколько записей", result["message"])

    def test_unavailable_api_uses_stale_cache(self):
        with patch(
            "contracts.dadata._request_dadata", return_value=dadata_llc_response()
        ):
            lookup_party_by_inn("7707083893")
        DadataPartyCache.objects.update(
            fetched_at=timezone.now() - timedelta(days=31)
        )
        with patch(
            "contracts.dadata._request_dadata",
            side_effect=DadataUnavailable("DaData недоступна"),
        ):
            result = lookup_party_by_inn("7707083893")
        self.assertTrue(result["cached"])
        self.assertTrue(result["stale"])
        self.assertIn("сохранённые ранее данные", result["message"])
        self.assertEqual(result["fields"]["kind"], "llc")

    def test_old_cache_schema_is_refreshed(self):
        DadataPartyCache.objects.create(
            inn="7707083893", payload={"fields": {"name": "старый кэш"}}
        )
        with patch(
            "contracts.dadata._request_dadata", return_value=dadata_llc_response()
        ) as request:
            result = lookup_party_by_inn("7707083893")
        request.assert_called_once()
        self.assertFalse(result["cached"])
        self.assertEqual(result["fields"]["director_name"], "Иванов Иван Иванович")
        self.assertEqual(
            DadataPartyCache.objects.get(inn="7707083893").payload["schema"],
            2,
        )

    def test_invalid_inn_does_not_call_api(self):
        with patch("contracts.dadata._request_dadata") as request:
            with self.assertRaises(DadataLookupError):
                lookup_party_by_inn("7707083894")
            request.assert_not_called()

    def test_empty_suggestions_raise_not_found(self):
        with patch(
            "contracts.dadata._request_dadata", return_value={"suggestions": []}
        ):
            with self.assertRaises(DadataNotFound):
                lookup_party_by_inn("7707083893")


def dadata_bank_response():
    return {
        "suggestions": [
            {
                "value": "ПАО Сбербанк",
                "data": {
                    "bic": "044525225",
                    "correspondent_account": "30101810400000000225",
                    "name": {"short": "ПАО Сбербанк", "payment": "ПАО СБЕРБАНК"},
                    "state": {"status": "ACTIVE"},
                },
            }
        ]
    }


class DadataSuggestionTests(TestCase):
    def setUp(self):
        cache.clear()

    def tearDown(self):
        cache.clear()

    def test_bank_lookup_by_bic_returns_corr_account_and_caches(self):
        with patch(
            "contracts.dadata._request_dadata_endpoint",
            return_value=dadata_bank_response(),
        ) as request:
            first = lookup_bank_by_bic("044 525 225")
            self.assertEqual(first["fields"]["bank_name"], "ПАО Сбербанк")
            self.assertEqual(first["fields"]["bik"], "044525225")
            self.assertEqual(
                first["fields"]["corr_account"], "30101810400000000225"
            )
            self.assertEqual(first["status_label"], "Действует")
            self.assertFalse(first["cached"])
            second = lookup_bank_by_bic("044525225")
            self.assertTrue(second["cached"])
            self.assertEqual(request.call_count, 1)
            self.assertTrue(request.call_args.args[0].endswith("findById/bank"))

    def test_bank_lookup_validates_bic(self):
        with patch("contracts.dadata._request_dadata_endpoint") as request:
            with self.assertRaises(DadataLookupError):
                lookup_bank_by_bic("12345")
            request.assert_not_called()

    def test_address_suggestions_are_cached_and_need_four_chars(self):
        response = {
            "suggestions": [
                {
                    "value": "г Москва, ул Вавилова, д 19",
                    "unrestricted_value": "117312, г Москва, ул Вавилова, д 19",
                    "data": {
                        "fias_id": "house-fias-id",
                        "postal_code": "117312",
                    },
                }
            ]
        }
        with patch(
            "contracts.dadata._request_dadata_endpoint", return_value=response
        ) as request:
            first = suggest_address("Москва Вавилова")
            self.assertEqual(first[0]["fias_id"], "house-fias-id")
            self.assertEqual(first[0]["postal_code"], "117312")
            second = suggest_address("  москва   вавилова ")
            self.assertEqual(first, second)
            self.assertEqual(request.call_count, 1)
        with patch("contracts.dadata._request_dadata_endpoint") as request:
            self.assertEqual(suggest_address("Мос"), [])
            request.assert_not_called()

    def test_party_suggestions_sorted_and_include_inn(self):
        response = {
            "suggestions": [
                {
                    "value": "ООО «РОМАШКА»",
                    "data": {
                        "inn": "7707083893",
                        "kpp": "773601001",
                        "ogrn": "1027700132195",
                        "type": "LEGAL",
                        "name": {"short_with_opf": "ООО «РОМАШКА»"},
                        "state": {"status": "LIQUIDATED"},
                        "address": {"unrestricted_value": "Москва"},
                    },
                },
                {
                    "value": "ООО «РОМАШКА-2»",
                    "data": {
                        "inn": "7707083894",
                        "type": "LEGAL",
                        "name": {"short_with_opf": "ООО «РОМАШКА-2»"},
                        "state": {"status": "ACTIVE"},
                    },
                },
            ]
        }
        with patch(
            "contracts.dadata._request_dadata_endpoint", return_value=response
        ) as request:
            result = suggest_party_by_name("Ромашка")
        self.assertEqual(result[0]["inn"], "7707083894")
        self.assertEqual(result[0]["status_label"], "Действует")
        self.assertEqual(request.call_count, 1)
