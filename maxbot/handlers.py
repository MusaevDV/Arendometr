import logging

from asgiref.sync import sync_to_async
from maxo import Router
from maxo.routing.filters import CommandStart
from maxo.types import BotStarted, MessageCallback, MessageCreated

from . import services, ui

log = logging.getLogger(__name__)
router = Router()


async def _actor(max_user_id: int) -> services.Actor:
    return await sync_to_async(services.get_actor)(max_user_id)


@router.bot_started()
async def on_bot_started(event: BotStarted) -> None:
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

    if payload == "menu:main":
        await callback.callback_answer()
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
    await _show(callback, ui.section_stub(payload), ui.back_menu())


@router.message_created()
async def on_text(message: MessageCreated) -> None:
    text = (message.text or "").strip()
    token = text.partition(" ")[2].strip() if text.startswith("/start") else ""
    if token:
        await _bind_and_reply(message.answer, token, message.user_id)
        return

    actor = await _actor(message.user_id)
    await message.answer("Не понял. Вот меню:", keyboard=ui.main_menu(actor.role))


def _allowed(role: str, payload: str) -> bool:
    if payload.startswith("tenant:"):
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
