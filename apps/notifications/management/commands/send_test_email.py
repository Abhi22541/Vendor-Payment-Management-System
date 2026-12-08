from django.conf import settings
from django.core.mail import send_mail
from django.core.management.base import BaseCommand, CommandError


class Command(BaseCommand):
    help = "Send a test email with the current EMAIL_* settings, to check SMTP works."

    def add_arguments(self, parser):
        parser.add_argument("--to", required=True, help="Address to send the test email to")

    def handle(self, *args, **opts):
        self.stdout.write(
            f"Backend: {settings.EMAIL_BACKEND}\n"
            f"Server:  {settings.EMAIL_HOST}:{settings.EMAIL_PORT} "
            f"(TLS={settings.EMAIL_USE_TLS}, SSL={settings.EMAIL_USE_SSL})\n"
            f"User:    {settings.EMAIL_HOST_USER or '-'}\n"
            f"From:    {settings.DEFAULT_FROM_EMAIL}"
        )
        if "console" in settings.EMAIL_BACKEND:
            self.stdout.write(self.style.WARNING("Console backend: the email is only printed below, not sent."))
        try:
            send_mail(
                "Vendor Payments - test email",
                "If you can read this, email delivery is configured correctly.",
                settings.DEFAULT_FROM_EMAIL,
                [opts["to"]],
                fail_silently=False,
            )
        except Exception as exc:
            raise CommandError(f"Sending failed: {type(exc).__name__}: {exc}")
        self.stdout.write(self.style.SUCCESS(f"Sent to {opts['to']}"))
