"""
In-app, email and push (FCM) notifications.

Each notification gets one Delivery per channel (an email, plus one push per
registered device). They're sent right after the transaction commits; failures
are retried with exponential backoff by `manage.py process_notifications`.
Expired FCM tokens are deactivated instead of retried.
"""

import logging
from collections import defaultdict
from datetime import timedelta

from django.conf import settings
from django.contrib.auth import get_user_model
from django.core.mail import send_mail
from django.db import transaction
from django.db.models import Q
from django.utils import timezone

from . import push
from .models import Delivery, DeviceToken, Notification, NotificationEvent

logger = logging.getLogger(__name__)
User = get_user_model()


# Reserved by RFC 2606 / 6761: mail to these can never be delivered (demo/test accounts).
UNDELIVERABLE_TLDS = (".local", ".test", ".example", ".invalid", ".localhost")


def is_deliverable_email(address: str) -> bool:
    return bool(address) and not address.lower().endswith(UNDELIVERABLE_TLDS)


def users_with_permission(code: str):
    return (
        User.objects.filter(is_active=True)
        .filter(Q(role__permissions__code=code) | Q(extra_permissions__code=code))
        .distinct()
    )


def _money(pr) -> str:
    return f"{pr.currency} {pr.amount:,.2f}"


def _build_messages(event: str, pr, actor) -> list[tuple[object, str, str]]:
    """Return ``[(recipient, title, message), ...]`` for an event."""
    creator = pr.created_by
    summary = (
        f"Reference: {pr.reference_no}\nVendor: {pr.vendor.name}\nInvoice: {pr.invoice_number}\n"
        f"Amount: {_money(pr)}\nMethod: {pr.get_payment_method_display()}"
    )
    actor_name = actor.get_full_name() or actor.email
    out = []

    if event == NotificationEvent.SUBMITTED:
        for approver in users_with_permission("approvals.approve").exclude(pk=creator.pk):
            out.append(
                (
                    approver,
                    f"Approval required: {pr.reference_no}",
                    f"{actor_name} submitted a payment request for your approval.\n\n{summary}",
                )
            )
        out.append(
            (creator, f"Submitted: {pr.reference_no}", f"Your payment request was submitted for approval.\n\n{summary}")
        )

    elif event == NotificationEvent.APPROVED:
        out.append(
            (
                creator,
                f"Approved: {pr.reference_no}",
                f"Your payment request was approved by {actor_name}.\n\n{summary}",
            )
        )
        for finance in users_with_permission("payments.process").exclude(pk=creator.pk):
            out.append(
                (
                    finance,
                    f"Ready for payment: {pr.reference_no}",
                    f"A payment request was approved by {actor_name} and is ready to be processed.\n\n{summary}",
                )
            )

    elif event == NotificationEvent.REJECTED:
        out.append(
            (
                creator,
                f"Rejected: {pr.reference_no}",
                f"Your payment request was rejected by {actor_name}.\n\nReason: {pr.rejection_reason}\n\n{summary}",
            )
        )

    elif event == NotificationEvent.PROCESSING:
        out.append(
            (creator, f"Processing: {pr.reference_no}", f"Finance has started processing your payment.\n\n{summary}")
        )

    elif event == NotificationEvent.PAID:
        recipients = {creator}
        if pr.reviewed_by_id:
            recipients.add(pr.reviewed_by)
        for user in recipients:
            out.append(
                (
                    user,
                    f"Paid: {pr.reference_no}",
                    f"The payment has been completed.\nTransaction reference: {pr.transaction_reference}\n"
                    f"Payment date: {pr.payment_date}\n\n{summary}",
                )
            )
    # CANCELLED: the maker cancels their own draft, nobody else needs to know.
    return out


def notify_payment_event(event: str, payment_request_id: int, actor_id: int) -> list[Notification]:
    from apps.payments.models import PaymentRequest

    pr = PaymentRequest.objects.select_related("vendor", "created_by", "reviewed_by").get(pk=payment_request_id)
    actor = User.objects.get(pk=actor_id)
    messages = _build_messages(event, pr, actor)

    devices_by_user = defaultdict(list)
    if push.is_enabled():
        for device in DeviceToken.objects.filter(user__in=[r for r, _, _ in messages], is_active=True):
            devices_by_user[device.user_id].append(device)

    created, deliveries = [], []
    with transaction.atomic():
        for recipient, title, message in messages:
            notification = Notification.objects.create(
                recipient=recipient, event=event, title=title, message=message, payment_request=pr
            )
            created.append(notification)
            common = {"notification": notification, "max_attempts": settings.NOTIFICATION_MAX_RETRIES}
            if is_deliverable_email(recipient.email):
                body = f"Hello {recipient.first_name or recipient.email},\n\n{message}\n\n- Vendor Payment System"
                deliveries.append(
                    Delivery(
                        channel=Delivery.Channel.EMAIL,
                        recipient=recipient.email,
                        title=f"[Vendor Payments] {title}",
                        body=body,
                        **common,
                    )
                )
            data = {
                "event": event,
                "notification_id": notification.pk,
                "payment_request_id": pr.pk,
                "reference_no": pr.reference_no,
            }
            for device in devices_by_user[recipient.pk]:
                deliveries.append(
                    Delivery(
                        channel=Delivery.Channel.PUSH,
                        recipient=device.token,
                        device=device,
                        title=title,
                        body=message.split("\n\n")[0],
                        data=data,
                        **common,
                    )
                )
        for delivery in deliveries:  # not bulk_create: MySQL wouldn't return the PKs
            delivery.save()
    for delivery in deliveries:
        deliver(delivery)
    return created


def _backoff(attempts: int) -> timedelta:
    return timedelta(seconds=settings.NOTIFICATION_RETRY_BASE_SECONDS * (2 ** max(attempts - 1, 0)))


def _send(delivery: Delivery) -> str:
    if delivery.channel == Delivery.Channel.PUSH:
        if delivery.device_id and not delivery.device.is_active:
            raise push.InvalidDeviceToken("Device was unregistered.")
        return push.send_push(delivery.recipient, delivery.title, delivery.body, delivery.data)
    send_mail(delivery.title, delivery.body, settings.DEFAULT_FROM_EMAIL, [delivery.recipient], fail_silently=False)
    return ""


def deliver(delivery: Delivery) -> bool:
    """Try to send one delivery and record the outcome. Never raises."""
    if delivery.status == Delivery.Status.SENT:
        return True
    delivery.attempts += 1
    try:
        delivery.provider_message_id = _send(delivery) or ""
    except Exception as exc:
        logger.warning("%s delivery %s failed (attempt %s): %s", delivery.channel, delivery.pk, delivery.attempts, exc)
        delivery.last_error = f"{type(exc).__name__}: {exc}"[:2000]
        permanent = isinstance(exc, (push.InvalidDeviceToken, push.PushNotConfigured))
        if isinstance(exc, push.InvalidDeviceToken) and delivery.device_id:
            DeviceToken.objects.filter(pk=delivery.device_id).update(is_active=False)
        if permanent or delivery.attempts >= delivery.max_attempts:
            delivery.status = Delivery.Status.FAILED
            delivery.next_retry_at = None
        else:
            delivery.status = Delivery.Status.RETRYING
            delivery.next_retry_at = timezone.now() + _backoff(delivery.attempts)
        delivery.save(update_fields=["attempts", "last_error", "status", "next_retry_at", "updated_at"])
        return False
    delivery.status = Delivery.Status.SENT
    delivery.sent_at = timezone.now()
    delivery.next_retry_at = None
    delivery.save(update_fields=["attempts", "status", "sent_at", "next_retry_at", "provider_message_id", "updated_at"])
    return True


def process_due_deliveries(limit: int = 100) -> dict:
    """Send pending deliveries and retries whose backoff has passed."""
    now = timezone.now()
    due = (
        Delivery.objects.select_related("device")
        .filter(Q(status=Delivery.Status.PENDING) | Q(status=Delivery.Status.RETRYING, next_retry_at__lte=now))
        .order_by("next_retry_at", "id")[:limit]
    )
    stats = {"processed": 0, "sent": 0, "failed": 0}
    for delivery in due:
        stats["processed"] += 1
        stats["sent" if deliver(delivery) else "failed"] += 1
    return stats


def manual_retry(delivery: Delivery) -> bool:
    """Admin retry: allows one more attempt even if retries were used up."""
    if delivery.status == Delivery.Status.SENT:
        return True
    if delivery.attempts >= delivery.max_attempts:
        delivery.max_attempts = delivery.attempts + 1
    return deliver(delivery)
