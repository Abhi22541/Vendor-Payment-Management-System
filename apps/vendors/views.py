from decimal import Decimal

from django.db import transaction
from django.db.models import Count, ProtectedError, Q, Sum
from django.utils import timezone
from drf_spectacular.utils import OpenApiResponse, extend_schema
from rest_framework import viewsets
from rest_framework.decorators import action
from rest_framework.response import Response

from apps.audit.models import AuditLog
from apps.audit.services import diff, log_action, snapshot
from apps.core.exceptions import BusinessRuleViolation
from apps.core.permissions import HasModulePermission
from apps.core.utils import money_json
from apps.payments.models import PaymentRequest, PaymentStatus
from apps.payments.serializers import PaymentRequestListSerializer

from .models import Vendor
from .serializers import VendorSerializer, VendorStatusSerializer

SENSITIVE = {"bank_account_number"}


def _mask(changes: dict) -> dict:
    for key in SENSITIVE & changes.keys():
        changes[key] = {"old": "****", "new": "****"}
    return changes


@extend_schema(tags=["Vendors"])
class VendorViewSet(viewsets.ModelViewSet):
    queryset = Vendor.objects.select_related("created_by")
    serializer_class = VendorSerializer
    permission_classes = [HasModulePermission]
    permission_module = "vendors"
    permission_action_map = {"activate": "activate", "deactivate": "activate", "payment_history": "view"}
    filterset_fields = ["is_active", "city", "state", "country"]
    search_fields = ["name", "code", "email", "contact_person", "tax_id", "pan"]
    ordering_fields = ["name", "code", "created_at", "updated_at"]

    @transaction.atomic
    def perform_create(self, serializer):
        vendor = serializer.save(created_by=self.request.user)
        log_action(self.request.user, AuditLog.Action.CREATE, vendor)

    @transaction.atomic
    def perform_update(self, serializer):
        before = snapshot(serializer.instance)
        vendor = serializer.save()
        changes = _mask(diff(before, snapshot(vendor)))
        if changes:
            log_action(self.request.user, AuditLog.Action.UPDATE, vendor, changes=changes)

    def perform_destroy(self, instance):
        try:
            with transaction.atomic():
                log_action(self.request.user, AuditLog.Action.DELETE, instance)
                instance.delete()
        except ProtectedError as exc:
            raise BusinessRuleViolation(
                "Vendor has payment requests and cannot be deleted. Deactivate it instead."
            ) from exc

    def _set_active(self, request, active: bool):
        vendor = self.get_object()
        serializer = VendorStatusSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        if vendor.is_active == active:
            raise BusinessRuleViolation(f"Vendor is already {'active' if active else 'inactive'}.")
        vendor.is_active = active
        vendor.deactivated_at = None if active else timezone.now()
        vendor.deactivation_reason = "" if active else serializer.validated_data.get("reason", "")
        with transaction.atomic():
            vendor.save(update_fields=["is_active", "deactivated_at", "deactivation_reason", "updated_at"])
            log_action(
                request.user,
                AuditLog.Action.UPDATE,
                vendor,
                changes={"is_active": {"old": not active, "new": active}},
                message=serializer.validated_data.get("reason", ""),
            )
        return Response(VendorSerializer(vendor).data)

    @extend_schema(request=VendorStatusSerializer, responses=VendorSerializer)
    @action(detail=True, methods=["post"])
    def activate(self, request, pk=None):
        return self._set_active(request, True)

    @extend_schema(request=VendorStatusSerializer, responses=VendorSerializer)
    @action(detail=True, methods=["post"])
    def deactivate(self, request, pk=None):
        """Deactivated vendors cannot receive new or in-flight payment requests."""
        return self._set_active(request, False)

    @extend_schema(responses=OpenApiResponse(description="Totals by status and paginated payment requests"))
    @action(detail=True, methods=["get"], url_path="payment-history")
    def payment_history(self, request, pk=None):
        vendor = self.get_object()
        qs = PaymentRequest.objects.filter(vendor=vendor).select_related("vendor", "created_by")
        if not request.user.has_app_perm("payments.view_all"):
            qs = qs.filter(created_by=request.user)
        status_filter = request.query_params.get("status")
        totals = qs.aggregate(
            total_requests=Count("id"),
            total_requested=Sum("amount"),
            total_paid=Sum("amount", filter=Q(status=PaymentStatus.PAID)),
            outstanding=Sum(
                "amount",
                filter=Q(status__in=[PaymentStatus.PENDING_APPROVAL, PaymentStatus.APPROVED, PaymentStatus.PROCESSING]),
            ),
        )
        by_status = {
            row["status"]: {"count": row["count"], "amount": row["amount"]}
            for row in qs.values("status").annotate(count=Count("id"), amount=Sum("amount"))
        }
        if status_filter:
            qs = qs.filter(status__in=status_filter.split(","))
        page = self.paginate_queryset(qs.order_by("-created_at"))
        response = self.get_paginated_response(PaymentRequestListSerializer(page, many=True).data)
        response.data = {
            "vendor": {"id": vendor.id, "code": vendor.code, "name": vendor.name, "is_active": vendor.is_active},
            "summary": money_json({**{k: v or Decimal(0) for k, v in totals.items()}, "by_status": by_status}),
            **response.data,
        }
        return response
