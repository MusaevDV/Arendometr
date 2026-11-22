"""Хранилище статики: хешированные имена + мягкий манифест.

* manifest_strict=False и запасной вариант в hashed_name нужны, чтобы страницы
  и тесты работали без предварительного collectstatic (локальная разработка);
* в Docker collectstatic выполняется при сборке образа, и ссылки получают хеши.
"""

from whitenoise.storage import CompressedManifestStaticFilesStorage


class StaticFilesStorage(CompressedManifestStaticFilesStorage):
    manifest_strict = False

    def hashed_name(self, name, content=None, filename=None):
        try:
            return super().hashed_name(name, content, filename)
        except ValueError:
            # Файла ещё нет в STATIC_ROOT (collectstatic не запускался).
            return name
