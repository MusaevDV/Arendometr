"""Отправка сообщений MAX вне обработчиков long polling."""

import logging

from asgiref.sync import async_to_sync
from django.conf import settings
from django.utils import timezone
from maxo import Bot
from maxo.types.facades.attachments import AttachmentsFacade
from maxo.utils.upload_media import FSInputFile

from .models import MaxAccount

logger = logging.getLogger(__name__)


async def _send_text_async(max_user_id: int, text: str) -> None:
    bot = Bot(settings.MAX_BOT_TOKEN)
    async with bot.context():
        await bot.send_message(user_id=max_user_id, text=text[:4000])


def send_text_to_user(user, text: str) -> bool:
    """Отправить текст в MAX, если пользователь привязал аккаунт."""
    if not getattr(settings, "MAX_BOT_TOKEN", ""):
        return False
    account = MaxAccount.objects.filter(user=user).first()
    if account is None:
        return False
    try:
        async_to_sync(_send_text_async)(account.max_user_id, text)
    except Exception:  # noqa: BLE001 - канал MAX не должен ломать основной сценарий
        logger.exception("Не удалось отправить сообщение в MAX user=%s", user.pk)
        return False
    return True


async def _send_keyboard_async(max_user_id: int, text: str, keyboard) -> None:
    bot = Bot(settings.MAX_BOT_TOKEN)
    async with bot.context():
        attachments = await AttachmentsFacade(bot).build_attachments(
            base=[],
            keyboard=keyboard,
        )
        await bot.send_message(
            user_id=max_user_id,
            text=text[:4000],
            attachments=attachments,
        )


def send_text_with_keyboard_to_user(user, text: str, keyboard) -> bool:
    """Отправить сообщение с inline-кнопками в MAX."""
    if not getattr(settings, "MAX_BOT_TOKEN", ""):
        return False
    account = MaxAccount.objects.filter(user=user).first()
    if account is None:
        return False
    try:
        async_to_sync(_send_keyboard_async)(account.max_user_id, text, keyboard)
    except Exception:  # noqa: BLE001
        logger.exception("Не удалось отправить кнопочное сообщение в MAX user=%s", user.pk)
        return False
    return True


async def _send_document_async(
    max_user_id: int, text: str, path, file_name: str
) -> None:
    bot = Bot(settings.MAX_BOT_TOKEN)
    async with bot.context():
        attachments = await AttachmentsFacade(bot).build_attachments(
            base=[],
            files=[FSInputFile.file(path, file_name=file_name)],
        )
        await bot.send_message(
            user_id=max_user_id,
            text=text[:4000],
            attachments=attachments,
        )


def send_invoice_to_max(document, *, force: bool = False) -> tuple[bool, str]:
    """Отправить счёт файлом всем привязанным к MAX пользователям арендатора."""
    from documents.models import ClosingDocument
    from documents.services import invoice_email_text
    from notifications.services import tenant_users

    if document.kind != ClosingDocument.Kind.INVOICE:
        return False, "В MAX отправляется только счёт на оплату."
    if document.max_sent_at and not force:
        return False, "Счёт уже отправлялся в MAX."
    if not getattr(settings, "MAX_BOT_TOKEN", ""):
        return False, "MAX-бот не настроен: задайте MAX_BOT_TOKEN в окружении."
    if not document.pdf_file:
        return False, "PDF счёта не сформирован — перегенерируйте документы."

    tenant = document.accrual.contract.tenant
    accounts = list(
        MaxAccount.objects.filter(user__in=tenant_users(tenant))
        .order_by("pk")
        .distinct()
    )
    if not accounts:
        return False, "У арендатора нет привязанного MAX-аккаунта."

    subject, body = invoice_email_text(document)
    text = f"{subject}\n\n{body}"
    file_name = f"{document.number.replace('/', '_')}.pdf"
    try:
        path = document.pdf_file.path
    except (AttributeError, NotImplementedError):
        logger.exception("У счёта %s нет локального файла для MAX", document.pk)
        return False, "Не удалось получить файл счёта для MAX."

    sent: list[str] = []
    failed: list[str] = []
    for account in accounts:
        try:
            async_to_sync(_send_document_async)(
                account.max_user_id, text, path, file_name
            )
        except Exception:  # noqa: BLE001
            logger.exception(
                "Не удалось отправить счёт %s в MAX user_id=%s",
                document.number,
                account.max_user_id,
            )
            failed.append(str(account.max_user_id))
        else:
            sent.append(str(account.max_user_id))

    if not sent:
        return False, "Не удалось отправить счёт в MAX."
    document.max_sent_at = timezone.now()
    document.max_sent_to = ", ".join(sent)[:500]
    document.save(update_fields=["max_sent_at", "max_sent_to"])
    message = f"Счёт отправлен в MAX: {len(sent)}."
    if failed:
        message += f" Не удалось: {', '.join(failed)}."
    return True, message
