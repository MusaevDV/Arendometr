"""Поиск организаций и ИП по ИНН через DaData (Suggestions API)."""

import json
import hashlib
import logging
import re
import urllib.error
import urllib.request
from datetime import datetime, timedelta, timezone as datetime_timezone

from django.conf import settings
from django.core.cache import cache
from django.utils import timezone

from .models import DadataPartyCache

logger = logging.getLogger(__name__)

DADATA_URL = "https://suggestions.dadata.ru/suggestions/api/4_1/rs/findById/party"
CACHE_TTL = timedelta(days=30)
CACHE_SCHEMA = 2
ADDRESS_CACHE_TTL = 24 * 60 * 60
PARTY_SUGGEST_CACHE_TTL = 24 * 60 * 60
BANK_CACHE_TTL = 30 * 24 * 60 * 60

STATUS_LABELS = {
    "ACTIVE": "Действует",
    "LIQUIDATING": "В ликвидации",
    "LIQUIDATED": "Ликвидирована",
    "REORGANIZING": "В реорганизации",
    "BANKRUPT": "Банкротство",
    "NOT_FOUND": "Не найдена",
}

TAX_SYSTEM_LABELS = {
    "AUSN": "АУСН",
    "ESHN": "ЕСХН",
    "SRP": "СРП",
    "USN": "УСН",
}


class DadataLookupError(Exception):
    """Ошибка, которую можно показать пользователю."""


class DadataNotFound(DadataLookupError):
    pass


class DadataUnavailable(DadataLookupError):
    pass


def normalize_inn(value) -> str:
    return re.sub(r"\D", "", str(value or ""))


def inn_is_valid(inn: str) -> bool:
    if not inn.isdigit() or len(inn) not in (10, 12):
        return False
    digits = [int(char) for char in inn]
    if len(inn) == 10:
        weights = (2, 4, 10, 3, 5, 9, 4, 6, 8)
        control = sum(digit * weight for digit, weight in zip(digits, weights)) % 11 % 10
        return control == digits[9]
    weights_11 = (7, 2, 4, 10, 3, 5, 9, 4, 6, 8)
    weights_12 = (3, 7, 2, 4, 10, 3, 5, 9, 4, 6, 8)
    control_11 = sum(digit * weight for digit, weight in zip(digits, weights_11)) % 11 % 10
    control_12 = sum(digit * weight for digit, weight in zip(digits, weights_12)) % 11 % 10
    return control_11 == digits[10] and control_12 == digits[11]


def validate_inn(raw_inn) -> str:
    inn = normalize_inn(raw_inn)
    if not inn:
        raise DadataLookupError("Введите ИНН.")
    if len(inn) not in (10, 12):
        raise DadataLookupError("ИНН должен содержать 10 или 12 цифр.")
    if not inn_is_valid(inn):
        raise DadataLookupError("Проверьте ИНН — контрольная сумма не сходится.")
    return inn


def _party_type(data: dict, name: dict) -> str:
    if data.get("type") == "LEGAL":
        return "llc"
    if data.get("type") == "INDIVIDUAL":
        opf_short = str((data.get("opf") or {}).get("short") or "").upper().replace(".", "").strip()
        short = str(name.get("short_with_opf") or "").upper()
        if opf_short == "ИП" or short.startswith("ИП "):
            return "ip"
        return "individual"
    return "individual"


def _date_from_ms(value) -> str:
    if not value:
        return ""
    try:
        return (
            datetime.fromtimestamp(int(value) / 1000, tz=datetime_timezone.utc)
            .date()
            .isoformat()
        )
    except (TypeError, ValueError, OSError, OverflowError):
        return ""


def _first_value(items) -> str:
    if items and isinstance(items, list):
        first = items[0]
        if isinstance(first, dict):
            return str(first.get("value") or "").strip()
        return str(first or "").strip()
    return ""


def _okved_names(data: dict) -> tuple[str, str]:
    code = str(data.get("okved") or "").strip()
    for item in data.get("okveds") or []:
        if not isinstance(item, dict):
            continue
        if item.get("main") or (code and item.get("code") == code):
            if not code:
                code = str(item.get("code") or "").strip()
            return code, str(item.get("name") or "").strip()
    return code, ""


def _result_from_suggestion(suggestion: dict, inn: str, variants_count: int = 1) -> dict:
    data = suggestion.get("data") or {}
    name = data.get("name") or {}
    kind = _party_type(data, name)
    if kind == "llc":
        value = name.get("full_with_opf") or name.get("full") or name.get("short_with_opf")
        short = name.get("short_with_opf") or name.get("short") or value
    elif kind == "ip":
        value = name.get("full") or name.get("full_with_opf") or name.get("short_with_opf")
        short = name.get("short_with_opf") or value
    else:
        value = name.get("full") or name.get("full_with_opf") or name.get("short_with_opf")
        short = name.get("short_with_opf") or value
    value = str(value or suggestion.get("value") or inn).strip()
    short = str(short or value).strip()
    address = data.get("address") or {}
    address_value = str(
        address.get("unrestricted_value") or address.get("value") or ""
    ).strip()
    status = str(
        (data.get("state") or {}).get("status") or data.get("status") or ""
    ).strip()
    state = data.get("state") or {}
    management = data.get("management") or {}
    finance = data.get("finance") or {}
    okved, okved_name = _okved_names(data)
    employee_count = data.get("employee_count")
    try:
        employee_count = int(employee_count) if employee_count is not None else ""
    except (TypeError, ValueError):
        employee_count = ""
    tax_system_code = str(finance.get("tax_system") or "").strip()
    fields = {
        "kind": kind,
        "name": value[:255],
        "short_name": short[:100],
        "inn": str(data.get("inn") or inn)[:12],
        "kpp": str(data.get("kpp") or "")[:9],
        "ogrnip": str(data.get("ogrn") or data.get("ogrnip") or "")[:15],
        "address": address_value[:255],
        "registry_status": status[:30],
        "registration_date": _date_from_ms(
            state.get("registration_date") or data.get("ogrn_date")
        ),
        "director_name": str(management.get("name") or "")[:255],
        "director_position": str(management.get("post") or "")[:255],
        "okved": okved[:20],
        "okved_name": okved_name[:255],
        "tax_system": TAX_SYSTEM_LABELS.get(tax_system_code, tax_system_code)[:50],
        "employee_count": employee_count,
        "website": _first_value(data.get("sites"))[:255],
        "phone": _first_value(data.get("phones"))[:32],
        "email": _first_value(data.get("emails"))[:254],
    }
    message = "Реквизиты заполнены из DaData. Проверьте их и при необходимости поправьте."
    if kind == "individual":
        message = (
            "Найдено физлицо. Паспорт, телефон и банковские реквизиты заполните вручную."
        )
    elif status and status != "ACTIVE":
        message = (
            f"Найдена запись со статусом «{STATUS_LABELS.get(status, status)}». "
            "Проверьте ИНН перед сохранением."
        )
    if variants_count > 1:
        message += " Найдено несколько записей — выбрана действующая/самая свежая."
    return {
        "schema": CACHE_SCHEMA,
        "source": "dadata",
        "found": True,
        "inn": inn,
        "fields": fields,
        "status": status,
        "status_label": STATUS_LABELS.get(status, status),
        "display_name": short,
        "variants_count": variants_count,
        "message": message,
    }


def _candidate_key(suggestion: dict):
    data = suggestion.get("data") or {}
    state = data.get("state") or {}
    return (
        0 if state.get("status") == "ACTIVE" else 1,
        -(state.get("actuality_date") or 0),
    )


def _request_dadata_endpoint(url: str, payload: dict, label: str) -> dict:
    api_key = getattr(settings, "DADATA_API_KEY", "")
    if not api_key:
        raise DadataUnavailable(
            "DaData не настроена: добавьте DADATA_API_KEY в окружение."
        )
    logger.info("DaData request: %s", label)
    request = urllib.request.Request(
        url,
        data=json.dumps(payload).encode("utf-8"),
        headers={
            "Content-Type": "application/json",
            "Accept": "application/json",
            "Authorization": f"Token {api_key}",
        },
        method="POST",
    )
    try:
        with urllib.request.urlopen(
            request, timeout=float(getattr(settings, "DADATA_TIMEOUT", 8))
        ) as response:
            raw = response.read()
    except urllib.error.HTTPError as exc:
        logger.warning("DaData HTTP %s for %s", exc.code, label)
        if exc.code in (401, 403):
            raise DadataUnavailable(
                "Ключ DaData не принят — проверьте настройку DADATA_API_KEY."
            ) from exc
        if exc.code == 429:
            raise DadataUnavailable(
                "DaData временно ограничила запросы. Попробуйте позже."
            ) from exc
        raise DadataUnavailable(
            f"DaData вернула ошибку {exc.code}. Попробуйте позже или заполните вручную."
        ) from exc
    except (urllib.error.URLError, TimeoutError, OSError) as exc:
        logger.warning("DaData unavailable for %s: %s", label, exc)
        raise DadataUnavailable(
            "DaData временно недоступна. Заполните реквизиты вручную или повторите позже."
        ) from exc
    try:
        return json.loads(raw)
    except (TypeError, ValueError) as exc:
        raise DadataUnavailable("DaData вернула неожиданный ответ. Попробуйте позже.") from exc


def _request_dadata(inn: str) -> dict:
    return _request_dadata_endpoint(
        getattr(settings, "DADATA_API_URL", DADATA_URL),
        {"query": inn},
        f"findById/party INN {inn}",
    )


def _suggestions_url(path: str) -> str:
    base = getattr(
        settings,
        "DADATA_API_BASE",
        "https://suggestions.dadata.ru/suggestions/api/4_1/rs",
    ).rstrip("/")
    return f"{base}/{path.lstrip('/')}"


def _cache_key(prefix: str, query: str) -> str:
    digest = hashlib.sha256(query.encode("utf-8")).hexdigest()
    return f"dadata:{prefix}:{digest}"


def lookup_party_by_inn(raw_inn) -> dict:
    """Вернуть нормализованные реквизиты по ИНН с кэшем на 30 дней."""
    inn = validate_inn(raw_inn)

    cached = DadataPartyCache.objects.filter(inn=inn).first()
    if (
        cached
        and cached.payload.get("schema") == CACHE_SCHEMA
        and timezone.now() - cached.fetched_at < CACHE_TTL
    ):
        return {**cached.payload, "cached": True, "stale": False, "source": "dadata"}

    try:
        response = _request_dadata(inn)
        suggestions = response.get("suggestions") or []
        candidates = [
            item
            for item in suggestions
            if str((item.get("data") or {}).get("inn") or "") == inn
        ]
        if not candidates:
            raise DadataNotFound(
                "Организация с таким ИНН не найдена в DaData. Проверьте номер или заполните вручную."
            )
        selected = sorted(candidates, key=_candidate_key)[0]
        result = _result_from_suggestion(selected, inn, len(candidates))
    except DadataUnavailable:
        if cached and cached.payload:
            return {
                **cached.payload,
                "cached": True,
                "stale": True,
                "message": (
                    "DaData временно недоступна — показаны сохранённые ранее данные. "
                    "Проверьте их перед сохранением."
                ),
            }
        raise

    DadataPartyCache.objects.update_or_create(inn=inn, defaults={"payload": result})
    return {**result, "cached": False, "stale": False, "source": "dadata"}


def suggest_address(query) -> list[dict]:
    """Подсказки адреса из DaData; кэш 24 часа, запрос — после 4 символов."""
    normalized = " ".join(str(query or "").split())[:300]
    if len(normalized) < 4:
        return []
    key = _cache_key("address", normalized.lower())
    cached = cache.get(key)
    if cached is not None:
        return cached
    response = _request_dadata_endpoint(
        _suggestions_url("suggest/address"),
        {"query": normalized, "count": 6},
        "suggest/address",
    )
    result = []
    for suggestion in response.get("suggestions") or []:
        data = suggestion.get("data") or {}
        result.append(
            {
                "value": str(suggestion.get("value") or ""),
                "unrestricted_value": str(
                    suggestion.get("unrestricted_value") or suggestion.get("value") or ""
                ),
                "fias_id": str(data.get("fias_id") or ""),
                "postal_code": str(data.get("postal_code") or ""),
            }
        )
    cache.set(key, result, ADDRESS_CACHE_TTL)
    return result


def suggest_party_by_name(query) -> list[dict]:
    """Поиск организаций и ИП по названию для ручного выбора из списка."""
    normalized = " ".join(str(query or "").split())[:300]
    if len(normalized) < 3:
        return []
    key = _cache_key("party-suggest", normalized.lower())
    cached = cache.get(key)
    if cached is not None:
        return cached
    response = _request_dadata_endpoint(
        _suggestions_url("suggest/party"),
        {"query": normalized, "count": 8},
        "suggest/party",
    )
    suggestions = response.get("suggestions") or []
    suggestions.sort(key=_candidate_key)
    result = []
    for suggestion in suggestions[:8]:
        data = suggestion.get("data") or {}
        name = data.get("name") or {}
        inn = str(data.get("inn") or "").strip()
        if not inn:
            continue
        status = str(
            (data.get("state") or {}).get("status") or data.get("status") or ""
        ).strip()
        address = data.get("address") or {}
        result.append(
            {
                "value": str(suggestion.get("value") or ""),
                "inn": inn,
                "kpp": str(data.get("kpp") or ""),
                "ogrn": str(data.get("ogrn") or data.get("ogrnip") or ""),
                "kind": _party_type(data, name),
                "status": status,
                "status_label": STATUS_LABELS.get(status, status),
                "address": str(
                    address.get("unrestricted_value") or address.get("value") or ""
                ),
            }
        )
    cache.set(key, result, PARTY_SUGGEST_CACHE_TTL)
    return result


def normalize_bik(value) -> str:
    return re.sub(r"\D", "", str(value or ""))


def validate_bik(value) -> str:
    bic = normalize_bik(value)
    if len(bic) != 9:
        raise DadataLookupError("БИК должен содержать 9 цифр.")
    return bic


def lookup_bank_by_bic(raw_bic) -> dict:
    """Банк по точному БИК: название, корр. счёт и статус."""
    bic = validate_bik(raw_bic)
    key = _cache_key("bank", bic)
    cached = cache.get(key)
    if cached is not None:
        return {**cached, "cached": True}
    response = _request_dadata_endpoint(
        _suggestions_url("findById/bank"),
        {"query": bic},
        f"findById/bank BIK {bic}",
    )
    suggestions = response.get("suggestions") or []
    candidates = [
        item for item in suggestions if str((item.get("data") or {}).get("bic") or "") == bic
    ]
    if not candidates:
        raise DadataNotFound("Банк с таким БИК не найден. Проверьте номер.")
    selected = sorted(candidates, key=_candidate_key)[0]
    data = selected.get("data") or {}
    bank_names = data.get("name") or {}
    status = str((data.get("state") or {}).get("status") or "").strip()
    result = {
        "found": True,
        "bik": bic,
        "fields": {
            "bank_name": str(
                bank_names.get("short")
                or bank_names.get("payment")
                or selected.get("value")
                or ""
            )[:255],
            "bik": bic,
            "corr_account": str(data.get("correspondent_account") or "")[:20],
        },
        "status": status,
        "status_label": STATUS_LABELS.get(status, status),
        "message": (
            "Банк найден. Проверьте название и корреспондентский счёт; "
            "расчётный счёт заполните вручную."
        ),
        "cached": False,
    }
    cache.set(key, result, BANK_CACHE_TTL)
    return result
