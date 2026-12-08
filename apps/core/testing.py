"""Shared test fixtures."""

import tempfile
from datetime import timedelta

from django.core.cache import cache
from django.test import TestCase, override_settings
from django.utils import timezone
from rest_framework.test import APIClient

from apps.accounts.models import Role, User
from apps.accounts.tokens import issue_tokens
from apps.vendors.models import Vendor

PASSWORD = "Str0ng!Passw0rd"

TEST_SETTINGS = dict(
    EMAIL_BACKEND="django.core.mail.backends.locmem.EmailBackend",
    OTP_RESEND_COOLDOWN_SECONDS=0,
    FCM_CREDENTIALS_FILE="",  # never call real Firebase from tests
    MEDIA_ROOT=tempfile.mkdtemp(prefix="vendorpay-test-media-"),
)


@override_settings(**TEST_SETTINGS)
class APITestBase(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.admin = cls.make_user("admin@test.com", "ADMIN")
        cls.employee = cls.make_user("emp@test.com", "EMPLOYEE")
        cls.employee2 = cls.make_user("emp2@test.com", "EMPLOYEE")
        cls.manager = cls.make_user("mgr@test.com", "MANAGER")
        cls.manager2 = cls.make_user("mgr2@test.com", "MANAGER")
        cls.finance = cls.make_user("fin@test.com", "FINANCE")
        cls.vendor = Vendor.objects.create(name="Acme", email="acme@example.com", created_by=cls.admin)
        cls.inactive_vendor = Vendor.objects.create(name="Gone Ltd", email="gone@example.com", is_active=False)

    @staticmethod
    def make_user(email, role_code, **extra):
        return User.objects.create_user(
            email=email,
            password=PASSWORD,
            first_name=email.split("@")[0],
            role=Role.objects.get(code=role_code),
            is_email_verified=True,
            **extra,
        )

    def setUp(self):
        cache.clear()  # reset rate-limit counters between tests

    def client_for(self, user) -> APIClient:
        client = APIClient()
        client.credentials(HTTP_AUTHORIZATION=f"Bearer {issue_tokens(user)['access']}")
        return client

    def payload(self, **overrides):
        data = {
            "vendor": self.vendor.pk,
            "invoice_number": "INV-001",
            "invoice_date": str(timezone.localdate() - timedelta(days=3)),
            "invoice_amount": "1000.00",
            "amount": "1000.00",
            "payment_method": "BANK_TRANSFER",
            "description": "Office chairs",
        }
        data.update(overrides)
        return data

    def create_request(self, user=None, **overrides):
        resp = self.client_for(user or self.employee).post("/api/payment-requests/", self.payload(**overrides))
        assert resp.status_code == 201, resp.data
        return resp.data

    def act(self, user, pr_id, action, **data):
        # Run on_commit hooks (notifications) as a real request would.
        with self.captureOnCommitCallbacks(execute=True):
            return self.client_for(user).post(f"/api/payment-requests/{pr_id}/{action}/", data)

    def pending_request(self, **overrides):
        pr = self.create_request(**overrides)
        resp = self.act(self.employee, pr["id"], "submit")
        assert resp.status_code == 200, resp.data
        return resp.data
