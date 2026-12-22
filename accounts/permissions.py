"""Права сотрудников собственника.

Роль задаёт набор прав по умолчанию, а собственник может изменить его
для конкретного сотрудника. Доступ к зданиям настраивается отдельно.
"""

PERMISSION_CHOICES = (
    ("properties", "Здания и помещения"),
    ("metering", "Услуги, счётчики, показания и передача поставщикам"),
    ("equipment", "Оборудование"),
    ("tenants", "Арендаторы"),
    ("contracts", "Договоры"),
    ("finance", "Начисления и оплаты"),
    ("organization", "Реквизиты собственника"),
)

PERMISSION_CODES = tuple(code for code, _label in PERMISSION_CHOICES)
ALL_PERMISSIONS = frozenset(PERMISSION_CODES)

ROLE_DEFAULT_PERMISSIONS = {
    "owner": ALL_PERMISSIONS,
    "building_manager": frozenset({"metering"}),
    "manager": frozenset(
        {"properties", "metering", "equipment", "tenants", "contracts", "finance"}
    ),
    "accountant": frozenset({"metering", "finance"}),
    "viewer": frozenset(),
}

PERMISSION_LABELS = dict(PERMISSION_CHOICES)
