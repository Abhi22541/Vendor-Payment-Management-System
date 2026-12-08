from rest_framework import serializers

from .models import Delivery, DeviceToken, Notification


class NotificationSerializer(serializers.ModelSerializer):
    payment_reference = serializers.CharField(source="payment_request.reference_no", read_only=True, default=None)

    class Meta:
        model = Notification
        fields = [
            "id",
            "event",
            "title",
            "message",
            "payment_request",
            "payment_reference",
            "is_read",
            "read_at",
            "created_at",
        ]
        read_only_fields = fields


class DeliverySerializer(serializers.ModelSerializer):
    class Meta:
        model = Delivery
        fields = [
            "id",
            "notification",
            "channel",
            "recipient",
            "title",
            "status",
            "attempts",
            "max_attempts",
            "last_error",
            "provider_message_id",
            "next_retry_at",
            "sent_at",
            "created_at",
            "updated_at",
        ]
        read_only_fields = fields


class DeviceTokenSerializer(serializers.ModelSerializer):
    class Meta:
        model = DeviceToken
        fields = ["id", "token", "platform", "device_name", "is_active", "last_seen_at", "created_at"]
        read_only_fields = ["is_active", "last_seen_at", "created_at"]
        extra_kwargs = {"token": {"validators": []}}  # re-registering an existing token is an upsert


class TestPushSerializer(serializers.Serializer):
    title = serializers.CharField(max_length=100, default="Test notification")
    body = serializers.CharField(max_length=500, default="Push notifications are working.")
