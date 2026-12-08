from django.contrib import admin
from django.contrib.auth.admin import UserAdmin as BaseUserAdmin

from .models import AppPermission, EmailOTP, LoginHistory, Module, Role, User


@admin.register(User)
class UserAdmin(BaseUserAdmin):
    ordering = ("email",)
    list_display = ("email", "first_name", "last_name", "role", "is_active", "is_email_verified", "last_login")
    list_filter = ("role", "is_active", "is_email_verified", "is_staff")
    search_fields = ("email", "first_name", "last_name")
    filter_horizontal = ("extra_permissions", "groups", "user_permissions")
    fieldsets = BaseUserAdmin.fieldsets + (
        (
            "Vendor payments",
            {
                "fields": (
                    "role",
                    "extra_permissions",
                    "phone",
                    "department",
                    "is_email_verified",
                    "failed_login_attempts",
                    "locked_until",
                    "token_version",
                )
            },
        ),
    )
    add_fieldsets = ((None, {"classes": ("wide",), "fields": ("email", "username", "role", "password1", "password2")}),)


@admin.register(Role)
class RoleAdmin(admin.ModelAdmin):
    list_display = ("name", "code", "is_system")
    filter_horizontal = ("permissions",)


class AppPermissionInline(admin.TabularInline):
    model = AppPermission
    extra = 0
    readonly_fields = ("code",)


@admin.register(Module)
class ModuleAdmin(admin.ModelAdmin):
    list_display = ("code", "name")
    inlines = [AppPermissionInline]


@admin.register(LoginHistory)
class LoginHistoryAdmin(admin.ModelAdmin):
    list_display = ("created_at", "email", "status", "reason", "ip_address")
    list_filter = ("status",)
    search_fields = ("email",)


@admin.register(EmailOTP)
class EmailOTPAdmin(admin.ModelAdmin):
    list_display = ("user", "purpose", "created_at", "expires_at", "attempts", "is_used")
    exclude = ("code_hash",)
