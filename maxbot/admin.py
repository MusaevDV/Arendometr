from django.contrib import admin

from .models import MaxAccount, MaxLinkToken, MaxState


@admin.register(MaxAccount)
class MaxAccountAdmin(admin.ModelAdmin):
    list_display = ("max_user_id", "user", "linked_at", "last_seen_at")
    list_select_related = ("user",)
    search_fields = ("max_user_id", "user__username")
    autocomplete_fields = ("user",)


@admin.register(MaxLinkToken)
class MaxLinkTokenAdmin(admin.ModelAdmin):
    list_display = ("token", "kind", "tenant", "user", "created_at", "expires_at", "used_at")
    list_filter = ("kind", "used_at")
    search_fields = ("token", "tenant__name", "user__username")
    readonly_fields = ("token", "created_at", "used_at", "used_by")


@admin.register(MaxState)
class MaxStateAdmin(admin.ModelAdmin):
    list_display = ("max_user_id", "state", "updated_at")
