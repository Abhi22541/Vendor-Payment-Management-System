import os
import uuid
from decimal import Decimal

from django.conf import settings
from django.core.validators import MinValueValidator
from django.db import models
from django.utils import timezone

from apps.core.models import TimeStampedModel


class PaymentStatus(models.TextChoices):
    DRAFT = "DRAFT", "Draft"
    PENDING_APPROVAL = "PENDING_APPROVAL", "Pending Approval"
    APPROVED = "APPROVED", "Approved"
    REJECTED = "REJECTED", "Rejected"
    PROCESSING = "PROCESSING", "Processing"
    PAID = "PAID", "Paid"
    CANCELLED = "CANCELLED", "Cancelled"


class PaymentMethod(models.TextChoices):
    BANK_TRANSFER = "BANK_TRANSFER", "Bank Transfer (NEFT/RTGS/IMPS)"
    CHEQUE = "CHEQUE", "Cheque"
    UPI = "UPI", "UPI"
    CARD = "CARD", "Corporate Card"
    CASH = "CASH", "Cash"
    WIRE = "WIRE", "International Wire"


# Requests in these states no longer "hold" their invoice number, so the same
# invoice can be raised again (e.g. after a rejection is fixed).
INVOICE_RELEASED_STATUSES = [PaymentStatus.REJECTED, PaymentStatus.CANCELLED]


class PaymentRequest(TimeStampedModel):
    reference_no = models.CharField(max_length=30, unique=True, editable=False)
    vendor = models.ForeignKey("vendors.Vendor", on_delete=models.PROTECT, related_name="payment_requests")
    created_by = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="payment_requests")

    # Invoice
    invoice_number = models.CharField(max_length=60)
    invoice_date = models.DateField()
    invoice_amount = models.DecimalField(
        max_digits=14, decimal_places=2, validators=[MinValueValidator(Decimal("0.01"))]
    )
    due_date = models.DateField(null=True, blank=True)

    # Payment
    amount = models.DecimalField(max_digits=14, decimal_places=2, validators=[MinValueValidator(Decimal("0.01"))])
    currency = models.CharField(max_length=3, default="INR")
    payment_method = models.CharField(max_length=20, choices=PaymentMethod.choices)
    description = models.TextField(blank=True)

    status = models.CharField(max_length=20, choices=PaymentStatus.choices, default=PaymentStatus.DRAFT, db_index=True)
    # bumped on every write, used for optimistic locking
    version = models.PositiveIntegerField(default=1)

    submitted_at = models.DateTimeField(null=True, blank=True)
    reviewed_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.PROTECT, null=True, blank=True, related_name="+"
    )
    reviewed_at = models.DateTimeField(null=True, blank=True)
    rejection_reason = models.TextField(blank=True)
    processed_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.PROTECT, null=True, blank=True, related_name="+"
    )
    processing_started_at = models.DateTimeField(null=True, blank=True)
    paid_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.PROTECT, null=True, blank=True, related_name="+"
    )
    paid_at = models.DateTimeField(null=True, blank=True)
    payment_date = models.DateField(null=True, blank=True)
    transaction_reference = models.CharField(max_length=100, blank=True)
    cancelled_at = models.DateTimeField(null=True, blank=True)
    cancellation_reason = models.CharField(max_length=255, blank=True)

    class Meta:
        ordering = ["-created_at", "-id"]
        indexes = [
            models.Index(fields=["status", "created_at"]),
            models.Index(fields=["vendor", "status"]),
            models.Index(fields=["created_by", "status"]),
        ]
        constraints = [
            # Duplicate-invoice protection at the database level.
            models.UniqueConstraint(
                fields=["vendor", "invoice_number"],
                condition=~models.Q(status__in=INVOICE_RELEASED_STATUSES),
                name="uniq_active_invoice_per_vendor",
            ),
            models.CheckConstraint(condition=models.Q(amount__gt=0), name="payment_amount_positive"),
            models.CheckConstraint(
                condition=models.Q(amount__lte=models.F("invoice_amount")), name="payment_amount_lte_invoice"
            ),
        ]

    def __str__(self):
        return self.reference_no

    def save(self, *args, **kwargs):
        if not self.reference_no:
            self.reference_no = f"PR-{timezone.now():%Y%m}-{uuid.uuid4().hex[:8].upper()}"
        super().save(*args, **kwargs)


def document_upload_path(instance, filename):
    ext = os.path.splitext(filename)[1].lower()
    return f"payment_documents/{timezone.now():%Y/%m}/{uuid.uuid4().hex}{ext}"


class PaymentDocument(models.Model):
    payment_request = models.ForeignKey(PaymentRequest, on_delete=models.CASCADE, related_name="documents")
    file = models.FileField(upload_to=document_upload_path)
    original_name = models.CharField(max_length=255)
    content_type = models.CharField(max_length=100, blank=True)
    size = models.PositiveIntegerField(default=0)
    description = models.CharField(max_length=255, blank=True)
    uploaded_by = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="+")
    uploaded_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["uploaded_at"]

    def __str__(self):
        return self.original_name


class PaymentStatusHistory(models.Model):
    """Every status transition of a payment request (immutable)."""

    payment_request = models.ForeignKey(PaymentRequest, on_delete=models.CASCADE, related_name="status_history")
    from_status = models.CharField(max_length=20, choices=PaymentStatus.choices, blank=True)
    to_status = models.CharField(max_length=20, choices=PaymentStatus.choices)
    changed_by = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="+")
    remarks = models.TextField(blank=True)
    changed_at = models.DateTimeField(auto_now_add=True, db_index=True)

    class Meta:
        ordering = ["changed_at", "id"]
        verbose_name_plural = "payment status history"

    def __str__(self):
        return f"{self.payment_request} {self.from_status or '-'} -> {self.to_status}"


class ApprovalRecord(models.Model):
    """Manager decision on a request. Unique per request, so a second approval fails at DB level."""

    class Decision(models.TextChoices):
        APPROVED = "APPROVED", "Approved"
        REJECTED = "REJECTED", "Rejected"

    payment_request = models.ForeignKey(PaymentRequest, on_delete=models.CASCADE, related_name="approvals")
    decision = models.CharField(max_length=10, choices=Decision.choices)
    approver = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="approval_records")
    comments = models.TextField(blank=True)
    amount_at_decision = models.DecimalField(max_digits=14, decimal_places=2)
    decided_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["decided_at"]
        constraints = [
            models.UniqueConstraint(fields=["payment_request"], name="one_decision_per_payment_request"),
        ]

    def __str__(self):
        return f"{self.payment_request} {self.decision} by {self.approver}"
