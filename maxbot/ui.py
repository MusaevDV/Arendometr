from calendar import monthrange
from datetime import date
from decimal import Decimal

from maxo.utils.builders import KeyboardBuilder

from .services import ROLE_GUEST, ROLE_LANDLORD, ROLE_TENANT

GREETINGS = {
    ROLE_GUEST: (
        "Здравствуйте! Я бот «Арендометр».\n\n"
        "Похоже, ваш аккаунт ещё не привязан. Попросите арендодателя "
        "прислать ссылку-приглашение."
    ),
    ROLE_TENANT: "Здравствуйте, {name}! Это ваш кабинет арендатора.",
    ROLE_LANDLORD: "Здравствуйте, {name}! Это панель арендодателя.",
}

SECTIONS = {
    "tenant:contract": "Договор",
    "tenant:accruals": "Начисления",
    "tenant:readings": "Показания",
    "tenant:documents": "Документы",
    "tenant:payment": "Оплата",
    "landlord:summary": "Сводка",
    "landlord:readings": "Показания",
    "landlord:accruals": "Начисления",
    "landlord:payments": "Платежи",
    "landlord:tickets": "Вопросы",
}


def greeting(role: str, name: str = "") -> str:
    text = GREETINGS[role]
    return text.format(name=name) if "{name}" in text else text


def main_menu(role: str):
    kb = KeyboardBuilder()
    if role == ROLE_TENANT:
        kb.add_callback(text="Договор", payload="tenant:contract")
        kb.add_callback(text="Начисления", payload="tenant:accruals")
        kb.add_callback(text="Показания", payload="tenant:readings")
        kb.add_callback(text="Документы", payload="tenant:documents")
        kb.add_callback(text="Акт сверки", payload="tenant:reconciliation")
        kb.add_callback(text="Начисления 12 мес", payload="tenant:accruals12")
        kb.add_callback(text="Оплаты 12 мес", payload="tenant:payments12")
        kb.add_callback(text="Оплата", payload="tenant:payment")
        kb.adjust(2, 2, 2, 2)
    elif role == ROLE_LANDLORD:
        kb.add_callback(text="Сводка", payload="landlord:summary")
        kb.add_callback(text="Показания", payload="landlord:readings")
        kb.add_callback(text="Начисления", payload="landlord:accruals")
        kb.add_callback(text="Заявки на оплату", payload="landlord:payments")
        kb.add_callback(text="Вопросы", payload="landlord:tickets")
        kb.adjust(2, 2, 1)
    else:
        kb.add_callback(text="У меня есть код", payload="guest:code")
        kb.adjust(1)
    return kb.build()


def section_stub(payload: str) -> str:
    return f"«{SECTIONS.get(payload, 'Раздел')}» — в разработке."


def back_menu():
    return (
        KeyboardBuilder()
        .add_callback(text="← В меню", payload="menu:main")
        .adjust(1)
        .build()
    )

def money(value) -> str:
    return f"{value:,.2f}".replace(",", " ").replace(".", ",") + " ₽"


def contract_card(contract) -> str:
    lines = [
        f"Договор № {contract.number}",
        f"{contract.premises.building.name}, помещение {contract.premises.number}",
        f"Площадь: {contract.area:.2f} м², доля {contract.share_percent:.1f}%",
        f"Аренда: {money(contract.monthly_rent)} в месяц",
    ]
    equipment = getattr(contract, "equipment_total_cached", None)
    if equipment is None:
        equipment = contract.equipment_monthly_total
    if equipment:
        lines.append(f"Оборудование: {money(equipment)} в месяц")
    lines += [
        f"Срок: с {contract.starts_on:%d.%m.%Y}"
        + (f" по {contract.ends_on:%d.%m.%Y}" if contract.ends_on else ""),
        f"Начисление: {contract.accrual_schedule}",
        f"Оплата: до {contract.payment_day} числа",
        "Файл договора: PDF" if contract.file else "Файл договора не загружен",
    ]
    return "\n".join(lines)

def money_short(value) -> str:
    return f"{value:,.0f}".replace(",", " ") + " ₽"


def contracts_menu(contracts):
    kb = KeyboardBuilder()
    for contract in contracts:
        kb.add_callback(text=f"№ {contract.number}", payload=f"tenant:contract:{contract.pk}")
    kb.add_callback(text="← В меню", payload="menu:main")
    kb.adjust(1)
    return kb.build()


def accrual_paid(accrual) -> Decimal:
    paid = getattr(accrual, "paid_total", None)
    return paid if paid is not None else accrual.paid_amount


def accrual_debt(accrual) -> Decimal:
    return accrual.total_amount - accrual_paid(accrual)


def accruals_overview(accruals) -> str:
    current = accruals[0]
    debt = sum((accrual_debt(item) for item in accruals), Decimal("0"))
    lines = [
        f"Начисления по договору № {current.contract.number}",
        f"Последний месяц: {current.period:%m.%Y} — {money(current.total_amount)}",
        f"Оплачено: {money(accrual_paid(current))}",
        f"Долг за {len(accruals)} мес.: {money(debt)}",
        "",
        "Выберите месяц:",
    ]
    return "\n".join(lines)


def accruals_menu(accruals):
    kb = KeyboardBuilder()
    for accrual in accruals:
        kb.add_callback(
            text=f"{accrual.period:%m.%Y} · {money_short(accrual.total_amount)}",
            payload=f"tenant:accrual:{accrual.period:%Y-%m}",
        )
    kb.add_callback(text="← В меню", payload="menu:main")
    kb.adjust(1)
    return kb.build()


def accrual_card(accrual) -> str:
    lines = [
        f"Начисление за {accrual.period:%m.%Y}",
        f"Договор № {accrual.contract.number}",
        "",
    ]
    for line in accrual.lines.all():
        lines.append(f"• {line.description} — {money(line.amount)}")
    lines += [
        "",
        f"Итого: {money(accrual.total_amount)}",
        f"Оплачено: {money(accrual_paid(accrual))}",
        f"Долг: {money(accrual_debt(accrual))}",
        f"Статус: {accrual.get_status_display()}",
    ]
    text = "\n".join(lines)
    if len(text) > 3900:
        text = text[:3890] + "\n…"
    return text


def documents_text(documents) -> str:
    if not documents:
        return "Документов пока нет."
    lines = ["Ваши документы:", ""]
    for document in documents:
        lines.append(
            f"{document.get_kind_display()} № {document.number} "
            f"от {document.doc_date:%d.%m.%Y} — {money(document.total_amount)}"
        )
    lines += ["", "Выберите документ ниже — пришлю файл."]
    return "\n".join(lines)


def documents_menu(documents):
    kb = KeyboardBuilder()
    for document in documents:
        kind = "Счёт" if document.kind == "invoice" else "УПД"
        kb.add_callback(
            text=f"{kind} · {document.accrual.period:%m.%Y} · {money_short(document.total_amount)}",
            payload=f"tenant:document:{document.pk}",
        )
    kb.add_callback(text="← В меню", payload="menu:main")
    kb.adjust(1)
    return kb.build()


def _month_end(month: date) -> date:
    return month.replace(day=monthrange(month.year, month.month)[1])


def _period_label(start: date, end: date) -> str:
    return f"{start:%d.%m.%Y} — {_month_end(end):%d.%m.%Y}"


def accruals_table_12(accruals, start: date, end: date) -> str:
    lines = ["Начисления за 12 месяцев", _period_label(start, end), ""]
    if not accruals:
        lines.append("Начислений нет.")
        return "\n".join(lines)
    total = Decimal("0.00")
    for accrual in accruals:
        total += accrual.total_amount
        lines.append(
            f"{accrual.period:%m.%Y} · № {accrual.contract.number} · "
            f"{money(accrual.total_amount)}"
        )
        lines.append(
            "   аренда "
            f"{money(accrual.rent_amount)} · оборудование "
            f"{money(accrual.equipment_amount)} · коммунальные "
            f"{money(accrual.utilities_amount)}"
        )
    lines += ["", f"Итого начислено: {money(total)}"]
    return "\n".join(lines)


def payments_table_12(payments, start: date, end: date, pending=()) -> str:
    lines = ["Оплаты за 12 месяцев", _period_label(start, end), ""]
    if not payments:
        lines.append("Оплат нет.")
    total = Decimal("0.00")
    for payment in payments:
        total += payment.amount
        accrual_text = (
            f"за {payment.accrual.period:%m.%Y}"
            if payment.accrual_id
            else "без привязки к начислению"
        )
        lines.append(
            f"{payment.paid_on:%d.%m.%Y} · {money(payment.amount)} · "
            f"№ {payment.contract.number} · {accrual_text}"
        )
    lines += ["", f"Итого оплачено: {money(total)}"]
    if pending:
        lines += ["", "На проверке у собственника (в итог не входят):"]
        for payment_request in pending:
            accrual_text = (
                f" · за {payment_request.accrual.period:%m.%Y}"
                if payment_request.accrual_id
                else ""
            )
            lines.append(
                f"  {payment_request.reported_on:%d.%m.%Y} · "
                f"{money(payment_request.amount)} · № {payment_request.contract.number}"
                f"{accrual_text}"
            )
    return "\n".join(lines)


def reconciliation_contracts_menu(contracts):
    kb = KeyboardBuilder()
    for contract in contracts:
        kb.add_callback(
            text=f"№ {contract.number}",
            payload=f"tenant:reconciliation:{contract.pk}",
        )
    kb.add_callback(text="← В меню", payload="menu:main")
    kb.adjust(1)
    return kb.build()


def reconciliation_text(reconciliation) -> str:
    contract = reconciliation.contract
    lines = [
        "Акт сверки взаиморасчётов",
        f"Договор № {contract.number} от {contract.signed_on:%d.%m.%Y}",
        f"Арендодатель: {contract.premises.building.landlord.name}",
        f"Арендатор: {contract.tenant.display_name}",
        f"Период: {_period_label(reconciliation.start, reconciliation.end)}",
        "",
        f"Сальдо на начало: {money(reconciliation.opening_balance)}",
        "",
    ]
    for row in reconciliation.rows:
        lines.append(
            f"{row.month:%m.%Y}: начислено {money(row.accrued)} · "
            f"оплачено {money(row.paid)} · сальдо {money(row.balance)}"
        )
    lines += [
        "",
        f"Начислено за период: {money(reconciliation.accrued)}",
        f"Оплачено за период: {money(reconciliation.paid)}",
        f"Сальдо на {_month_end(reconciliation.end):%d.%m.%Y}: "
        f"{money(reconciliation.closing_balance)}",
        "",
        "Неподтверждённые заявки на оплату в акт не включены.",
    ]
    return "\n".join(lines)


def payment_accruals_menu(accruals):
    kb = KeyboardBuilder()
    for accrual in accruals:
        kb.add_callback(
            text=f"{accrual.period:%m.%Y} · {money_short(accrual.total_amount)}",
            payload=f"tenant:pay:{accrual.pk}",
        )
    kb.add_callback(text="← В меню", payload="menu:main")
    kb.adjust(1)
    return kb.build()


def payment_prompt(accrual, reported_on: date) -> str:
    return (
        f"Оплата по начислению за {accrual.period:%m.%Y}\n"
        f"Договор № {accrual.contract.number}\n"
        f"Итого начислено: {money(accrual.total_amount)}\n\n"
        f"Введите сумму, которую вы внесли. Дата внесения — {reported_on:%d.%m.%Y}.\n"
        "Например: 50000 или 50000,50\n\n"
        "После ввода заявка уйдёт собственнику на подтверждение."
    )


def payment_confirm(accrual, amount, reported_on: date) -> str:
    return (
        "Проверьте заявку на оплату:\n\n"
        f"Договор № {accrual.contract.number}\n"
        f"Начисление за {accrual.period:%m.%Y}\n"
        f"Сумма: {money(amount)}\n"
        f"Дата внесения: {reported_on:%d.%m.%Y}\n\n"
        "Отправить заявку собственнику?"
    )


def payment_confirm_menu():
    kb = KeyboardBuilder()
    kb.add_callback(text="Отправить заявку", payload="payment:submit")
    kb.add_callback(text="Отмена", payload="payment:cancel")
    kb.adjust(2)
    return kb.build()


def payment_request_sent(payment_request) -> str:
    accrual_text = (
        f"Начисление за {payment_request.accrual.period:%m.%Y}"
        if payment_request.accrual_id
        else "Без привязки к начислению"
    )
    return (
        "Заявка на оплату отправлена собственнику.\n\n"
        f"{money(payment_request.amount)}\n"
        f"Договор № {payment_request.contract.number}\n"
        f"{accrual_text}\n"
        f"Дата внесения: {payment_request.reported_on:%d.%m.%Y}\n\n"
        "После подтверждения оплата появится в начислениях."
    )


def owner_payment_requests_text(requests, headline: str = "") -> str:
    if not requests:
        return (headline + "\n\n" if headline else "") + "Заявок на оплату на подтверждении нет."
    lines = [headline, ""] if headline else []
    lines += ["Заявки на оплату на подтверждении:", ""]
    for number, payment_request in enumerate(requests, start=1):
        accrual_text = (
            f"начисление {payment_request.accrual.period:%m.%Y}"
            if payment_request.accrual_id
            else "без привязки к начислению"
        )
        lines += [
            f"{number}. {payment_request.tenant.display_name} — "
            f"{money(payment_request.amount)}",
            f"   Договор № {payment_request.contract.number} · {accrual_text}",
            f"   Дата внесения: {payment_request.reported_on:%d.%m.%Y}",
        ]
    return "\n".join(lines)


def owner_payment_requests_menu(requests):
    kb = KeyboardBuilder()
    for payment_request in requests:
        kb.add_callback(
            text=f"✅ {money_short(payment_request.amount)} · "
            f"{payment_request.tenant.display_name[:16]}",
            payload=f"landlord:pay:confirm:{payment_request.pk}",
        )
        kb.add_callback(
            text="Отклонить",
            payload=f"landlord:pay:reject:{payment_request.pk}",
        )
    kb.add_callback(text="← В меню", payload="menu:main")
    kb.adjust(2)
    return kb.build()


def supplier_reminder_text(building, period) -> str:
    return (
        "Напоминание: передайте показания поставщикам\n\n"
        f"{building.name}\n"
        f"Электроэнергия и газ · {period:%m.%Y}\n\n"
        "После передачи нажмите кнопку «Показания переданы»."
    )


def supplier_reminder_menu(building, period):
    kb = KeyboardBuilder()
    kb.add_callback(
        text="✅ Показания переданы",
        payload=f"landlord:supplier:submit:{building.pk}:{period:%Y-%m}",
    )
    kb.adjust(1)
    return kb.build()


def supplier_readings_status_text(rows, period) -> str:
    lines = [f"Показания поставщикам энергоносителей — {period:%m.%Y}", ""]
    if not rows:
        lines.append("Нет зданий с активными услугами электроэнергии или газа.")
        return "\n".join(lines)
    for row in rows:
        if row.submitted:
            who = row.submitted_by.get_full_name() if row.submitted_by else "—"
            lines.append(
                f"✅ {row.building.name}: переданы "
                f"{row.submitted_at:%d.%m.%Y} · {who}"
            )
        else:
            lines.append(f"⏳ {row.building.name}: не переданы")
    return "\n".join(lines)


def num(value) -> str:
    text = f"{value:.3f}".rstrip("0").rstrip(".")
    return text or "0"


def readings_text(infos) -> str:
    lines = ["Ваши счётчики:", ""]
    for info in infos:
        meter = info.meter
        lines.append(f"• {meter.service.name} — помещение {meter.premises.number}")
        if info.last is not None:
            lines.append(f"  последнее: {num(info.last.value)} за {info.last.period:%m.%Y}")
        else:
            lines.append(f"  начальное: {num(meter.initial_value)}")
    lines += ["", "Выберите счётчик и пришлите новое показание."]
    return "\n".join(lines)


def readings_menu(infos):
    kb = KeyboardBuilder()
    for info in infos:
        meter = info.meter
        kb.add_callback(
            text=f"{meter.service.name[:14]} · {meter.premises.number}",
            payload=f"reading:pick:{meter.pk}",
        )
    kb.add_callback(text="← В меню", payload="menu:main")
    kb.adjust(1)
    return kb.build()


def reading_prompt(info) -> str:
    meter = info.meter
    return (
        "Передача показаний\n\n"
        f"{meter.service.name} ({meter.service.unit})\n"
        f"{meter.premises.building.name}, помещение {meter.premises.number}\n"
        f"Счётчик {meter.serial_number}\n"
        f"Предыдущее показание: {num(info.base)}\n\n"
        "Пришлите новое значение числом (можно с запятой)"
    )


def cancel_menu():
    return (
        KeyboardBuilder()
        .add_callback(text="Отмена", payload="reading:cancel")
        .adjust(1)
        .build()
    )


def reading_confirm(info, value) -> str:
    return (
        "Проверьте показание:\n\n"
        f"{info.meter.service.name}, счётчик {info.meter.serial_number}\n"
        f"Было: {num(info.base)}\n"
        f"Стало: {num(value)}\n"
        f"Расход: {num(value - info.base)}\n\n"
        "Сохранить?"
    )


def confirm_menu():
    kb = KeyboardBuilder()
    kb.add_callback(text="Сохранить", payload="reading:save")
    kb.add_callback(text="Отмена", payload="reading:cancel")
    kb.adjust(2)
    return kb.build()


def reading_saved(reading) -> str:
    return (
        "Показания сохранены.\n\n"
        f"{reading.meter.service.name}, счётчик {reading.meter.serial_number}\n"
        f"{num(reading.value)} за {reading.period:%m.%Y}"
    )
