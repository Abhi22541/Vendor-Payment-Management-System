"""Vendors, notification retries, reports and audit logging."""

import io
from datetime import timedelta
from unittest import mock

from django.utils import timezone
from openpyxl import load_workbook

from apps.audit.models import AuditLog
from apps.core.testing import APITestBase
from apps.notifications import services as notify
from apps.notifications.models import Delivery
from apps.vendors.models import Vendor


class VendorTests(APITestBase):
    def test_vendor_crud_permissions(self):
        data = {
            "name": "New Vendor",
            "email": "nv@example.com",
            "tax_id": "27aaaca9999a1z5",
            "pan": "abcde1234f",
            "bank_account_number": "1234567890123",
        }
        self.assertEqual(self.client_for(self.employee).post("/api/vendors/", data).status_code, 403)
        resp = self.client_for(self.finance).post("/api/vendors/", data)
        self.assertEqual(resp.status_code, 201, resp.data)
        self.assertTrue(resp.data["code"].startswith("VEN-"))
        self.assertEqual(resp.data["tax_id"], "27AAACA9999A1Z5")
        self.assertNotIn("bank_account_number", resp.data)  # write-only, only masked number returned
        self.assertEqual(resp.data["masked_account_number"], "*********0123")
        self.assertEqual(self.client_for(self.employee).get("/api/vendors/").status_code, 200)

        upd = self.client_for(self.finance).patch(f"/api/vendors/{resp.data['id']}/", {"bank_account_number": "999"})
        self.assertEqual(upd.status_code, 200)
        log = AuditLog.objects.filter(action="UPDATE", entity_type="vendors.Vendor").latest("id")
        self.assertEqual(log.changes["bank_account_number"], {"old": "****", "new": "****"})

    def test_activate_deactivate(self):
        client = self.client_for(self.finance)
        resp = client.post(f"/api/vendors/{self.vendor.pk}/deactivate/", {"reason": "Contract ended"})
        self.assertEqual(resp.status_code, 200)
        self.assertFalse(resp.data["is_active"])
        self.assertEqual(client.post(f"/api/vendors/{self.vendor.pk}/deactivate/").status_code, 400)
        self.assertTrue(client.post(f"/api/vendors/{self.vendor.pk}/activate/").data["is_active"])
        self.assertEqual(
            self.client_for(self.manager).post(f"/api/vendors/{self.vendor.pk}/deactivate/").status_code, 403
        )

    def test_filter_search_and_payment_history(self):
        pr = self.pending_request()
        self.act(self.manager, pr["id"], "approve")
        client = self.client_for(self.finance)
        self.assertEqual(client.get("/api/vendors/?is_active=false").data["count"], 1)
        self.assertEqual(client.get("/api/vendors/?search=acme").data["count"], 1)
        hist = client.get(f"/api/vendors/{self.vendor.pk}/payment-history/").data
        self.assertEqual(hist["summary"]["total_requests"], 1)
        self.assertEqual(hist["summary"]["outstanding"], "1000.00")
        self.assertEqual(hist["results"][0]["reference_no"], pr["reference_no"])

    def test_cannot_delete_vendor_with_payments(self):
        self.create_request()
        self.assertEqual(self.client_for(self.admin).delete(f"/api/vendors/{self.vendor.pk}/").status_code, 400)
        self.assertTrue(Vendor.objects.filter(pk=self.vendor.pk).exists())


class NotificationRetryTests(APITestBase):
    def test_failed_email_is_retried_with_backoff(self):
        with mock.patch("apps.notifications.services.send_mail", side_effect=ConnectionError("SMTP down")):
            self.pending_request()
        failed = Delivery.objects.filter(status=Delivery.Status.RETRYING)
        self.assertTrue(failed.exists())
        d = failed.first()
        self.assertEqual(d.attempts, 1)
        self.assertIn("SMTP down", d.last_error)
        self.assertGreater(d.next_retry_at, timezone.now())

        # not yet due -> nothing processed
        self.assertEqual(notify.process_due_deliveries()["processed"], 0)
        Delivery.objects.update(next_retry_at=timezone.now() - timedelta(seconds=1))
        stats = notify.process_due_deliveries()
        self.assertEqual(stats["sent"], stats["processed"])
        d.refresh_from_db()
        self.assertEqual(d.status, Delivery.Status.SENT)
        self.assertEqual(d.attempts, 2)

    def test_retries_exhausted_then_manual_retry(self):
        with mock.patch("apps.notifications.services.send_mail", side_effect=OSError("boom")):
            self.pending_request()
            for _ in range(10):
                Delivery.objects.exclude(status="FAILED").update(next_retry_at=timezone.now())
                notify.process_due_deliveries()
        d = Delivery.objects.first()
        self.assertEqual(d.status, Delivery.Status.FAILED)
        self.assertEqual(d.attempts, d.max_attempts)

        self.assertEqual(
            self.client_for(self.manager).post(f"/api/notifications/deliveries/{d.pk}/retry/").status_code, 403
        )
        resp = self.client_for(self.admin).post(f"/api/notifications/deliveries/{d.pk}/retry/")
        self.assertEqual(resp.status_code, 200)
        self.assertEqual(resp.data["status"], "SENT")

    def test_notification_failure_never_breaks_workflow(self):
        with mock.patch("apps.notifications.services.send_mail", side_effect=Exception("down")):
            pr = self.pending_request()
            self.assertEqual(self.act(self.manager, pr["id"], "approve").status_code, 200)


class ReportTests(APITestBase):
    def setUp(self):
        super().setUp()
        a = self.pending_request(invoice_number="R-1", amount="100.00", invoice_amount="100.00")
        self.act(self.manager, a["id"], "approve")
        self.act(self.finance, a["id"], "process")
        self.act(self.finance, a["id"], "mark-paid", transaction_reference="T1")
        b = self.pending_request(invoice_number="R-2", amount="200.00", invoice_amount="200.00")
        self.act(self.manager, b["id"], "reject", reason="Not needed")
        self.pending_request(invoice_number="R-3", amount="300.00", invoice_amount="300.00")
        self.create_request(user=self.employee2, invoice_number="R-4", amount="50.00", invoice_amount="50.00")

    def test_dashboard_org_vs_own_scope(self):
        data = self.client_for(self.manager).get("/api/reports/dashboard/").data
        self.assertEqual(data["scope"], "organisation")
        self.assertEqual(data["counts"]["total_requests"], 4)
        self.assertEqual(data["counts"]["pending_approval"], 1)
        self.assertEqual(data["counts"]["rejected"], 1)
        self.assertEqual(data["counts"]["paid"], 1)
        self.assertEqual(data["amounts"]["total_amount"], "400.00")  # pending + paid, excl. draft/rejected
        self.assertEqual(data["amounts"]["paid_amount"], "100.00")
        self.assertEqual(data["awaiting_my_approval"], 1)

        own = self.client_for(self.employee2).get("/api/reports/dashboard/").data
        self.assertEqual(own["scope"], "own")
        self.assertEqual(own["counts"]["total_requests"], 1)

    def test_date_filter(self):
        client = self.client_for(self.manager)
        tomorrow = (timezone.localdate() + timedelta(days=1)).isoformat()
        self.assertEqual(
            client.get(f"/api/reports/dashboard/?date_from={tomorrow}").data["counts"]["total_requests"], 0
        )
        self.assertEqual(client.get("/api/reports/dashboard/?date_from=bad").status_code, 400)

    def test_monthly_and_vendor_reports(self):
        client = self.client_for(self.finance)
        monthly = client.get("/api/reports/monthly/").data["results"]
        self.assertEqual(len(monthly), 1)
        self.assertEqual(monthly[0]["month"], f"{timezone.localdate():%Y-%m}")
        self.assertEqual(monthly[0]["total_requests"], 4)
        self.assertEqual(monthly[0]["paid_amount"], "100.00")
        vendors = client.get("/api/reports/vendor-wise/").data["results"]
        self.assertEqual(vendors[0]["vendor_name"], "Acme")
        self.assertEqual(vendors[0]["requested_amount"], "650.00")
        self.assertEqual(vendors[0]["outstanding_amount"], "300.00")
        self.assertEqual(self.client_for(self.employee).get("/api/reports/monthly/").status_code, 403)

    def test_exports(self):
        client = self.client_for(self.manager)
        csv_resp = client.get("/api/reports/vendor-wise/?export=csv")
        self.assertEqual(csv_resp["Content-Type"], "text/csv")
        self.assertIn("Vendor Code", csv_resp.content.decode())
        xlsx = client.get("/api/reports/payments/?export=xlsx")
        self.assertEqual(xlsx.status_code, 200)
        ws = load_workbook(io.BytesIO(xlsx.content)).active
        self.assertEqual(ws.max_row, 5)  # header + 4 rows
        self.assertTrue(AuditLog.objects.filter(action="EXPORT").exists())
        self.assertEqual(client.get("/api/reports/monthly/?export=pdf").status_code, 400)


class AuditTests(APITestBase):
    def test_audit_log_access_and_filters(self):
        pr = self.pending_request()
        self.act(self.manager, pr["id"], "reject", reason="Insufficient budget")
        self.assertEqual(self.client_for(self.manager).get("/api/audit-logs/").status_code, 403)
        client = self.client_for(self.admin)
        logs = client.get(f"/api/audit-logs/?object_id={pr['id']}&entity_type=payments.PaymentRequest").data
        self.assertEqual([r["action"] for r in logs["results"]], ["REJECT", "STATUS_CHANGE", "CREATE"])
        reject = logs["results"][0]
        self.assertEqual(reject["actor_email"], self.manager.email)
        self.assertEqual(reject["changes"]["status"], {"old": "PENDING_APPROVAL", "new": "REJECTED"})
        mine = client.get(f"/api/audit-logs/?actor={self.manager.pk}").data
        self.assertTrue(all(r["actor"] == self.manager.pk for r in mine["results"]))


class ListingTests(APITestBase):
    def test_search_filter_sort_paginate(self):
        for i, amount in enumerate(["10.00", "30.00", "20.00"]):
            self.create_request(invoice_number=f"L-{i}", amount=amount, invoice_amount=amount, description=f"item {i}")
        client = self.client_for(self.employee)
        page = client.get("/api/payment-requests/?page_size=2&ordering=amount").data
        self.assertEqual(page["count"], 3)
        self.assertEqual(page["total_pages"], 2)
        self.assertEqual([r["amount"] for r in page["results"]], ["10.00", "20.00"])
        self.assertEqual(client.get("/api/payment-requests/?search=L-1").data["count"], 1)
        self.assertEqual(client.get("/api/payment-requests/?amount_min=15").data["count"], 2)
        self.assertEqual(client.get("/api/payment-requests/?status=DRAFT,PAID").data["count"], 3)
        self.assertEqual(client.get("/api/payment-requests/?status=PAID").data["count"], 0)
