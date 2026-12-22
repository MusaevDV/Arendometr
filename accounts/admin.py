from django.contrib import admin
from django.contrib.auth.admin import UserAdmin as BaseUserAdmin

from .models import OwnerMembership, User


@admin.register(User)
class UserAdmin(BaseUserAdmin):
    list_display = ("username", "display_name", "role", "phone", "email", "is_active")
    list_filter = ("role", "is_active", "is_staff")
    search_fields = (
        "username", "last_name", "first_name", "patronymic", "email", "phone",
    )
    fieldsets = BaseUserAdmin.fieldsets + (
        ("Профиль", {"fields": ("role", "phone", "patronymic")}),
    )
    add_fieldsets = BaseUserAdmin.add_fieldsets + (
        (
            "Профиль",
            {"fields": ("role", "phone", "last_name", "first_name", "patronymic", "email")},
        ),
    )


@admin.register(OwnerMembership)
class OwnerMembershipAdmin(admin.ModelAdmin):
    list_display = ("user", "owner", "role", "created_at")
    list_filter = ("owner", "role")
    search_fields = ("user__username", "user__email", "owner__name")
    filter_horizontal = ("buildings",)
    raw_id_fields = ("owner", "user")
