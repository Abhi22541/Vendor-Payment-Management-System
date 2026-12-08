from django.utils import timezone
from drf_spectacular.utils import extend_schema
from rest_framework import mixins, status, viewsets
from rest_framework.decorators import action
from rest_framework.response import Response

from apps.core.permissions import HasModulePermission

from . import push, services
from .models import Delivery, DeviceToken, Notification
from .serializers import DeliverySerializer, DeviceTokenSerializer, NotificationSerializer, TestPushSerializer


@extend_schema(tags=["Notifications"])
class NotificationViewSet(mixins.ListModelMixin, mixins.RetrieveModelMixin, viewsets.GenericViewSet):
    """The current user's in-app notification history."""

    serializer_class = NotificationSerializer
    filterset_fields = ["is_read", "event", "payment_request"]
    ordering_fields = ["created_at"]

    def get_queryset(self):
        if getattr(self, "swagger_fake_view", False):
            return Notification.objects.none()
        return Notification.objects.filter(recipient=self.request.user).select_related("payment_request")

    @action(detail=False, methods=["get"], url_path="unread-count")
    def unread_count(self, request):
        return Response({"unread": self.get_queryset().filter(is_read=False).count()})

    @extend_schema(request=None)
    @action(detail=True, methods=["post"], url_path="mark-read")
    def mark_read(self, request, pk=None):
        notification = self.get_object()
        if not notification.is_read:
            notification.is_read = True
            notification.read_at = timezone.now()
            notification.save(update_fields=["is_read", "read_at"])
        return Response(NotificationSerializer(notification).data)

    @extend_schema(request=None)
    @action(detail=False, methods=["post"], url_path="mark-all-read")
    def mark_all_read(self, request):
        updated = self.get_queryset().filter(is_read=False).update(is_read=True, read_at=timezone.now())
        return Response({"marked_read": updated})


@extend_schema(tags=["Notifications"])
class DeviceViewSet(mixins.ListModelMixin, mixins.CreateModelMixin, mixins.DestroyModelMixin, viewsets.GenericViewSet):
    """
    FCM device tokens of the current user. The mobile app registers its token
    after login (and whenever FCM rotates it) and deletes it on logout.
    """

    serializer_class = DeviceTokenSerializer
    pagination_class = None

    def get_queryset(self):
        if getattr(self, "swagger_fake_view", False):
            return DeviceToken.objects.none()
        return DeviceToken.objects.filter(user=self.request.user, is_active=True)

    def create(self, request, *args, **kwargs):
        serializer = self.get_serializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        data = serializer.validated_data
        # the same phone can be used by another account; the token follows whoever logged in last
        device, created = DeviceToken.objects.update_or_create(
            token=data["token"],
            defaults={
                "user": request.user,
                "platform": data.get("platform", DeviceToken.Platform.ANDROID),
                "device_name": data.get("device_name", ""),
                "is_active": True,
            },
        )
        return Response(DeviceTokenSerializer(device).data, status=status.HTTP_201_CREATED if created else 200)

    def perform_destroy(self, instance):
        instance.is_active = False
        instance.save(update_fields=["is_active", "last_seen_at"])

    @extend_schema(request=TestPushSerializer, responses=DeliverySerializer(many=True))
    @action(detail=False, methods=["post"])
    def test(self, request):
        """Send a test push to all of your registered devices."""
        if not push.is_enabled():
            return Response(
                {"detail": "Push is not configured. Set FCM_CREDENTIALS_FILE in .env."},
                status=status.HTTP_503_SERVICE_UNAVAILABLE,
            )
        serializer = TestPushSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        results = []
        for device in self.get_queryset():
            delivery = Delivery.objects.create(
                channel=Delivery.Channel.PUSH,
                recipient=device.token,
                device=device,
                max_attempts=1,
                data={"event": "TEST"},
                **serializer.validated_data,
            )
            services.deliver(delivery)
            results.append(delivery)
        return Response(DeliverySerializer(results, many=True).data)


@extend_schema(tags=["Notifications"])
class DeliveryViewSet(viewsets.ReadOnlyModelViewSet):
    """Email and push delivery log with manual retry (requires notifications.manage)."""

    queryset = Delivery.objects.select_related("device")
    serializer_class = DeliverySerializer
    permission_classes = [HasModulePermission]
    permission_module = "notifications"
    permission_action_map = {"list": "manage", "retrieve": "manage", "retry": "manage", "retry_due": "manage"}
    filterset_fields = ["status", "channel", "recipient", "notification"]
    search_fields = ["recipient", "title"]

    @extend_schema(request=None)
    @action(detail=True, methods=["post"])
    def retry(self, request, pk=None):
        delivery = self.get_object()
        services.manual_retry(delivery)
        delivery.refresh_from_db()
        return Response(DeliverySerializer(delivery).data)

    @extend_schema(request=None)
    @action(detail=False, methods=["post"], url_path="retry-due")
    def retry_due(self, request):
        return Response(services.process_due_deliveries())
