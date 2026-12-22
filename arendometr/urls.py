from django.conf import settings
from django.contrib import admin
from django.contrib.auth import views as auth_views
from django.db import connection
from django.http import JsonResponse
from django.urls import include, path, re_path
from django.views.static import serve

from accounts import views as accounts_views

admin.site.site_header = "Арендометр — управление арендой"
admin.site.site_title = "Арендометр"
admin.site.index_title = "Панель арендодателя"


def healthz(request):
    """Проверка живости для Docker healthcheck."""
    try:
        connection.ensure_connection()
    except Exception:  # pragma: no cover - защита от недоступной БД
        return JsonResponse({"status": "error", "database": "unavailable"}, status=503)
    return JsonResponse({"status": "ok", "database": "ok"})


urlpatterns = [
    path("admin/", admin.site.urls),
    path("healthz/", healthz, name="healthz"),
    path(
        "login/",
        auth_views.LoginView.as_view(template_name="registration/login.html"),
        name="login",
    ),
    path("logout/", auth_views.LogoutView.as_view(), name="logout"),
    path("profile/", accounts_views.profile, name="profile"),
    path("manage/", include("manage.urls")),
    path("", include("portal.urls")),
]

if settings.SERVE_MEDIA:
    urlpatterns += [
        re_path(r"^media/(?P<path>.*)$", serve, {"document_root": settings.MEDIA_ROOT}),
    ]
