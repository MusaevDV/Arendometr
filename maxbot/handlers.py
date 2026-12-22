import logging

from asgiref.sync import sync_to_async
from maxo import Router
from maxo.routing.filters import CommandStart
from maxo.types import BotStarted, MessageCallback, MessageCreated
from maxo.utils.upload_media import FSInputFile

from . import services, ui

log = logging.getLogger(__name__)
router = Router()


async def _actor(max_user_id: int) -> services.Actor:
    return await sync_to_async(services.get_actor)(max_user_id)


@router.bot_started()
async def on_bot_started(event: BotStarted) -> None:
    await sync_to_async(services.clear_state)(event.user.user_id)
    payload = event.payload if isinstance(event.payload, str) else ""
    if payload:
        await _bind_and_reply(event.send_message, payload, event.user.user_id)
        return

    actor = await _actor(event.user.user_id)
    await event.send_message(
        ui.greeting(actor.role, actor.display_name),
        keyboard=ui.main_menu(actor.role),
    )


@router.message_created(CommandStart())
async def on_start_command(message: MessageCreated) -> None:
    await sync_to_async(services.clear_state)(message.user_id)
    token = (message.text or "").strip().partition(" ")[2].strip()
    if token:
        await _bind_and_reply(message.answer, token, message.user_id)
        return

    actor = await _actor(message.user_id)
    await message.answer(
        ui.greeting(actor.role, actor.display_name),
        keyboard=ui.main_menu(actor.role),
    )


async def _bind_and_reply(send, token: str, max_user_id: int) -> None:
    try:
        await sync_to_async(services.consume_link)(token, max_user_id)
    except services.LinkError as exc:
        await send(str(exc))
        return

    actor = await _actor(max_user_id)  # роль уже после привязки
    await send(
        "Готово, аккаунт привязан.\n\n" + ui.greeting(actor.role, actor.display_name),
        keyboard=ui.main_menu(actor.role),
    )


@router.message_callback()
async def on_button(callback: MessageCallback) -> None:
    actor = await _actor(callback.user.user_id)
    payload = callback.payload or ""
    log.info(
        "callback: max_user_id=%s role=%s payload=%r",
        actor.account.max_user_id,
        actor.role,
        payload,
    )

    if payload == "menu:main":
        await callback.callback_answer()
        await sync_to_async(services.clear_state)(actor.account.max_user_id)
        await _show(
            callback,
            ui.greeting(actor.role, actor.display_name),
            ui.main_menu(actor.role),
        )
        return

    if not _allowed(actor.role, payload):
        log.warning(
            "Отказ: max_user_id=%s role=%s payload=%s",
            actor.account.max_user_id,
            actor.role,
            payload,
        )
        await callback.callback_answer("Нет доступа")
        return

    await callback.callback_answer()

    if not payload.startswith("reading:"):
        await sync_to_async(services.clear_state)(actor.account.max_user_id)

    try:
        if payload == "tenant:contract":
            await _tenant_contracts(callback, actor)
        elif payload.startswith("tenant:contract:"):
            await _tenant_contract(callback, actor, payload)
        elif payload == "tenant:accruals":
            await _tenant_accruals(callback, actor)
        elif payload.startswith("tenant:accrual:"):
            await _tenant_accrual(callback, actor, payload)
        elif payload == "tenant:documents":
            await _tenant_documents(callback, actor)
        elif payload.startswith("tenant:document:"):
            await _tenant_document(callback, actor, payload)
        elif payload == "tenant:readings":
            await _tenant_readings(callback, actor)
        elif payload.startswith("reading:pick:"):
            await _reading_pick(callback, actor, payload)
        elif payload == "reading:save":
            await _reading_save(callback, actor)
        elif payload == "reading:cancel":
            await _reading_cancel(callback, actor)
        else:
            log.warning("Неизвестный payload: %r", payload)
            await _show(callback, ui.section_stub(payload), ui.back_menu())
    except Exception:
        log.exception("Ошибка обработки payload=%s", payload)
        await _show(
            callback,
            "Не получилось загрузить данные. Попробуйте ещё раз.",
            ui.back_menu(),
        )


async def _tenant_contracts(callback: MessageCallback, actor) -> None:
    contracts = await services.tenant_contracts(actor.user)
    if not contracts:
        await _show(callback, "У вас пока нет договоров. Обратитесь к арендодателю.", ui.back_menu())
        return
    if len(contracts) == 1:
        await _show_contract(callback, contracts[0])
        return
    await _show(callback, "Ваши договоры:", ui.contracts_menu(contracts))


async def _tenant_contract(callback: MessageCallback, actor, payload: str) -> None:
    try:
        contract_id = int(payload.rsplit(":", 1)[1])
    except (IndexError, ValueError):
        contract_id = 0

    contracts = await services.tenant_contracts(actor.user)
    contract = next((item for item in contracts if item.pk == contract_id), None)
    if contract is None:
        log.warning("Запрошен чужой договор: payload=%s max_user_id=%s", payload, actor.account.max_user_id)
        await _show(callback, "Договор не найден.", ui.back_menu())
        return
    await _show_contract(callback, contract)


async def _show_contract(callback: MessageCallback, contract) -> None:
    await _show(callback, ui.contract_card(contract), ui.back_menu())
    if not contract.file:
        return
    try:
        await callback.send_message(
            text=f"Договор № {contract.number} — файл PDF",
            media=[
                FSInputFile.file(
                    contract.file.path,
                    file_name=f"Договор-{contract.number}.pdf",
                )
            ],
            keyboard=ui.back_menu(),
        )
    except Exception:
        log.exception("Не удалось отправить файл договора %s", contract.number)
        await callback.send_message(
            "Файл договора не удалось отправить. Попросите арендодателя."
        )


async def _tenant_accruals(callback: MessageCallback, actor) -> None:
    accruals = await services.tenant_accruals(actor.user)
    if not accruals:
        await _show(callback, "Начислений пока нет.", ui.back_menu())
        return
    await _show(callback, ui.accruals_overview(accruals), ui.accruals_menu(accruals))


async def _tenant_accrual(callback: MessageCallback, actor, payload: str) -> None:
    period = payload.rsplit(":", 1)[-1]
    accruals = await services.tenant_accruals(actor.user)
    accrual = next(
        (item for item in accruals if f"{item.period:%Y-%m}" == period),
        None,
    )
    if accrual is None:
        await _show(callback, "Начисление не найдено.", ui.back_menu())
        return
    await _show(callback, ui.accrual_card(accrual), ui.accruals_menu(accruals))


async def _tenant_documents(callback: MessageCallback, actor) -> None:
    documents = await services.tenant_documents(actor.user)
    if not documents:
        await _show(callback, "Документов пока нет.", ui.back_menu())
        return
    await _show(callback, ui.documents_text(documents), ui.documents_menu(documents))


async def _tenant_document(callback: MessageCallback, actor, payload: str) -> None:
    try:
        document_id = int(payload.rsplit(":", 1)[1])
    except (IndexError, ValueError):
        document_id = 0
    documents = await services.tenant_documents(actor.user, limit=100)
    document = next((item for item in documents if item.pk == document_id), None)
    if document is None:
        log.warning(
            "Запрошен чужой документ: payload=%s max_user_id=%s",
            payload,
            actor.account.max_user_id,
        )
        await _show(callback, "Документ не найден.", ui.back_menu())
        return
    if not document.pdf_file:
        await _show(callback, "PDF документа не сформирован.", ui.back_menu())
        return
    try:
        await callback.send_message(
            text=(
                f"{document.get_kind_display()} № {document.number} "
                f"от {document.doc_date:%d.%m.%Y} — {ui.money(document.total_amount)}"
            ),
            media=[
                FSInputFile.file(
                    document.pdf_file.path,
                    file_name=f"{document.number.replace('/', '_')}.pdf",
                )
            ],
            keyboard=ui.back_menu(),
        )
    except Exception:
        log.exception("Не удалось отправить документ %s в MAX", document.number)
        await callback.send_message(
            "Файл документа не удалось отправить. Попросите арендодателя."
        )
        return
    await sync_to_async(services.mark_document_sent_to_max)(
        document, actor.account.max_user_id
    )


@router.message_created()
async def on_text(message: MessageCreated) -> None:
    text = (message.text or "").strip()
    token = text.partition(" ")[2].strip() if text.startswith("/start") else ""
    if token:
        await _bind_and_reply(message.answer, token, message.user_id)
        return

    state = await sync_to_async(services.get_state)(message.user_id)
    if state is not None and state.state == services.STATE_READING_VALUE:
        await _reading_value(message, state, text)
        return
    if state is not None and state.state == services.STATE_READING_CONFIRM:
        await message.answer(
            "Нажмите «Сохранить» или «Отмена».",
            keyboard=ui.confirm_menu(),
        )
        return

    actor = await _actor(message.user_id)
    await message.answer("Не понял. Вот меню:", keyboard=ui.main_menu(actor.role))


def _allowed(role: str, payload: str) -> bool:
    if payload.startswith("tenant:"):
        return role == services.ROLE_TENANT
    if payload.startswith("reading:"):
        return role == services.ROLE_TENANT
    if payload.startswith("landlord:"):
        return role == services.ROLE_LANDLORD
    if payload.startswith("guest:"):
        return role == services.ROLE_GUEST
    return True


async def _show(callback: MessageCallback, text: str, keyboard) -> None:
    if callback.message is None:
        await callback.send_message(text=text, keyboard=keyboard)
    else:
        await callback.edit_message(text=text, keyboard=keyboard)


async def _tenant_readings(callback: MessageCallback, actor) -> None:
    infos = await services.tenant_meters(actor.user)
    if not infos:
        await _show(callback, "У вас нет активных счётчиков.", ui.back_menu())
        return
    await _show(callback, ui.readings_text(infos), ui.readings_menu(infos))


async def _reading_pick(callback: MessageCallback, actor, payload: str) -> None:
    try:
        meter_id = int(payload.rsplit(":", 1)[1])
    except (IndexError, ValueError):
        meter_id = 0

    infos = await services.tenant_meters(actor.user)
    info = next((item for item in infos if item.meter.pk == meter_id), None)
    if info is None:
        log.warning("Запрошен чужой счётчик: payload=%s max_user_id=%s", payload, actor.account.max_user_id)
        await _show(callback, "Счётчик не найден.", ui.back_menu())
        return

    await sync_to_async(services.set_state)(
        actor.account.max_user_id,
        services.STATE_READING_VALUE,
        meter_id=meter_id,
    )
    await _show(callback, ui.reading_prompt(info), ui.cancel_menu())


async def _reading_value(message: MessageCreated, state, text: str) -> None:
    actor = await _actor(message.user_id)
    if actor.role != services.ROLE_TENANT:
        await sync_to_async(services.clear_state)(message.user_id)
        await message.answer("Передача показаний доступна арендатору.")
        return

    meter_id = int((state.data or {}).get("meter_id", 0))
    infos = await services.tenant_meters(actor.user)
    info = next((item for item in infos if item.meter.pk == meter_id), None)
    if info is None:
        await sync_to_async(services.clear_state)(message.user_id)
        await message.answer("Счётчик не найден. Начните заново.", keyboard=ui.back_menu())
        return

    if text.lower() in ("отмена", "cancel"):
        await sync_to_async(services.clear_state)(message.user_id)
        await message.answer(
            "Отменено.\n\n" + ui.greeting(actor.role, actor.display_name),
            keyboard=ui.main_menu(actor.role),
        )
        return

    try:
        value = services.parse_reading_value(text)
        services.check_reading_value(value, info.base)
    except services.ReadingError as exc:
        await message.answer(str(exc), keyboard=ui.cancel_menu())
        return

    await sync_to_async(services.set_state)(
        message.user_id,
        services.STATE_READING_CONFIRM,
        meter_id=meter_id,
        value=str(value),
    )
    await message.answer(ui.reading_confirm(info, value), keyboard=ui.confirm_menu())


async def _reading_save(callback: MessageCallback, actor) -> None:
    state = await sync_to_async(services.get_state)(actor.account.max_user_id)
    if state is None or state.state != services.STATE_READING_CONFIRM:
        await _show(callback, "Сессия истекла. Начните заново.", ui.back_menu())
        return

    data = state.data or {}
    try:
        value = services.parse_reading_value(str(data.get("value", "")))
        reading = await services.save_reading(
            actor.user, int(data.get("meter_id", 0)), value
        )
    except services.ReadingError as exc:
        await sync_to_async(services.clear_state)(actor.account.max_user_id)
        await _show(callback, str(exc), ui.back_menu())
        return

    await sync_to_async(services.clear_state)(actor.account.max_user_id)
    await _show(callback, ui.reading_saved(reading), ui.back_menu())


async def _reading_cancel(callback: MessageCallback, actor) -> None:
    await sync_to_async(services.clear_state)(actor.account.max_user_id)
    await _show(
        callback,
        "Отменено.\n\n" + ui.greeting(actor.role, actor.display_name),
        ui.main_menu(actor.role),
    )
