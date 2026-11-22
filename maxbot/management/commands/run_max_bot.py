import logging

from django.conf import settings
from django.core.management.base import BaseCommand, CommandError
from maxo import Bot, Dispatcher

from maxbot.handlers import router


class Command(BaseCommand):
    help = "Long polling бота MAX"

    def handle(self, *args, **options):
        token = settings.MAX_BOT_TOKEN
        if not token:
            raise CommandError(
                "MAX_BOT_TOKEN не задан: добавь его в .env и перезапусти терминал"
            )

        logging.basicConfig(
            level=logging.INFO,
            format="%(asctime)s %(levelname)s %(name)s: %(message)s",
        )

        bot = Bot(token)
        dp = Dispatcher()
        dp.include(router)

        self.stdout.write("Бот слушает MAX, Ctrl+C — остановить")
        try:
            dp.run_polling(bot)
        except KeyboardInterrupt:
            self.stdout.write("Остановлен")