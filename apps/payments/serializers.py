from django.conf import settings
from django.utils import timezone
from rest_framework import serializers

from apps.vendors.models import Vendor
from apps.vendors.serializers import VendorMiniSerializer

from .models import (
    INVOICE_RELEASED_STATUSES,
    ApprovalRecord,
    PaymentDocument,
    PaymentRequest,
    PaymentStatusHistory,
)
from .workflow import available_actions


class UserMiniSerializer(serializers.Serializer):
    id = serializers.IntegerField()
    email = serializers.EmailField()
    name = serializers.SerializerMethodField()

    def get_name(self, obj) -> str:
        return obj.get_full_name() or obj.email


class PaymentDocumentSerializer(serializers.ModelSerializer):
    uploaded_by = UserMiniSerializer(read_only=True)

    class Meta:
        model = PaymentDocument
        fields = ["id", "file", "original_name", "content_type", "size", "description", "uploaded_by", "uploaded_at"]
        read_only_fields = fields


class DocumentUploadSerializer(serializers.Serializer):
    file = serializers.FileField()
    description = serializers.CharField(required=False, allow_blank=True, max_length=255)


class PaymentRequestListSerializer(serializers.ModelSerializer):
    vendor = VendorMiniSerializer(read_only=True)
    created_by = UserMiniSerializer(read_only=True)
    status_display = serializers.CharField(source="get_status_display", read_only=True)

    class Meta:
        model = PaymentRequest
        fields = [
            "id",
            "reference_no",
            "vendor",
            "invoice_number",
            "invoice_date",
            "amount",
            "currency",
            "payment_method",
            "status",
            "status_display",
            "created_by",
            "created_at",
            "submitted_at",
            "version",
        ]


class PaymentRequestDetailSerializer(PaymentRequestListSerializer):
    reviewed_by = UserMiniSerializer(read_only=True)
    processed_by = UserMiniSerializer(read_only=True)
    paid_by = UserMiniSerializer(read_only=True)
    documents = PaymentDocumentSerializer(many=True, read_only=True)
    payment_method_display = serializers.CharField(source="get_payment_method_display", read_only=True)
    available_actions = serializers.SerializerMethodField()

    class Meta(PaymentRequestListSerializer.Meta):
        fields = PaymentRequestListSerializer.Meta.fields + [
            "invoice_amount",
            "due_date",
            "payment_method_display",
            "description",
            "reviewed_by",
            "reviewed_at",
            "rejection_reason",
            "processed_by",
            "processing_started_at",
            "paid_by",
            "paid_at",
            "payment_date",
            "transaction_reference",
            "cancelled_at",
            "cancellation_reason",
            "documents",
            "available_actions",
            "updated_at",
        ]

    def get_available_actions(self, obj) -> list[str]:
        request = self.context.get("request")
        return available_actions(obj, request.user) if request else []


class PaymentRequestWriteSerializer(serializers.ModelSerializer):
    vendor = serializers.PrimaryKeyRelatedField(queryset=Vendor.objects.all())
    version = serializers.IntegerField(
        required=False,
        write_only=True,
        help_text="Optimistic lock: the version you last read. Rejected with 409 if stale.",
    )

    class Meta:
        model = PaymentRequest
        fields = [
            "vendor",
            "invoice_number",
            "invoice_date",
            "invoice_amount",
            "due_date",
            "amount",
            "currency",
            "payment_method",
            "description",
            "version",
        ]
        extra_kwargs = {"currency": {"required": False}}

    def validate_vendor(self, vendor):
        if not vendor.is_active:
            raise serializers.ValidationError(f"Vendor '{vendor.name}' is inactive. Payment requests are blocked.")
        return vendor

    def validate_invoice_number(self, value):
        return value.strip()

    def validate_invoice_date(self, value):
        if value > timezone.localdate():
            raise serializers.ValidationError("Invoice date cannot be in the future.")
        return value

    def validate_currency(self, value):
        return value.upper()

    def validate(self, attrs):
        inst = self.instance

        def get(field):
            return attrs.get(field, getattr(inst, field, None) if inst else None)

        amount, invoice_amount = get("amount"), get("invoice_amount")
        if amount is not None and invoice_amount is not None and amount > invoice_amount:
            raise serializers.ValidationError({"amount": "Payment amount cannot exceed the invoice amount."})
        due_date, invoice_date = get("due_date"), get("invoice_date")
        if due_date and invoice_date and due_date < invoice_date:
            raise serializers.ValidationError({"due_date": "Due date cannot be before the invoice date."})

        vendor, invoice_number = get("vendor"), get("invoice_number")
        if vendor and invoice_number:
            dupes = PaymentRequest.objects.filter(vendor=vendor, invoice_number__iexact=invoice_number).exclude(
                status__in=INVOICE_RELEASED_STATUSES
            )
            if inst:
                dupes = dupes.exclude(pk=inst.pk)
            dupe = dupes.first()
            if dupe:
                raise serializers.ValidationError(
                    {"invoice_number": f"Invoice already has an active payment request ({dupe.reference_no})."}
                )
        if not inst:
            attrs.setdefault("currency", settings.DEFAULT_CURRENCY)
        return attrs


class WorkflowActionSerializer(serializers.Serializer):
    remarks = serializers.CharField(required=False, allow_blank=True, max_length=1000)
    version = serializers.IntegerField(required=False, help_text="Optimistic lock: version you last read.")


class RejectSerializer(WorkflowActionSerializer):
    reason = serializers.CharField(min_length=5, max_length=1000)


class CancelSerializer(WorkflowActionSerializer):
    reason = serializers.CharField(required=False, allow_blank=True, max_length=255)


class MarkPaidSerializer(WorkflowActionSerializer):
    transaction_reference = serializers.CharField(max_length=100)
    payment_date = serializers.DateField(required=False)


class StatusHistorySerializer(serializers.ModelSerializer):
    changed_by = UserMiniSerializer(read_only=True)

    class Meta:
        model = PaymentStatusHistory
        fields = ["id", "from_status", "to_status", "changed_by", "remarks", "changed_at"]


class ApprovalRecordSerializer(serializers.ModelSerializer):
    approver = UserMiniSerializer(read_only=True)

    class Meta:
        model = ApprovalRecord
        fields = ["id", "decision", "approver", "comments", "amount_at_decision", "decided_at"]
