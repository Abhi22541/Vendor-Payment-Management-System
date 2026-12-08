import django_filters
from rest_framework import viewsets

from apps.core.permissions import HasModulePermission

from .models import AuditLog
from .serializers import AuditLogSerializer


class AuditLogFilter(django_filters.FilterSet):
    date_from = django_filters.DateFilter(field_name="created_at", lookup_expr="date__gte")
    date_to = django_filters.DateFilter(field_name="created_at", lookup_expr="date__lte")

    class Meta:
        model = AuditLog
        fields = ["actor", "action", "entity_type", "object_id"]


class AuditLogViewSet(viewsets.ReadOnlyModelViewSet):
    """User activity history and data change log (requires ``audit.view``)."""

    queryset = AuditLog.objects.select_related("actor")
    serializer_class = AuditLogSerializer
    permission_classes = [HasModulePermission]
    permission_module = "audit"
    filterset_class = AuditLogFilter
    search_fields = ["actor_email", "object_repr", "message"]
    ordering_fields = ["created_at", "action", "entity_type"]
