from io import StringIO
from unittest import mock

from django.core import mail
from django.core.management import call_command
from django.test import override_settings

from apps.core.testing import APITestBase
from apps.notifications import push
from apps.notifications.models import Delivery, DeviceToken

FCM_ON = override_settings(FCM_CREDENTIALS_FILE="/tmp/fake-service-account.json")
SEND_PUSH = "apps.notifications.push.send_push"


class DeviceRegistrationTests(APITestBase):
    def test_register_list_and_unregister(self):
        client = self.client_for(self.manager)
        resp = client.post(
            "/api/notifications/devices/", {"token": "tok-1", "platform": "ANDROID", "device_name": "Pixel 8"}
        )
        self.assertEqual(resp.status_code, 201, resp.data)
        # registering the same token again just refreshes it
        self.assertEqual(client.post("/api/notifications/devices/", {"token": "tok-1"}).status_code, 200)
        self.assertEqual(len(client.get("/api/notifications/devices/").data), 1)

        self.assertEqual(client.delete(f"/api/notifications/devices/{resp.data['id']}/").status_code, 204)
        self.assertEqual(client.get("/api/notifications/devices/").data, [])
        self.assertFalse(DeviceToken.objects.get(token="tok-1").is_active)

    def test_token_moves_to_user_who_logged_in_last(self):
        self.client_for(self.manager).post("/api/notifications/devices/", {"token": "shared"})
        self.client_for(self.finance).post("/api/notifications/devices/", {"token": "shared"})
        self.assertEqual(DeviceToken.objects.get(token="shared").user, self.finance)
        self.assertEqual(self.client_for(self.manager).get("/api/notifications/devices/").data, [])

    def test_cannot_delete_someone_elses_device(self):
        device = DeviceToken.objects.create(user=self.manager, token="mine")
        self.assertEqual(
            self.client_for(self.finance).delete(f"/api/notifications/devices/{device.pk}/").status_code, 404
        )


class PushDeliveryTests(APITestBase):
    def setUp(self):
        super().setUp()
        DeviceToken.objects.create(user=self.manager, token="mgr-phone")
        DeviceToken.objects.create(user=self.manager, token="mgr-tablet", platform="IOS")
        DeviceToken.objects.create(user=self.finance, token="fin-phone")

    def test_no_push_when_fcm_not_configured(self):
        with mock.patch(SEND_PUSH) as send:
            self.pending_request()
        send.assert_not_called()
        self.assertFalse(Delivery.objects.filter(channel="PUSH").exists())
        self.assertTrue(Delivery.objects.filter(channel="EMAIL", status="SENT").exists())

    @FCM_ON
    def test_submit_pushes_to_every_manager_device(self):
        with mock.patch(SEND_PUSH, return_value="projects/x/messages/1") as send:
            pr = self.pending_request()
        tokens = sorted(call.args[0] for call in send.call_args_list)
        self.assertEqual(tokens, ["mgr-phone", "mgr-tablet"])
        token, title, body, data = send.call_args_list[0].args
        self.assertIn(pr["reference_no"], title)
        self.assertEqual(data["event"], "SUBMITTED")
        self.assertEqual(data["payment_request_id"], pr["id"])
        self.assertEqual(Delivery.objects.filter(channel="PUSH", status="SENT").count(), 2)

        with mock.patch(SEND_PUSH, return_value="m2") as send:
            self.act(self.manager, pr["id"], "approve")
        self.assertIn("fin-phone", [c.args[0] for c in send.call_args_list])

    @FCM_ON
    def test_expired_token_is_deactivated_not_retried(self):
        with mock.patch(SEND_PUSH, side_effect=push.InvalidDeviceToken("Requested entity was not found.")):
            self.pending_request()
        self.assertFalse(DeviceToken.objects.get(token="mgr-phone").is_active)
        failed = Delivery.objects.filter(channel="PUSH")
        self.assertTrue(all(d.status == "FAILED" and d.next_retry_at is None for d in failed))

    @FCM_ON
    def test_temporary_push_error_is_retried(self):
        with mock.patch(SEND_PUSH, side_effect=ConnectionError("FCM unavailable")):
            self.pending_request()
        self.assertEqual(Delivery.objects.filter(channel="PUSH", status="RETRYING").count(), 2)
        self.assertTrue(DeviceToken.objects.get(token="mgr-phone").is_active)

    @FCM_ON
    def test_test_push_endpoint(self):
        with mock.patch(SEND_PUSH, return_value="msg-123"):
            resp = self.client_for(self.manager).post("/api/notifications/devices/test/", {})
        self.assertEqual(resp.status_code, 200)
        self.assertEqual(len(resp.data), 2)
        self.assertTrue(all(d["status"] == "SENT" for d in resp.data))

    def test_test_push_endpoint_when_not_configured(self):
        self.assertEqual(self.client_for(self.manager).post("/api/notifications/devices/test/", {}).status_code, 503)

    def test_delivery_log_filter_by_channel(self):
        self.pending_request()
        resp = self.client_for(self.admin).get("/api/notifications/deliveries/?channel=EMAIL")
        self.assertGreater(resp.data["count"], 0)
        self.assertTrue(all(d["channel"] == "EMAIL" for d in resp.data["results"]))


class TestCommandsTests(APITestBase):
    def test_send_test_email(self):
        out = StringIO()
        call_command("send_test_email", "--to", "someone@example.com", stdout=out)
        self.assertEqual(mail.outbox[-1].to, ["someone@example.com"])
        self.assertIn("Sent to someone@example.com", out.getvalue())

    @FCM_ON
    def test_send_test_push_to_user(self):
        DeviceToken.objects.create(user=self.manager, token="abc")
        out = StringIO()
        with mock.patch(SEND_PUSH, return_value="msg-1"):
            call_command("send_test_push", "--email", self.manager.email, stdout=out)
        self.assertIn("sent (msg-1)", out.getvalue())


class ReservedDomainTests(APITestBase):
    def test_demo_addresses_are_not_emailed(self):
        from apps.notifications.services import is_deliverable_email

        self.assertTrue(is_deliverable_email("someone@gmail.com"))
        self.assertFalse(is_deliverable_email("manager@vendorpay.local"))
        self.assertFalse(is_deliverable_email("x@example.test"))
        self.assertFalse(is_deliverable_email(""))

    def test_in_app_notification_still_created_for_demo_users(self):
        demo_mgr = self.make_user("boss@corp.local", "MANAGER")
        self.pending_request()
        self.assertTrue(demo_mgr.notifications.filter(event="SUBMITTED").exists())
        self.assertFalse(Delivery.objects.filter(recipient="boss@corp.local").exists())
