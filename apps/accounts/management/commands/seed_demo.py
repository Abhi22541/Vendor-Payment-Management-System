from datetime import timedelta
from decimal import Decimal

from django.core.management.base import BaseCommand
from django.db import transaction
from django.test import override_settings
from django.utils import timezone

from apps.accounts.models import Role, User
from apps.accounts.signals import sync_permission_catalog
from apps.payments import workflow
from apps.payments.models import PaymentMethod, PaymentRequest
from apps.vendors.models import Vendor

DEMO_PASSWORD = "Demo@12345"
USERS = [
    ("admin@vendorpay.local", "Asha", "Admin", "ADMIN", "IT", True),
    ("employee@vendorpay.local", "Ravi", "Employee", "EMPLOYEE", "Operations", False),
    ("employee2@vendorpay.local", "Neha", "Employee", "EMPLOYEE", "Marketing", False),
    ("manager@vendorpay.local", "Meera", "Manager", "MANAGER", "Operations", False),
    ("finance@vendorpay.local", "Farhan", "Finance", "FINANCE", "Finance", False),
]
VENDORS = [
    ("Acme Office Supplies", "acme@example.com", "Mumbai", "Maharashtra", "27AAACA1234A1Z5", True),
    ("BlueCloud Hosting", "billing@bluecloud.example.com", "Bengaluru", "Karnataka", "29AABCB5678B1Z2", True),
    ("Sunrise Logistics", "accounts@sunrise.example.com", "Pune", "Maharashtra", "27AADCS9012C1Z8", True),
    ("Old Print House", "hello@oldprint.example.com", "Delhi", "Delhi", "07AAECO3456D1Z1", False),
]


class Command(BaseCommand):
    help = f"Create demo users (password: {DEMO_PASSWORD}), vendors and payment requests in every status."

    def handle(self, *args, **options):
        # Sample data still creates in-app notifications, but nothing is emailed or pushed.
        with override_settings(EMAIL_BACKEND="django.core.mail.backends.locmem.EmailBackend", FCM_CREDENTIALS_FILE=""):
            with transaction.atomic():
                self._seed()

    def _seed(self):
        sync_permission_catalog()
        users = {}
        for email, first, last, role_code, dept, superuser in USERS:
            user = User.objects.filter(email=email).first()
            if user is None:
                factory = User.objects.create_superuser if superuser else User.objects.create_user
                user = factory(
                    email=email,
                    password=DEMO_PASSWORD,
                    first_name=first,
                    last_name=last,
                    department=dept,
                    role=Role.objects.get(code=role_code),
                    is_email_verified=True,
                )
            users[role_code if role_code not in users else f"{role_code}2"] = user

        vendors = []
        for name, email, city, state, gst, active in VENDORS:
            vendor, _ = Vendor.objects.get_or_create(
                name=name,
                defaults=dict(
                    email=email,
                    city=city,
                    state=state,
                    tax_id=gst,
                    contact_person="Accounts Team",
                    bank_name="HDFC Bank",
                    bank_account_name=name,
                    bank_account_number="50100012345678",
                    ifsc_code="HDFC0000123",
                    created_by=users["FINANCE"],
                    is_active=True,
                ),
            )
            vendors.append((vendor, active))

        if PaymentRequest.objects.exists():
            self.stdout.write(self.style.WARNING("Payment requests already exist - skipping sample requests."))
        else:
            self._seed_requests(users, [v for v, _ in vendors])

        for vendor, active in vendors:
            if not active and vendor.is_active:
                vendor.is_active = False
                vendor.deactivated_at = timezone.now()
                vendor.deactivation_reason = "Contract ended"
                vendor.save()

        self.stdout.write(self.style.SUCCESS("Demo data ready. Users (password %s):" % DEMO_PASSWORD))
        for email, *_rest in USERS:
            self.stdout.write(f"  - {email} ({_rest[2]})")

    def _seed_requests(self, users, vendors):
        emp, emp2, mgr, fin = users["EMPLOYEE"], users["EMPLOYEE2"], users["MANAGER"], users["FINANCE"]
        today = timezone.localdate()
        n = 0

        def make(maker, vendor, amount, method=PaymentMethod.BANK_TRANSFER, days_ago=5):
            nonlocal n
            n += 1
            return workflow.create_request(
                maker,
                {
                    "vendor": vendor,
                    "invoice_number": f"INV-{today:%y%m}-{n:03d}",
                    "invoice_date": today - timedelta(days=days_ago),
                    "invoice_amount": Decimal(amount),
                    "amount": Decimal(amount),
                    "currency": "INR",
                    "payment_method": method,
                    "due_date": today + timedelta(days=30 - days_ago),
                    "description": f"Demo request #{n}",
                },
            )

        make(emp, vendors[0], "12500.00")  # DRAFT
        pr = make(emp, vendors[1], "48000.00", PaymentMethod.UPI)  # PENDING
        workflow.transition(pr.pk, "submit", emp)
        pr = make(emp2, vendors[2], "23250.50")  # APPROVED
        workflow.transition(pr.pk, "submit", emp2)
        workflow.transition(pr.pk, "approve", mgr, remarks="Within budget")
        pr = make(emp, vendors[0], "8900.00", PaymentMethod.CHEQUE)  # REJECTED
        workflow.transition(pr.pk, "submit", emp)
        workflow.transition(pr.pk, "reject", mgr, remarks="Invoice copy missing GST details")
        pr = make(emp2, vendors[1], "150000.00", PaymentMethod.WIRE)  # PROCESSING
        workflow.transition(pr.pk, "submit", emp2)
        workflow.transition(pr.pk, "approve", mgr)
        workflow.transition(pr.pk, "process", fin)
        pr = make(emp, vendors[2], "67000.00", days_ago=20)  # PAID
        workflow.transition(pr.pk, "submit", emp)
        workflow.transition(pr.pk, "approve", mgr)
        workflow.transition(pr.pk, "process", fin)
        workflow.transition(pr.pk, "mark_paid", fin, extra={"transaction_reference": "UTR0001234567"})
        pr = make(emp, vendors[3], "5000.00")  # CANCELLED
        workflow.transition(pr.pk, "cancel", emp, remarks="Raised by mistake")
