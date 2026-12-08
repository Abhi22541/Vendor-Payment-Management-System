from django.conf import settings
from django.db import models


class NotificationEvent(models.TextChoices):
    SUBMITTED = "SUBMITTED", "Payment request submitted"
    APPROVED = "APPROVED", "Payment request approved"
    REJECTED = "REJECTED", "Payment request rejected"
    PROCESSING = "PROCESSING", "Payment processing started"
    PAID = "PAID", "Payment completed"
    CANCELLED = "CANCELLED", "Payment request cancelled"


class Notification(models.Model):
    """In-app notification shown to a user."""

    recipient = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name="notifications")
    event = models.CharField(max_length=20, choices=NotificationEvent.choices)
    title = models.CharField(max_length=200)
    message = models.TextField()
    payment_request = models.ForeignKey(
        "payments.PaymentRequest", on_delete=models.SET_NULL, null=True, blank=True, related_name="notifications"
    )
    is_read = models.BooleanField(default=False, db_index=True)
    read_at = models.DateTimeField(null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True, db_index=True)

    class Meta:
        ordering = ["-created_at", "-id"]
        indexes = [models.Index(fields=["recipient", "is_read"])]

    def __str__(self):
        return f"{self.recipient}: {self.title}"


class DeviceToken(models.Model):
    """FCM registration token of a user's phone / browser."""

    class Platform(models.TextChoices):
        ANDROID = "ANDROID", "Android"
        IOS = "IOS", "iOS"
        WEB = "WEB", "Web"

    user = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name="devices")
    token = models.CharField(max_length=512, unique=True)
    platform = models.CharField(max_length=10, choices=Platform.choices, default=Platform.ANDROID)
    device_name = models.CharField(max_length=100, blank=True)
    is_active = models.BooleanField(default=True, db_index=True)
    last_seen_at = models.DateTimeField(auto_now=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["-last_seen_at"]

    def __str__(self):
        return f"{self.user} {self.platform} {self.token[:12]}..."


class Delivery(models.Model):
    """One email or push message, with its delivery status and retry state."""

    class Channel(models.TextChoices):
        EMAIL = "EMAIL", "Email"
        PUSH = "PUSH", "Push (FCM)"

    class Status(models.TextChoices):
        PENDING = "PENDING", "Pending"
        SENT = "SENT", "Sent"
        RETRYING = "RETRYING", "Retrying"
        FAILED = "FAILED", "Failed"

    notification = models.ForeignKey(
        Notification, on_delete=models.SET_NULL, null=True, blank=True, related_name="deliveries"
    )
    channel = models.CharField(max_length=5, choices=Channel.choices, default=Channel.EMAIL, db_index=True)
    # email address for EMAIL, FCM token for PUSH
    recipient = models.CharField(max_length=512)
    device = models.ForeignKey(DeviceToken, on_delete=models.SET_NULL, null=True, blank=True, related_name="+")
    title = models.CharField(max_length=255)
    body = models.TextField()
    data = models.JSONField(default=dict, blank=True)
    status = models.CharField(max_length=10, choices=Status.choices, default=Status.PENDING, db_index=True)
    attempts = models.PositiveSmallIntegerField(default=0)
    max_attempts = models.PositiveSmallIntegerField(default=5)
    last_error = models.TextField(blank=True)
    provider_message_id = models.CharField(max_length=255, blank=True)
    next_retry_at = models.DateTimeField(null=True, blank=True, db_index=True)
    sent_at = models.DateTimeField(null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["-created_at", "-id"]
        verbose_name_plural = "deliveries"

    def __str__(self):
        return f"{self.channel} {self.recipient[:40]} [{self.status}] {self.title}"
