from django.conf import settings
from django.conf.urls.static import static
from django.contrib import admin
from django.urls import include, path
from django.views.generic import RedirectView
from drf_spectacular.views import SpectacularAPIView, SpectacularRedocView, SpectacularSwaggerView
from rest_framework.routers import DefaultRouter

from apps.accounts.views import PermissionCatalogViewSet, RoleViewSet, UserAdminViewSet
from apps.audit.views import AuditLogViewSet
from apps.notifications.views import DeliveryViewSet, DeviceViewSet, NotificationViewSet
from apps.payments.views import PaymentRequestViewSet
from apps.vendors.views import VendorViewSet

router = DefaultRouter()
router.register("users", UserAdminViewSet, basename="user")
router.register("roles", RoleViewSet, basename="role")
router.register("permissions", PermissionCatalogViewSet, basename="permission")
router.register("vendors", VendorViewSet, basename="vendor")
router.register("payment-requests", PaymentRequestViewSet, basename="payment-request")
router.register("notifications/deliveries", DeliveryViewSet, basename="delivery")
router.register("notifications/devices", DeviceViewSet, basename="device")
router.register("notifications", NotificationViewSet, basename="notification")
router.register("audit-logs", AuditLogViewSet, basename="audit-log")

urlpatterns = [
    path("", RedirectView.as_view(url="/api/docs/", permanent=False)),
    path("admin/", admin.site.urls),
    path("api/auth/", include("apps.accounts.urls")),
    path("api/reports/", include("apps.reports.urls")),
    path("api/", include(router.urls)),
    path("api/schema/", SpectacularAPIView.as_view(), name="schema"),
    path("api/docs/", SpectacularSwaggerView.as_view(url_name="schema"), name="swagger-ui"),
    path("api/redoc/", SpectacularRedocView.as_view(url_name="schema"), name="redoc"),
]

if settings.DEBUG:
    urlpatterns += static(settings.MEDIA_URL, document_root=settings.MEDIA_ROOT)
