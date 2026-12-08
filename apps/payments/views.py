from django.db.models import Prefetch
from drf_spectacular.utils import OpenApiResponse, extend_schema
from rest_framework import mixins, status, viewsets
from rest_framework.decorators import action
from rest_framework.exceptions import PermissionDenied
from rest_framework.parsers import FormParser, JSONParser, MultiPartParser
from rest_framework.response import Response

from apps.audit.models import AuditLog
from apps.audit.serializers import AuditLogSerializer
from apps.core.permissions import HasModulePermission

from . import workflow
from .filters import PaymentRequestFilter
from .models import PaymentDocument, PaymentRequest, PaymentStatus
from .serializers import (
    ApprovalRecordSerializer,
    CancelSerializer,
    DocumentUploadSerializer,
    MarkPaidSerializer,
    PaymentDocumentSerializer,
    PaymentRequestDetailSerializer,
    PaymentRequestListSerializer,
    PaymentRequestWriteSerializer,
    RejectSerializer,
    StatusHistorySerializer,
    WorkflowActionSerializer,
)


@extend_schema(tags=["Payment Requests"])
class PaymentRequestViewSet(
    mixins.ListModelMixin,
    mixins.RetrieveModelMixin,
    mixins.CreateModelMixin,
    mixins.UpdateModelMixin,
    viewsets.GenericViewSet,
):
    """
    Payment requests. Users without payments.view_all only see their own.
    There is no delete; drafts are cancelled so history is kept.
    """

    permission_classes = [HasModulePermission]
    permission_module = "payments"
    permission_action_map = {
        "submit": "submit",
        "approve": "approvals.approve",
        "reject": "approvals.reject",
        "process": "process",
        "mark_paid": "pay",
        "cancel": "cancel",
        "history": "view",
        "documents": "view",
        "delete_document": "update",
        "pending_approvals": "approvals.approve",
        "workflow_definition": "view",
    }
    parser_classes = [JSONParser, MultiPartParser, FormParser]
    filterset_class = PaymentRequestFilter
    search_fields = [
        "reference_no",
        "invoice_number",
        "vendor__name",
        "vendor__code",
        "description",
        "created_by__email",
        "transaction_reference",
    ]
    ordering_fields = [
        "created_at",
        "updated_at",
        "submitted_at",
        "amount",
        "invoice_date",
        "due_date",
        "status",
        "reference_no",
        "vendor__name",
    ]
    ordering = ["-created_at"]

    def get_queryset(self):
        qs = PaymentRequest.objects.select_related("vendor", "created_by", "reviewed_by", "processed_by", "paid_by")
        if self.action == "retrieve":
            qs = qs.prefetch_related(Prefetch("documents", PaymentDocument.objects.select_related("uploaded_by")))
        if getattr(self, "swagger_fake_view", False):
            return qs.none()
        user = self.request.user
        if not user.has_app_perm("payments.view_all"):
            qs = qs.filter(created_by=user)
        return qs

    def get_serializer_class(self):
        if self.action in ("create", "update", "partial_update"):
            return PaymentRequestWriteSerializer
        if self.action in ("list", "pending_approvals"):
            return PaymentRequestListSerializer
        return PaymentRequestDetailSerializer

    def _detail(self, pr, status_code=status.HTTP_200_OK):
        pr = self.get_queryset().prefetch_related("documents__uploaded_by").get(pk=pr.pk)
        return Response(PaymentRequestDetailSerializer(pr, context={"request": self.request}).data, status=status_code)

    @extend_schema(
        request={
            "application/json": PaymentRequestWriteSerializer,
            "multipart/form-data": PaymentRequestWriteSerializer,
        },
        responses={201: PaymentRequestDetailSerializer},
        description="Create a DRAFT request. With multipart/form-data you may attach files in `documents`.",
    )
    def create(self, request, *args, **kwargs):
        serializer = self.get_serializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        data = dict(serializer.validated_data)
        data.pop("version", None)
        pr = workflow.create_request(request.user, data, documents=request.FILES.getlist("documents"))
        return self._detail(pr, status.HTTP_201_CREATED)

    @extend_schema(
        request=PaymentRequestWriteSerializer,
        responses=PaymentRequestDetailSerializer,
        description="Edit a DRAFT request (creator only). Send `version` for optimistic locking.",
    )
    def update(self, request, *args, **kwargs):
        partial = kwargs.pop("partial", False)
        instance = self.get_object()
        serializer = self.get_serializer(instance, data=request.data, partial=partial)
        serializer.is_valid(raise_exception=True)
        data = dict(serializer.validated_data)
        version = data.pop("version", None)
        pr = workflow.update_draft(instance.pk, request.user, data, expected_version=version)
        return self._detail(pr)

    def _run(self, request, name, serializer_class, remarks_field="remarks", extra_fields=()):
        pr = self.get_object()
        serializer = serializer_class(data=request.data)
        serializer.is_valid(raise_exception=True)
        data = serializer.validated_data
        remarks = data.get(remarks_field) or data.get("remarks") or ""
        extra = {f: data.get(f) for f in extra_fields}
        pr = workflow.transition(
            pr.pk, name, request.user, remarks=remarks, expected_version=data.get("version"), extra=extra
        )
        return self._detail(pr)

    @extend_schema(request=WorkflowActionSerializer, responses=PaymentRequestDetailSerializer)
    @action(detail=True, methods=["post"])
    def submit(self, request, pk=None):
        """Maker submits a DRAFT for approval -> PENDING_APPROVAL."""
        return self._run(request, "submit", WorkflowActionSerializer)

    @extend_schema(request=WorkflowActionSerializer, responses=PaymentRequestDetailSerializer)
    @action(detail=True, methods=["post"])
    def approve(self, request, pk=None):
        """Checker approves -> APPROVED. Not allowed on your own request."""
        return self._run(request, "approve", WorkflowActionSerializer)

    @extend_schema(request=RejectSerializer, responses=PaymentRequestDetailSerializer)
    @action(detail=True, methods=["post"])
    def reject(self, request, pk=None):
        """Checker rejects -> REJECTED. A reason is mandatory."""
        return self._run(request, "reject", RejectSerializer, remarks_field="reason")

    @extend_schema(request=WorkflowActionSerializer, responses=PaymentRequestDetailSerializer)
    @action(detail=True, methods=["post"])
    def process(self, request, pk=None):
        """Finance starts processing an APPROVED request -> PROCESSING."""
        return self._run(request, "process", WorkflowActionSerializer)

    @extend_schema(request=MarkPaidSerializer, responses=PaymentRequestDetailSerializer)
    @action(detail=True, methods=["post"], url_path="mark-paid")
    def mark_paid(self, request, pk=None):
        """Finance marks a PROCESSING payment as completed -> PAID."""
        return self._run(
            request, "mark_paid", MarkPaidSerializer, extra_fields=("transaction_reference", "payment_date")
        )

    @extend_schema(request=CancelSerializer, responses=PaymentRequestDetailSerializer)
    @action(detail=True, methods=["post"])
    def cancel(self, request, pk=None):
        """Maker cancels a DRAFT request -> CANCELLED."""
        return self._run(request, "cancel", CancelSerializer, remarks_field="reason")

    @extend_schema(responses=PaymentRequestListSerializer(many=True))
    @action(detail=False, methods=["get"], url_path="pending-approvals")
    def pending_approvals(self, request):
        """Requests waiting for the current user's decision (own requests excluded)."""
        qs = (
            self.filter_queryset(self.get_queryset())
            .filter(status=PaymentStatus.PENDING_APPROVAL)
            .exclude(created_by=request.user)
        )
        page = self.paginate_queryset(qs)
        return self.get_paginated_response(PaymentRequestListSerializer(page, many=True).data)

    @extend_schema(responses=OpenApiResponse(description="Status graph and permission required for each action"))
    @action(detail=False, methods=["get"], url_path="workflow")
    def workflow_definition(self, request):
        return Response(
            {
                "statuses": [{"code": c, "label": label} for c, label in PaymentStatus.choices],
                "transitions": [
                    {"action": t.name, "from": t.source, "to": t.target, "permission": t.permission}
                    for t in workflow.TRANSITIONS.values()
                ],
                "terminal_statuses": sorted(workflow.TERMINAL_STATUSES),
            }
        )

    @extend_schema(responses=OpenApiResponse(description="Status history, approval decisions and audit trail"))
    @action(detail=True, methods=["get"])
    def history(self, request, pk=None):
        pr = self.get_object()
        audit = AuditLog.objects.filter(entity_type=PaymentRequest._meta.label, object_id=str(pr.pk))
        return Response(
            {
                "reference_no": pr.reference_no,
                "status_history": StatusHistorySerializer(
                    pr.status_history.select_related("changed_by"), many=True
                ).data,
                "approvals": ApprovalRecordSerializer(pr.approvals.select_related("approver"), many=True).data,
                "audit_trail": AuditLogSerializer(audit.order_by("created_at", "id"), many=True).data,
            }
        )

    @extend_schema(methods=["GET"], responses=PaymentDocumentSerializer(many=True))
    @extend_schema(
        methods=["POST"],
        request={"multipart/form-data": DocumentUploadSerializer},
        responses={201: PaymentDocumentSerializer},
    )
    @action(detail=True, methods=["get", "post"], parser_classes=[MultiPartParser, FormParser])
    def documents(self, request, pk=None):
        pr = self.get_object()
        if request.method == "GET":
            docs = pr.documents.select_related("uploaded_by")
            return Response(PaymentDocumentSerializer(docs, many=True, context={"request": request}).data)
        if not request.user.has_app_perm("payments.update"):
            raise PermissionDenied("Missing permission: payments.update")
        serializer = DocumentUploadSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        doc = workflow.add_document(
            pr, request.user, serializer.validated_data["file"], serializer.validated_data.get("description", "")
        )
        return Response(
            PaymentDocumentSerializer(doc, context={"request": request}).data, status=status.HTTP_201_CREATED
        )

    @extend_schema(request=None, responses={204: None})
    @action(detail=True, methods=["delete"], url_path=r"documents/(?P<document_id>\d+)")
    def delete_document(self, request, pk=None, document_id=None):
        workflow.remove_document(self.get_object(), request.user, document_id)
        return Response(status=status.HTTP_204_NO_CONTENT)
