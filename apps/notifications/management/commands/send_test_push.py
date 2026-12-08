from django.core.management.base import BaseCommand, CommandError

from apps.notifications import push
from apps.notifications.models import Delivery, DeviceToken
from apps.notifications.services import deliver


class Command(BaseCommand):
    help = "Send a test FCM push to a user's registered devices, or to a raw token."

    def add_arguments(self, parser):
        target = parser.add_mutually_exclusive_group(required=True)
        target.add_argument("--email", help="Send to every active device of this user")
        target.add_argument("--token", help="Send to this FCM registration token")
        parser.add_argument("--title", default="Test notification")
        parser.add_argument("--body", default="Push notifications are working.")

    def handle(self, *args, **opts):
        if not push.is_enabled():
            raise CommandError("FCM_CREDENTIALS_FILE is not set in .env.")
        if opts["token"]:
            try:
                message_id = push.send_push(opts["token"], opts["title"], opts["body"], {"event": "TEST"})
            except Exception as exc:
                raise CommandError(f"{type(exc).__name__}: {exc}")
            self.stdout.write(self.style.SUCCESS(f"Sent, message id {message_id}"))
            return

        devices = DeviceToken.objects.filter(user__email__iexact=opts["email"], is_active=True)
        if not devices:
            raise CommandError(f"No active devices registered for {opts['email']}.")
        for device in devices:
            delivery = Delivery.objects.create(
                channel=Delivery.Channel.PUSH,
                recipient=device.token,
                device=device,
                max_attempts=1,
                title=opts["title"],
                body=opts["body"],
                data={"event": "TEST"},
            )
            ok = deliver(delivery)
            label = f"{device.platform} {device.device_name or device.token[:16]}"
            if ok:
                self.stdout.write(self.style.SUCCESS(f"{label}: sent ({delivery.provider_message_id})"))
            else:
                self.stdout.write(self.style.ERROR(f"{label}: {delivery.last_error}"))
