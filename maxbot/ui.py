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
        kb.add_callback(text="Оплата", payload="tenant:payment")
        kb.adjust(2, 2, 1)
    elif role == ROLE_LANDLORD:
        kb.add_callback(text="Сводка", payload="landlord:summary")
        kb.add_callback(text="Показания", payload="landlord:readings")
        kb.add_callback(text="Начисления", payload="landlord:accruals")
        kb.add_callback(text="Платежи", payload="landlord:payments")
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