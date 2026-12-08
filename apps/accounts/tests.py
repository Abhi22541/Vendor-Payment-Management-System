import re
from datetime import timedelta

from django.core import mail
from django.core.cache import cache
from django.test import override_settings
from django.utils import timezone
from rest_framework.test import APIClient

from apps.accounts.models import AppPermission, EmailOTP, LoginHistory, Role, User
from apps.audit.models import AuditLog
from apps.core.testing import PASSWORD, APITestBase


def otp_from_mail() -> str:
    return re.search(r"code is: (\d{6})", mail.outbox[-1].body).group(1)


class RegistrationAndOTPTests(APITestBase):
    def register(self, email="new@test.com"):
        return APIClient().post(
            "/api/auth/register/",
            {
                "email": email,
                "first_name": "New",
                "last_name": "User",
                "password": PASSWORD,
                "confirm_password": PASSWORD,
            },
        )

    def test_register_sends_otp_and_blocks_login_until_verified(self):
        resp = self.register()
        self.assertEqual(resp.status_code, 201, resp.data)
        user = User.objects.get(email="new@test.com")
        self.assertFalse(user.is_email_verified)
        self.assertEqual(user.role.code, "EMPLOYEE")
        self.assertEqual(len(mail.outbox), 1)
        # OTP is stored hashed, never in plain text
        code = otp_from_mail()
        self.assertNotIn(code, EmailOTP.objects.get(user=user).code_hash)

        login = APIClient().post("/api/auth/login/", {"email": "new@test.com", "password": PASSWORD})
        self.assertEqual(login.status_code, 403)

        verify = APIClient().post("/api/auth/verify-email/", {"email": "new@test.com", "otp": code})
        self.assertEqual(verify.status_code, 200, verify.data)
        login = APIClient().post("/api/auth/login/", {"email": "new@test.com", "password": PASSWORD})
        self.assertEqual(login.status_code, 200)
        self.assertIn("access", login.data)
        self.assertIn("payments.create", login.data["user"]["permissions"])

    def test_wrong_and_expired_otp(self):
        self.register()
        user = User.objects.get(email="new@test.com")
        bad = APIClient().post("/api/auth/verify-email/", {"email": user.email, "otp": "000000"})
        self.assertEqual(bad.status_code, 400)
        self.assertEqual(EmailOTP.objects.get(user=user).attempts, 1)

        EmailOTP.objects.filter(user=user).update(expires_at=timezone.now() - timedelta(seconds=1))
        expired = APIClient().post("/api/auth/verify-email/", {"email": user.email, "otp": otp_from_mail()})
        self.assertEqual(expired.status_code, 400)

    def test_otp_locked_after_max_attempts(self):
        self.register()
        code = otp_from_mail()
        for _ in range(5):
            APIClient().post("/api/auth/verify-email/", {"email": "new@test.com", "otp": "999999"})
        cache.clear()  # lift the per-IP rate limit so we test the per-OTP attempt cap
        resp = APIClient().post("/api/auth/verify-email/", {"email": "new@test.com", "otp": code})
        self.assertEqual(resp.status_code, 400)

    def test_resend_invalidates_previous_otp(self):
        self.register()
        first = otp_from_mail()
        APIClient().post("/api/auth/resend-otp/", {"email": "new@test.com"})
        second = otp_from_mail()
        if first != second:
            self.assertEqual(
                APIClient().post("/api/auth/verify-email/", {"email": "new@test.com", "otp": first}).status_code, 400
            )
        self.assertEqual(
            APIClient().post("/api/auth/verify-email/", {"email": "new@test.com", "otp": second}).status_code, 200
        )

    def test_duplicate_email_and_weak_password_rejected(self):
        self.register()
        self.assertEqual(self.register().status_code, 400)
        resp = APIClient().post(
            "/api/auth/register/",
            {
                "email": "weak@test.com",
                "first_name": "W",
                "password": "12345678",
                "confirm_password": "12345678",
            },
        )
        self.assertEqual(resp.status_code, 400)


class LoginAndSessionTests(APITestBase):
    def login(self, email="emp@test.com", password=PASSWORD):
        return APIClient().post("/api/auth/login/", {"email": email, "password": password})

    def test_login_success_records_history(self):
        resp = self.login()
        self.assertEqual(resp.status_code, 200)
        self.assertTrue(LoginHistory.objects.filter(user=self.employee, status="SUCCESS").exists())
        self.assertTrue(AuditLog.objects.filter(actor=self.employee, action="LOGIN").exists())

    def test_invalid_credentials_generic_message(self):
        unknown = self.login(email="nobody@test.com")
        wrong = self.login(password="wrong-password")
        self.assertEqual(unknown.status_code, 401)
        self.assertEqual(wrong.status_code, 401)
        self.assertEqual(unknown.data["error"]["message"], wrong.data["error"]["message"])

    @override_settings(MAX_FAILED_LOGIN_ATTEMPTS=3)
    def test_account_lockout(self):
        for _ in range(3):
            self.login(password="wrong-password")
        self.employee.refresh_from_db()
        self.assertTrue(self.employee.is_locked)
        resp = self.login()  # even the right password is refused while locked
        self.assertEqual(resp.status_code, 401)
        self.assertEqual(resp.data["error"]["code"], "account_locked")

    def test_refresh_rotation_and_logout_blacklists(self):
        tokens = self.login().data
        refreshed = APIClient().post("/api/auth/token/refresh/", {"refresh": tokens["refresh"]})
        self.assertEqual(refreshed.status_code, 200)
        # rotated: old refresh token is blacklisted
        self.assertEqual(APIClient().post("/api/auth/token/refresh/", {"refresh": tokens["refresh"]}).status_code, 401)

        client = APIClient()
        client.credentials(HTTP_AUTHORIZATION=f"Bearer {refreshed.data['access']}")
        self.assertEqual(client.post("/api/auth/logout/", {"refresh": refreshed.data["refresh"]}).status_code, 200)
        self.assertEqual(
            APIClient().post("/api/auth/token/refresh/", {"refresh": refreshed.data["refresh"]}).status_code, 401
        )

    def test_logout_all_revokes_access_tokens(self):
        tokens = self.login().data
        client = APIClient()
        client.credentials(HTTP_AUTHORIZATION=f"Bearer {tokens['access']}")
        self.assertEqual(client.get("/api/auth/me/").status_code, 200)
        self.assertEqual(client.post("/api/auth/logout-all/").status_code, 200)
        self.assertEqual(client.get("/api/auth/me/").status_code, 401)
        self.assertEqual(APIClient().post("/api/auth/token/refresh/", {"refresh": tokens["refresh"]}).status_code, 401)

    def test_sessions_list_and_revoke(self):
        self.login()
        tokens = self.login().data
        client = APIClient()
        client.credentials(HTTP_AUTHORIZATION=f"Bearer {tokens['access']}")
        sessions = client.get("/api/auth/sessions/").data["results"]
        self.assertEqual(len(sessions), 2)
        self.assertEqual(client.delete(f"/api/auth/sessions/{sessions[-1]['id']}/").status_code, 204)
        self.assertEqual(len(client.get("/api/auth/sessions/").data["results"]), 1)


class PasswordTests(APITestBase):
    def test_forgot_and_reset_password(self):
        old_access = self.client_for(self.employee)
        resp = APIClient().post("/api/auth/forgot-password/", {"email": "emp@test.com"})
        self.assertEqual(resp.status_code, 200)
        code = otp_from_mail()
        new_pw = "An0ther!Secret"
        resp = APIClient().post(
            "/api/auth/reset-password/",
            {
                "email": "emp@test.com",
                "otp": code,
                "new_password": new_pw,
                "confirm_password": new_pw,
            },
        )
        self.assertEqual(resp.status_code, 200, resp.data)
        self.assertEqual(
            APIClient().post("/api/auth/login/", {"email": "emp@test.com", "password": new_pw}).status_code, 200
        )
        # tokens issued before the reset no longer work
        self.assertEqual(old_access.get("/api/auth/me/").status_code, 401)
        # OTP is single-use
        again = APIClient().post(
            "/api/auth/reset-password/",
            {
                "email": "emp@test.com",
                "otp": code,
                "new_password": "Third!Pass99",
                "confirm_password": "Third!Pass99",
            },
        )
        self.assertEqual(again.status_code, 400)

    def test_forgot_password_does_not_reveal_accounts(self):
        known = APIClient().post("/api/auth/forgot-password/", {"email": "emp@test.com"})
        unknown = APIClient().post("/api/auth/forgot-password/", {"email": "ghost@test.com"})
        self.assertEqual(known.data, unknown.data)
        self.assertEqual(len(mail.outbox), 1)

    def test_change_password(self):
        client = self.client_for(self.employee)
        resp = client.post("/api/auth/change-password/", {"current_password": "bad", "new_password": "N3w!Password"})
        self.assertEqual(resp.status_code, 400)
        resp = client.post("/api/auth/change-password/", {"current_password": PASSWORD, "new_password": "N3w!Password"})
        self.assertEqual(resp.status_code, 200)
        self.assertEqual(client.get("/api/auth/me/").status_code, 401)  # old token revoked
        fresh = APIClient()
        fresh.credentials(HTTP_AUTHORIZATION=f"Bearer {resp.data['access']}")
        self.assertEqual(fresh.get("/api/auth/me/").status_code, 200)


class RBACTests(APITestBase):
    def test_default_role_matrix(self):
        self.assertTrue(self.admin.has_app_perm("roles.update"))
        self.assertTrue(self.employee.has_app_perm("payments.create"))
        self.assertFalse(self.employee.has_app_perm("approvals.approve"))
        self.assertTrue(self.manager.has_app_perm("approvals.approve"))
        self.assertFalse(self.manager.has_app_perm("payments.pay"))
        self.assertTrue(self.finance.has_app_perm("payments.pay"))
        self.assertFalse(self.finance.has_app_perm("approvals.approve"))

    def test_only_admin_manages_users_and_roles(self):
        self.assertEqual(self.client_for(self.manager).get("/api/users/").status_code, 403)
        self.assertEqual(self.client_for(self.employee).get("/api/roles/").status_code, 403)
        self.assertEqual(self.client_for(self.admin).get("/api/users/").status_code, 200)
        self.assertEqual(self.client_for(self.admin).get("/api/permissions/").status_code, 200)

    def test_admin_changes_role_permissions_dynamically(self):
        emp_role = Role.objects.get(code="EMPLOYEE")
        codes = sorted(emp_role.permissions.values_list("code", flat=True)) + ["reports.view"]
        resp = self.client_for(self.admin).put(f"/api/roles/{emp_role.pk}/permissions/", {"permissions": codes})
        self.assertEqual(resp.status_code, 200, resp.data)
        self.assertIn("reports.view", resp.data["permissions"])
        self.assertEqual(self.client_for(self.employee).get("/api/reports/monthly/").status_code, 200)
        self.assertTrue(AuditLog.objects.filter(action="PERMISSION_CHANGE", entity_type="accounts.Role").exists())

    def test_unknown_permission_code_rejected(self):
        role = Role.objects.get(code="EMPLOYEE")
        resp = self.client_for(self.admin).put(f"/api/roles/{role.pk}/permissions/", {"permissions": ["nope.fly"]})
        self.assertEqual(resp.status_code, 400)

    def test_custom_role_and_user_extra_permission(self):
        admin = self.client_for(self.admin)
        resp = admin.post("/api/roles/", {"code": "auditor", "name": "Auditor", "permissions": ["audit.view"]})
        self.assertEqual(resp.status_code, 201, resp.data)
        self.assertEqual(resp.data["code"], "AUDITOR")
        resp = admin.post(
            "/api/users/",
            {
                "email": "aud@test.com",
                "password": PASSWORD,
                "first_name": "Aud",
                "role_id": resp.data["id"],
                "extra_permissions": ["vendors.view"],
            },
        )
        self.assertEqual(resp.status_code, 201, resp.data)
        self.assertEqual(resp.data["effective_permissions"], ["audit.view", "vendors.view"])
        auditor = User.objects.get(email="aud@test.com")
        self.assertEqual(self.client_for(auditor).get("/api/audit-logs/").status_code, 200)
        self.assertEqual(self.client_for(auditor).get("/api/payment-requests/").status_code, 403)

    def test_system_role_cannot_be_deleted(self):
        role = Role.objects.get(code="MANAGER")
        self.assertEqual(self.client_for(self.admin).delete(f"/api/roles/{role.pk}/").status_code, 400)

    def test_deactivated_user_loses_access(self):
        client = self.client_for(self.employee)
        self.assertEqual(
            self.client_for(self.admin).post(f"/api/users/{self.employee.pk}/deactivate/").status_code, 200
        )
        self.assertEqual(client.get("/api/payment-requests/").status_code, 401)

    def test_catalog_contains_all_modules(self):
        self.assertEqual(
            set(AppPermission.objects.values_list("module__code", flat=True)),
            {"users", "roles", "vendors", "payments", "approvals", "reports", "audit", "notifications"},
        )


class PasswordErrorFieldTests(APITestBase):
    def test_weak_password_error_is_on_password_field(self):
        resp = APIClient().post(
            "/api/auth/register/",
            {
                "email": "tester@gmail.com",
                "first_name": "T",
                "password": "Tester@2026",
                "confirm_password": "Tester@2026",
            },
        )
        self.assertEqual(resp.status_code, 400)
        self.assertIn("too similar", resp.data["error"]["details"]["password"][0])
