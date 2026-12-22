import logging
from datetime import date

from asgiref.sync import sync_to_async
from django.utils import timezone
from maxo import Router
from maxo.routing.filters import CommandStart
from maxo.types import BotStarted, MessageCallback, MessageCreated
from maxo.utils.upload_media import BufferedInputFile, FSInputFile

from notifications.services import (
    notify_payment_confirmed,
    notify_payment_rejected,
    notify_payment_request_created,
    notify_supplier_readings_submitted,
)

from . import report_images, services, ui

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

    if not payload.startswith(("reading:", "payment:")):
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
        elif payload == "tenant:reconciliation":
            await _tenant_reconciliation(callback, actor)
        elif payload.startswith("tenant:reconciliation:"):
            await _tenant_reconciliation_contract(callback, actor, payload)
        elif payload == "tenant:accruals12":
            await _tenant_accruals_12(callback, actor)
        elif payload == "tenant:payments12":
            await _tenant_payments_12(callback, actor)
        elif payload == "tenant:payment":
            await _tenant_payment_start(callback, actor)
        elif payload.startswith("tenant:pay:"):
            await _tenant_payment_accrual(callback, actor, payload)
        elif payload == "payment:submit":
            await _payment_submit(callback, actor)
        elif payload == "payment:cancel":
            await _payment_cancel(callback, actor)
        elif payload == "landlord:payments":
            await _owner_payment_requests(callback, actor)
        elif payload.startswith("landlord:pay:confirm:"):
            await _owner_payment_confirm(callback, actor, payload)
        elif payload.startswith("landlord:pay:reject:"):
            await _owner_payment_reject(callback, actor, payload)
        elif payload == "landlord:readings":
            await _owner_supplier_readings(callback, actor)
        elif payload.startswith("landlord:supplier:submit:"):
            await _owner_supplier_submit(callback, actor, payload)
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
    if state is not None and state.state == services.STATE_PAYMENT_AMOUNT:
        await _payment_amount(message, state, text)
        return
    if state is not None and state.state == services.STATE_PAYMENT_CONFIRM:
        await message.answer(
            "Нажмите «Отправить заявку» или «Отмена».",
            keyboard=ui.payment_confirm_menu(),
        )
        return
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
    if payload.startswith(("reading:", "payment:")):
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


async def _tenant_accruals_12(callback: MessageCallback, actor) -> None:
    start, end = services.statement_window()
    accruals = await services.tenant_accruals_12(actor.user)
    await _send_report_image(
        callback,
        report_images.accruals_report_image(accruals, start, end),
        "accruals-12m.png",
        "Начисления за 12 месяцев.",
        ui.accruals_table_12(accruals, start, end),
    )


async def _tenant_payments_12(callback: MessageCallback, actor) -> None:
    start, end = services.statement_window()
    payments = await services.tenant_payments_12(actor.user)
    pending = await services.tenant_pending_payment_requests(actor.user)
    await _send_report_image(
        callback,
        report_images.payments_report_image(payments, start, end, pending),
        "payments-12m.png",
        "Оплаты за 12 месяцев.",
        ui.payments_table_12(payments, start, end, pending),
    )


async def _tenant_reconciliation(callback: MessageCallback, actor) -> None:
    contracts = await services.tenant_contracts(actor.user)
    if not contracts:
        await _show(callback, "У вас пока нет договоров.", ui.back_menu())
        return
    if len(contracts) == 1:
        await _show_tenant_reconciliation(callback, actor, contracts[0].pk)
        return
    await _show(
        callback,
        "Выберите договор для акта сверки:",
        ui.reconciliation_contracts_menu(contracts),
    )


async def _tenant_reconciliation_contract(
    callback: MessageCallback, actor, payload: str
) -> None:
    try:
        contract_id = int(payload.rsplit(":", 1)[1])
    except (IndexError, ValueError):
        contract_id = 0
    await _show_tenant_reconciliation(callback, actor, contract_id)


async def _show_tenant_reconciliation(
    callback: MessageCallback, actor, contract_id: int
) -> None:
    reconciliation = await services.tenant_reconciliation(actor.user, contract_id)
    if reconciliation is None:
        await _show(callback, "Договор не найден.", ui.back_menu())
        return
    await _send_report_image(
        callback,
        report_images.reconciliation_report_image(reconciliation),
        "reconciliation-12m.png",
        f"Акт сверки по договору № {reconciliation.contract.number}.",
        ui.reconciliation_text(reconciliation),
    )


async def _send_report_image(
    callback: MessageCallback, image: bytes, filename: str, caption: str, fallback: str
) -> None:
    try:
        await callback.send_message(
            text=caption,
            media=[BufferedInputFile.image(image, filename)],
            keyboard=ui.back_menu(),
        )
    except Exception:
        log.exception("Не удалось отправить картинку отчёта %s", filename)
        await _show(callback, fallback, ui.back_menu())


async def _tenant_payment_start(callback: MessageCallback, actor) -> None:
    accruals = await services.tenant_accruals_12(actor.user)
    if not accruals:
        await _show(callback, "Начислений для оплаты нет.", ui.back_menu())
        return
    await _show(
        callback,
        "Выберите начисление, по которому вносите оплату:",
        ui.payment_accruals_menu(accruals),
    )


async def _tenant_payment_accrual(callback: MessageCallback, actor, payload: str) -> None:
    try:
        accrual_id = int(payload.rsplit(":", 1)[1])
    except (IndexError, ValueError):
        accrual_id = 0
    accruals = await services.tenant_accruals_12(actor.user)
    accrual = next((item for item in accruals if item.pk == accrual_id), None)
    if accrual is None:
        await _show(callback, "Начисление не найдено.", ui.back_menu())
        return
    await sync_to_async(services.set_state)(
        actor.account.max_user_id,
        services.STATE_PAYMENT_AMOUNT,
        accrual_id=accrual.pk,
    )
    await _show(
        callback,
        ui.payment_prompt(accrual, timezone.localdate()),
        ui.cancel_menu(),
    )


async def _payment_amount(message: MessageCreated, state, text: str) -> None:
    actor = await _actor(message.user_id)
    if actor.role != services.ROLE_TENANT:
        await sync_to_async(services.clear_state)(message.user_id)
        await message.answer("Сообщать об оплате может только арендатор.")
        return
    if text.lower() in ("отмена", "cancel"):
        await sync_to_async(services.clear_state)(message.user_id)
        await message.answer(
            "Отменено.\n\n" + ui.greeting(actor.role, actor.display_name),
            keyboard=ui.main_menu(actor.role),
        )
        return
    try:
        amount = services.parse_payment_amount(text)
    except services.PaymentRequestError as exc:
        await message.answer(str(exc), keyboard=ui.cancel_menu())
        return
    accrual_id = int((state.data or {}).get("accrual_id", 0))
    accruals = await services.tenant_accruals_12(actor.user)
    accrual = next((item for item in accruals if item.pk == accrual_id), None)
    if accrual is None:
        await sync_to_async(services.clear_state)(message.user_id)
        await message.answer("Начисление не найдено. Начните заново.", keyboard=ui.back_menu())
        return
    reported_on = timezone.localdate()
    await sync_to_async(services.set_state)(
        message.user_id,
        services.STATE_PAYMENT_CONFIRM,
        accrual_id=accrual.pk,
        amount=str(amount),
        reported_on=reported_on.isoformat(),
    )
    await message.answer(
        ui.payment_confirm(accrual, amount, reported_on),
        keyboard=ui.payment_confirm_menu(),
    )


async def _payment_submit(callback: MessageCallback, actor) -> None:
    state = await sync_to_async(services.get_state)(actor.account.max_user_id)
    if state is None or state.state != services.STATE_PAYMENT_CONFIRM:
        await _show(callback, "Сессия истекла. Начните заново.", ui.back_menu())
        return
    data = state.data or {}
    try:
        amount = services.parse_payment_amount(str(data.get("amount", "")))
        reported_on = date.fromisoformat(str(data.get("reported_on", "")))
        payment_request = await services.tenant_create_payment_request(
            actor.user,
            int(data.get("accrual_id") or 0),
            amount,
            reported_on=reported_on,
        )
    except (services.PaymentRequestError, ValueError) as exc:
        await sync_to_async(services.clear_state)(actor.account.max_user_id)
        await _show(callback, str(exc), ui.back_menu())
        return
    await sync_to_async(services.clear_state)(actor.account.max_user_id)
    await sync_to_async(notify_payment_request_created)(payment_request)
    await _show(callback, ui.payment_request_sent(payment_request), ui.back_menu())


async def _payment_cancel(callback: MessageCallback, actor) -> None:
    await sync_to_async(services.clear_state)(actor.account.max_user_id)
    await _show(
        callback,
        "Отменено.\n\n" + ui.greeting(actor.role, actor.display_name),
        ui.main_menu(actor.role),
    )


async def _owner_payment_requests(
    callback: MessageCallback, actor, headline: str = ""
) -> None:
    try:
        requests = await services.owner_pending_payment_requests(actor.user)
    except services.PaymentRequestError as exc:
        await _show(callback, str(exc), ui.back_menu())
        return
    await _show(
        callback,
        ui.owner_payment_requests_text(requests, headline),
        ui.owner_payment_requests_menu(requests),
    )


async def _owner_payment_confirm(
    callback: MessageCallback, actor, payload: str
) -> None:
    try:
        request_id = int(payload.rsplit(":", 1)[1])
    except (IndexError, ValueError):
        request_id = 0
    try:
        payment_request = await services.owner_confirm_payment_request(
            actor.user, request_id
        )
    except services.PaymentRequestError as exc:
        await _owner_payment_requests(callback, actor, f"Не удалось подтвердить: {exc}")
        return
    await sync_to_async(notify_payment_confirmed)(payment_request)
    headline = (
        f"Оплата {ui.money(payment_request.amount)} подтверждена. "
        f"Дата внесения: {payment_request.reported_on:%d.%m.%Y}."
    )
    await _owner_payment_requests(callback, actor, headline)


async def _owner_payment_reject(
    callback: MessageCallback, actor, payload: str
) -> None:
    try:
        request_id = int(payload.rsplit(":", 1)[1])
    except (IndexError, ValueError):
        request_id = 0
    try:
        payment_request = await services.owner_reject_payment_request(
            actor.user, request_id
        )
    except services.PaymentRequestError as exc:
        await _owner_payment_requests(callback, actor, f"Не удалось отклонить: {exc}")
        return
    await sync_to_async(notify_payment_rejected)(payment_request)
    await _owner_payment_requests(callback, actor, "Заявка отклонена.")


async def _owner_supplier_readings(callback: MessageCallback, actor) -> None:
    rows = await services.owner_supplier_reading_status(actor.user)
    await _show(
        callback,
        ui.supplier_readings_status_text(rows, timezone.localdate()),
        ui.back_menu(),
    )


async def _owner_supplier_submit(
    callback: MessageCallback, actor, payload: str
) -> None:
    try:
        _, building_raw, month_raw = payload.rsplit(":", 2)
        building_id = int(building_raw)
        period = date.fromisoformat(f"{month_raw}-01")
    except (IndexError, ValueError):
        await _show(callback, "Ссылка на задачу устарела.", ui.back_menu())
        return
    try:
        submission, changed = await services.owner_submit_supplier_readings(
            actor.user, building_id, period
        )
    except services.SupplierReadingError as exc:
        await _show(callback, str(exc), ui.back_menu())
        return
    if changed:
        await sync_to_async(notify_supplier_readings_submitted)(submission)
        text = (
            f"Отмечено: показания поставщикам за {submission.period:%m.%Y} "
            f"по зданию «{submission.building.name}» переданы.\n\n"
            "Собственник получил уведомление."
        )
    else:
        text = (
            f"Показания поставщикам за {submission.period:%m.%Y} "
            f"по зданию «{submission.building.name}» уже отмечены."
        )
    await _show(callback, text, ui.back_menu())
