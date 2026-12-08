from django.contrib import admin

from .models import Vendor


@admin.register(Vendor)
class VendorAdmin(admin.ModelAdmin):
    list_display = ("code", "name", "email", "phone", "city", "is_active", "created_at")
    list_filter = ("is_active", "state", "country")
    search_fields = ("code", "name", "email", "tax_id", "pan")
    readonly_fields = ("code", "created_at", "updated_at")
