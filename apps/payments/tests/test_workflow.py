import threading
from unittest import mock

from django.core import mail
from django.core.files.uploadedfile import SimpleUploadedFile
from django.db import close_old_connections
from django.test import TransactionTestCase, override_settings

from apps.accounts.models import Role, User
from apps.audit.models import AuditLog
from apps.core.exceptions import ConcurrentModification
from apps.core.testing import PASSWORD, TEST_SETTINGS, APITestBase
from apps.notifications.models import Notification
from apps.payments import workflow
from apps.payments.models import ApprovalRecord, PaymentRequest, PaymentStatusHistory
from apps.vendors.models import Vendor


class HappyPathTests(APITestBase):
    def test_full_maker_checker_lifecycle(self):
        pr = self.create_request()
        self.assertEqual(pr["status"], "DRAFT")
        self.assertIn("submit", pr["available_actions"])

        pr = self.act(self.employee, pr["id"], "submit").data
        self.assertEqual(pr["status"], "PENDING_APPROVAL")

        pr = self.act(self.manager, pr["id"], "approve", remarks="OK").data
        self.assertEqual(pr["status"], "APPROVED")
        self.assertEqual(pr["reviewed_by"]["email"], self.manager.email)

        pr = self.act(self.finance, pr["id"], "process").data
        self.assertEqual(pr["status"], "PROCESSING")

        resp = self.act(self.finance, pr["id"], "mark-paid", transaction_reference="UTR123")
        self.assertEqual(resp.status_code, 200, resp.data)
        self.assertEqual(resp.data["status"], "PAID")
        self.assertEqual(resp.data["transaction_reference"], "UTR123")

        history = self.client_for(self.employee).get(f"/api/payment-requests/{pr['id']}/history/").data
        self.assertEqual(
            [(h["from_status"], h["to_status"]) for h in history["status_history"]],
            [
                ("", "DRAFT"),
                ("DRAFT", "PENDING_APPROVAL"),
                ("PENDING_APPROVAL", "APPROVED"),
                ("APPROVED", "PROCESSING"),
                ("PROCESSING", "PAID"),
            ],
        )
        self.assertEqual(len(history["approvals"]), 1)
        self.assertEqual(history["approvals"][0]["decision"], "APPROVED")
        actions = [a["action"] for a in history["audit_trail"]]
        self.assertEqual(actions, ["CREATE", "STATUS_CHANGE", "APPROVE", "STATUS_CHANGE", "STATUS_CHANGE"])

    def test_reject_requires_reason_and_is_final(self):
        pr = self.pending_request()
        self.assertEqual(self.act(self.manager, pr["id"], "reject").status_code, 400)
        self.assertEqual(self.act(self.manager, pr["id"], "reject", reason="no").status_code, 400)
        resp = self.act(self.manager, pr["id"], "reject", reason="Missing GST on invoice")
        self.assertEqual(resp.status_code, 200)
        self.assertEqual(resp.data["status"], "REJECTED")
        self.assertEqual(resp.data["rejection_reason"], "Missing GST on invoice")
        self.assertEqual(self.act(self.finance, pr["id"], "process").status_code, 409)
        self.assertEqual(ApprovalRecord.objects.get(payment_request_id=pr["id"]).decision, "REJECTED")


class BusinessRuleTests(APITestBase):
    def test_cannot_approve_own_request(self):
        pr = self.create_request(user=self.manager)
        self.act(self.manager, pr["id"], "submit")
        resp = self.act(self.manager, pr["id"], "approve")
        self.assertEqual(resp.status_code, 403)
        self.assertIn("own request", resp.data["error"]["message"])
        self.assertEqual(self.act(self.manager, pr["id"], "reject", reason="self reject").status_code, 403)
        # another manager may approve it
        self.assertEqual(self.act(self.manager2, pr["id"], "approve").status_code, 200)

    def test_duplicate_approval_prevented(self):
        pr = self.pending_request()
        self.assertEqual(self.act(self.manager, pr["id"], "approve").status_code, 200)
        second = self.act(self.manager2, pr["id"], "approve")
        self.assertEqual(second.status_code, 409)
        self.assertIn("already been approved", second.data["error"]["message"])
        self.assertEqual(self.act(self.manager2, pr["id"], "reject", reason="too late now").status_code, 409)
        self.assertEqual(ApprovalRecord.objects.filter(payment_request_id=pr["id"]).count(), 1)

    def test_role_permissions_enforced_per_activity(self):
        pr = self.pending_request()
        self.assertEqual(self.act(self.employee2, pr["id"], "approve").status_code, 403)  # employee
        self.assertEqual(self.act(self.finance, pr["id"], "approve").status_code, 403)  # finance
        self.act(self.manager, pr["id"], "approve")
        self.assertEqual(self.act(self.manager, pr["id"], "process").status_code, 403)  # manager can't pay
        self.assertEqual(self.act(self.employee, pr["id"], "mark-paid", transaction_reference="x").status_code, 403)

    def test_invalid_transitions_rejected(self):
        pr = self.create_request()
        for user, action in [(self.manager, "approve"), (self.finance, "process")]:
            self.assertEqual(self.act(user, pr["id"], action).status_code, 409)
        resp = self.act(self.finance, pr["id"], "mark-paid", transaction_reference="x")
        self.assertEqual(resp.status_code, 409)
        pr = self.pending_request(invoice_number="INV-002")
        self.assertEqual(self.act(self.employee, pr["id"], "cancel").status_code, 409)  # only drafts
        self.assertEqual(self.act(self.employee, pr["id"], "submit").status_code, 409)  # already submitted

    def test_mark_paid_requires_reference(self):
        pr = self.pending_request()
        self.act(self.manager, pr["id"], "approve")
        self.act(self.finance, pr["id"], "process")
        self.assertEqual(self.act(self.finance, pr["id"], "mark-paid").status_code, 400)

    def test_status_cannot_be_changed_via_edit(self):
        pr = self.create_request()
        resp = self.client_for(self.employee).patch(f"/api/payment-requests/{pr['id']}/", {"status": "PAID"})
        self.assertEqual(resp.status_code, 200)
        self.assertEqual(PaymentRequest.objects.get(pk=pr["id"]).status, "DRAFT")

    def test_edit_and_cancel_only_before_submission(self):
        pr = self.create_request()
        client = self.client_for(self.employee)
        resp = client.patch(f"/api/payment-requests/{pr['id']}/", {"amount": "900.00", "description": "Updated"})
        self.assertEqual(resp.status_code, 200, resp.data)
        self.assertEqual(resp.data["amount"], "900.00")
        self.assertTrue(
            AuditLog.objects.filter(action="UPDATE", object_id=str(pr["id"]), changes__amount__new="900.00").exists()
        )
        self.act(self.employee, pr["id"], "submit")
        resp = client.patch(f"/api/payment-requests/{pr['id']}/", {"amount": "800.00"})
        self.assertEqual(resp.status_code, 409)

        draft = self.create_request(invoice_number="INV-009")
        resp = self.act(self.employee, draft["id"], "cancel", reason="Duplicate entry")
        self.assertEqual(resp.data["status"], "CANCELLED")

    def test_other_employees_cannot_see_or_touch_request(self):
        pr = self.create_request()
        other = self.client_for(self.employee2)
        self.assertEqual(other.get(f"/api/payment-requests/{pr['id']}/").status_code, 404)
        self.assertEqual(other.patch(f"/api/payment-requests/{pr['id']}/", {"amount": "1"}).status_code, 404)
        self.assertEqual(other.get("/api/payment-requests/").data["count"], 0)
        self.assertEqual(self.client_for(self.manager).get("/api/payment-requests/").data["count"], 1)

    def test_validation_rules(self):
        client = self.client_for(self.employee)
        resp = client.post("/api/payment-requests/", self.payload(amount="2000.00"))
        self.assertIn("amount", resp.data["error"]["details"])
        resp = client.post("/api/payment-requests/", self.payload(invoice_date="2999-01-01"))
        self.assertIn("invoice_date", resp.data["error"]["details"])
        resp = client.post("/api/payment-requests/", self.payload(amount="-5"))
        self.assertEqual(resp.status_code, 400)

    def test_duplicate_invoice_blocked_until_rejected(self):
        pr = self.pending_request()
        resp = self.client_for(self.employee).post("/api/payment-requests/", self.payload())
        self.assertIn("invoice_number", resp.data["error"]["details"])
        self.act(self.manager, pr["id"], "reject", reason="Wrong amount billed")
        self.create_request()  # allowed again once the first one was rejected


class InactiveVendorTests(APITestBase):
    def test_cannot_create_for_inactive_vendor(self):
        resp = self.client_for(self.employee).post(
            "/api/payment-requests/", self.payload(vendor=self.inactive_vendor.pk)
        )
        self.assertEqual(resp.status_code, 400)
        self.assertIn("inactive", str(resp.data["error"]["details"]["vendor"]))

    def test_vendor_deactivated_mid_workflow_blocks_progress(self):
        draft = self.create_request(invoice_number="A-1")
        pending = self.pending_request(invoice_number="A-2")
        self.client_for(self.finance).post(f"/api/vendors/{self.vendor.pk}/deactivate/", {"reason": "Fraud check"})
        self.assertEqual(self.act(self.employee, draft["id"], "submit").status_code, 400)
        self.assertEqual(self.act(self.manager, pending["id"], "approve").status_code, 400)
        # rejecting is still possible so the queue can be cleared
        self.assertEqual(self.act(self.manager, pending["id"], "reject", reason="Vendor inactive").status_code, 200)


class DocumentTests(APITestBase):
    def test_upload_and_restrictions(self):
        pr = self.create_request()
        client = self.client_for(self.employee)
        url = f"/api/payment-requests/{pr['id']}/documents/"
        pdf = SimpleUploadedFile("invoice.pdf", b"%PDF-1.4 test", content_type="application/pdf")
        resp = client.post(url, {"file": pdf, "description": "Invoice copy"}, format="multipart")
        self.assertEqual(resp.status_code, 201, resp.data)
        exe = SimpleUploadedFile("virus.exe", b"MZ", content_type="application/octet-stream")
        self.assertEqual(client.post(url, {"file": exe}, format="multipart").status_code, 400)
        self.assertEqual(len(client.get(url).data), 1)
        self.act(self.employee, pr["id"], "submit")
        pdf2 = SimpleUploadedFile("late.pdf", b"%PDF", content_type="application/pdf")
        self.assertEqual(client.post(url, {"file": pdf2}, format="multipart").status_code, 409)

    def test_create_with_documents_multipart(self):
        data = self.payload()
        data["documents"] = [SimpleUploadedFile("a.pdf", b"%PDF"), SimpleUploadedFile("b.png", b"\x89PNG")]
        resp = self.client_for(self.employee).post("/api/payment-requests/", data, format="multipart")
        self.assertEqual(resp.status_code, 201, resp.data)
        self.assertEqual(len(resp.data["documents"]), 2)


class ConcurrencyTests(APITestBase):
    def test_stale_version_rejected(self):
        pr = self.create_request()
        client = self.client_for(self.employee)
        ok = client.patch(f"/api/payment-requests/{pr['id']}/", {"amount": "900", "version": pr["version"]})
        self.assertEqual(ok.status_code, 200)
        stale = client.patch(f"/api/payment-requests/{pr['id']}/", {"amount": "800", "version": pr["version"]})
        self.assertEqual(stale.status_code, 409)
        self.assertEqual(stale.data["error"]["code"], "concurrent_modification")

    def test_compare_and_swap_detects_change_between_read_and_write(self):
        """Simulates a backend without row locks: the row changes after we read it."""
        pr = self.pending_request()
        real_lock = workflow._lock

        def lock_then_someone_else_writes(pk):
            obj = real_lock(pk)
            PaymentRequest.objects.filter(pk=pk).update(version=obj.version + 1, status="APPROVED")
            return obj

        with mock.patch.object(workflow, "_lock", side_effect=lock_then_someone_else_writes):
            with self.assertRaises(ConcurrentModification):
                workflow.transition(pr["id"], "approve", self.manager)
        self.assertFalse(ApprovalRecord.objects.filter(payment_request_id=pr["id"]).exists())


@override_settings(**TEST_SETTINGS)
class SimultaneousApprovalTests(TransactionTestCase):
    """Real threads racing to approve the same request: exactly one wins."""

    def setUp(self):
        from apps.accounts.signals import sync_permission_catalog

        sync_permission_catalog()
        mgr_role = Role.objects.get(code="MANAGER")
        emp = User.objects.create_user(
            email="e@t.com", password=PASSWORD, role=Role.objects.get(code="EMPLOYEE"), is_email_verified=True
        )
        self.managers = [
            User.objects.create_user(email=f"m{i}@t.com", password=PASSWORD, role=mgr_role, is_email_verified=True)
            for i in range(4)
        ]
        vendor = Vendor.objects.create(name="V", email="v@t.com")
        pr = workflow.create_request(
            emp,
            {
                "vendor": vendor,
                "invoice_number": "X",
                "invoice_date": "2024-01-01",
                "invoice_amount": 10,
                "amount": 10,
                "payment_method": "UPI",
            },
        )
        workflow.transition(pr.pk, "submit", emp)
        self.pr_id = pr.pk

    def test_only_one_of_many_concurrent_approvals_succeeds(self):
        barrier = threading.Barrier(len(self.managers))
        results = []

        def approve(manager):
            try:
                barrier.wait()
                workflow.transition(self.pr_id, "approve", manager)
                results.append("ok")
            except Exception as exc:
                results.append(type(exc).__name__)
            finally:
                close_old_connections()

        threads = [threading.Thread(target=approve, args=(m,)) for m in self.managers]
        for t in threads:
            t.start()
        for t in threads:
            t.join()

        self.assertEqual(results.count("ok"), 1, results)
        self.assertEqual(ApprovalRecord.objects.filter(payment_request_id=self.pr_id).count(), 1)
        self.assertEqual(
            PaymentStatusHistory.objects.filter(payment_request_id=self.pr_id, to_status="APPROVED").count(), 1
        )
        self.assertEqual(PaymentRequest.objects.get(pk=self.pr_id).status, "APPROVED")


class NotificationTests(APITestBase):
    def test_submission_approval_rejection_notifications(self):
        pr = self.pending_request()
        mgr_inbox = Notification.objects.filter(recipient=self.manager, event="SUBMITTED")
        self.assertTrue(mgr_inbox.exists())
        self.assertTrue(Notification.objects.filter(recipient=self.employee, event="SUBMITTED").exists())
        self.assertFalse(Notification.objects.filter(recipient=self.finance, event="SUBMITTED").exists())

        self.act(self.manager, pr["id"], "approve")
        self.assertTrue(Notification.objects.filter(recipient=self.employee, event="APPROVED").exists())
        self.assertTrue(Notification.objects.filter(recipient=self.finance, event="APPROVED").exists())
        self.assertTrue(any("Ready for payment" in m.subject and m.to == [self.finance.email] for m in mail.outbox))

        pr2 = self.pending_request(invoice_number="INV-777")
        self.act(self.manager, pr2["id"], "reject", reason="Duplicate invoice")
        rejected = Notification.objects.get(recipient=self.employee, event="REJECTED")
        self.assertIn("Duplicate invoice", rejected.message)

    def test_in_app_notification_api(self):
        self.pending_request()
        client = self.client_for(self.manager)
        self.assertEqual(client.get("/api/notifications/unread-count/").data["unread"], 1)
        n = client.get("/api/notifications/").data["results"][0]
        client.post(f"/api/notifications/{n['id']}/mark-read/")
        self.assertEqual(client.get("/api/notifications/unread-count/").data["unread"], 0)
        # users cannot read each other's notifications
        self.assertEqual(self.client_for(self.employee2).get(f"/api/notifications/{n['id']}/").status_code, 404)
