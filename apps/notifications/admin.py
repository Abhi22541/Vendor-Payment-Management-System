from django.contrib import admin, messages

from . import services
from .models import Delivery, DeviceToken, Notification


@admin.register(Notification)
class NotificationAdmin(admin.ModelAdmin):
    list_display = ("created_at", "recipient", "event", "title", "is_read")
    list_filter = ("event", "is_read")
    search_fields = ("recipient__email", "title")


@admin.register(DeviceToken)
class DeviceTokenAdmin(admin.ModelAdmin):
    list_display = ("user", "platform", "device_name", "is_active", "last_seen_at")
    list_filter = ("platform", "is_active")
    search_fields = ("user__email", "device_name")


@admin.register(Delivery)
class DeliveryAdmin(admin.ModelAdmin):
    list_display = (
        "created_at",
        "channel",
        "recipient_short",
        "title",
        "status",
        "attempts",
        "next_retry_at",
        "sent_at",
    )
    list_filter = ("channel", "status")
    search_fields = ("recipient", "title")
    actions = ["retry_selected"]

    @admin.display(description="Recipient")
    def recipient_short(self, obj):
        return obj.recipient if obj.channel == Delivery.Channel.EMAIL else f"{obj.recipient[:20]}..."

    @admin.action(description="Retry selected deliveries now")
    def retry_selected(self, request, queryset):
        sent = sum(services.manual_retry(d) for d in queryset)
        messages.info(request, f"{sent} of {queryset.count()} deliveries sent.")
