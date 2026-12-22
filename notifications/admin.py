from django.contrib import admin

from .models import Notification


@admin.register(Notification)
class NotificationAdmin(admin.ModelAdmin):
    list_display = (
        "user", "kind", "title", "created_at", "read_at", "email_sent_at", "max_sent_at",
    )
    list_filter = ("kind", "read_at")
    search_fields = ("user__username", "title", "message")
    raw_id_fields = ("user",)
    readonly_fields = ("created_at", "email_sent_at", "max_sent_at")
    date_hierarchy = "created_at"
