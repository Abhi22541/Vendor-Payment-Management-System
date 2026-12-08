from django.contrib import admin

from .models import ApprovalRecord, PaymentDocument, PaymentRequest, PaymentStatusHistory


class DocumentInline(admin.TabularInline):
    model = PaymentDocument
    extra = 0
    readonly_fields = ("original_name", "size", "uploaded_by", "uploaded_at")


class StatusHistoryInline(admin.TabularInline):
    model = PaymentStatusHistory
    extra = 0
    can_delete = False
    readonly_fields = ("from_status", "to_status", "changed_by", "remarks", "changed_at")

    def has_add_permission(self, request, obj=None):
        return False


class ApprovalInline(admin.TabularInline):
    model = ApprovalRecord
    extra = 0
    can_delete = False
    readonly_fields = ("decision", "approver", "comments", "amount_at_decision", "decided_at")

    def has_add_permission(self, request, obj=None):
        return False


@admin.register(PaymentRequest)
class PaymentRequestAdmin(admin.ModelAdmin):
    """Read-mostly: status changes must go through the API workflow."""

    list_display = ("reference_no", "vendor", "invoice_number", "amount", "status", "created_by", "created_at")
    list_filter = ("status", "payment_method", "vendor")
    search_fields = ("reference_no", "invoice_number", "vendor__name")
    date_hierarchy = "created_at"
    inlines = [DocumentInline, ApprovalInline, StatusHistoryInline]

    def get_readonly_fields(self, request, obj=None):
        return [f.name for f in PaymentRequest._meta.fields]

    def has_add_permission(self, request):
        return False

    def has_delete_permission(self, request, obj=None):
        return False
