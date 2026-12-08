from drf_spectacular.types import OpenApiTypes
from drf_spectacular.utils import OpenApiParameter, extend_schema
from rest_framework.exceptions import PermissionDenied, ValidationError
from rest_framework.response import Response
from rest_framework.views import APIView

from apps.audit.models import AuditLog
from apps.audit.services import log_action
from apps.core.permissions import HasModulePermission
from apps.core.utils import money_json, quantize_money

from . import services
from .exporters import export_rows

COMMON_PARAMS = [
    OpenApiParameter("date_from", OpenApiTypes.DATE, description="YYYY-MM-DD (inclusive)"),
    OpenApiParameter("date_to", OpenApiTypes.DATE, description="YYYY-MM-DD (inclusive)"),
    OpenApiParameter("date_field", str, enum=list(services.DATE_FIELDS), description="Date used for filtering"),
    OpenApiParameter("vendor", int),
    OpenApiParameter("status", str, description="Comma separated statuses"),
    OpenApiParameter("payment_method", str),
]
EXPORT_PARAM = OpenApiParameter("export", str, enum=["csv", "xlsx"], description="Download instead of JSON")


class BaseReportView(APIView):
    permission_classes = [HasModulePermission]
    permission_module = "reports"
    permission_activity = "view"
    report_name = "report"

    def get_rows(self, qs, date_field):
        raise NotImplementedError

    columns: list[tuple[str, str]] = []

    def get(self, request):
        qs, date_field, date_from, date_to = services.scoped_queryset(request.user, request.query_params)
        rows = self.get_rows(qs, date_field)
        fmt = request.query_params.get("export")
        if fmt:
            if fmt not in ("csv", "xlsx"):
                raise ValidationError({"export": "Use csv or xlsx."})
            if not request.user.has_app_perm("reports.export"):
                raise PermissionDenied("Missing permission: reports.export")
            log_action(
                request.user,
                AuditLog.Action.EXPORT,
                entity_type="report",
                object_id=self.report_name,
                message=f"{self.report_name} exported as {fmt} ({request.query_params.urlencode()})",
            )
            return export_rows(quantize_money(rows), self.columns, self.report_name, fmt)
        return Response(
            {
                "filters": {"date_field": date_field, "date_from": date_from, "date_to": date_to},
                "results": money_json(rows),
            }
        )


@extend_schema(tags=["Dashboard & Reports"], parameters=COMMON_PARAMS, responses=OpenApiTypes.OBJECT)
class DashboardView(APIView):
    """Headline numbers. Org-wide with ``payments.view_all``, otherwise the user's own requests."""

    def get(self, request):
        qs, date_field, date_from, date_to = services.scoped_queryset(request.user, request.query_params)
        data = services.dashboard(qs)
        user = request.user
        if user.has_app_perm("approvals.approve"):
            data["awaiting_my_approval"] = qs.filter(status="PENDING_APPROVAL").exclude(created_by=user).count()
        if user.has_app_perm("payments.process"):
            data["awaiting_processing"] = qs.filter(status="APPROVED").count()
        scope = "organisation" if user.has_app_perm("payments.view_all") else "own"
        return Response(
            {
                "scope": scope,
                "filters": {"date_field": date_field, "date_from": date_from, "date_to": date_to},
                **money_json(data),
            }
        )


@extend_schema(tags=["Dashboard & Reports"], parameters=COMMON_PARAMS + [EXPORT_PARAM], responses=OpenApiTypes.OBJECT)
class MonthlyReportView(BaseReportView):
    report_name = "monthly_payment_report"
    columns = [
        ("month", "Month"),
        ("total_requests", "Requests"),
        ("approved", "Approved"),
        ("rejected", "Rejected"),
        ("pending", "Pending"),
        ("paid", "Paid"),
        ("requested_amount", "Requested Amount"),
        ("approved_amount", "Approved Amount"),
        ("paid_amount", "Paid Amount"),
    ]

    def get_rows(self, qs, date_field):
        return services.monthly(qs, date_field)


@extend_schema(tags=["Dashboard & Reports"], parameters=COMMON_PARAMS + [EXPORT_PARAM], responses=OpenApiTypes.OBJECT)
class VendorReportView(BaseReportView):
    report_name = "vendor_payment_report"
    columns = [
        ("vendor_code", "Vendor Code"),
        ("vendor_name", "Vendor"),
        ("vendor_active", "Active"),
        ("total_requests", "Requests"),
        ("pending", "Pending"),
        ("approved", "Approved"),
        ("rejected", "Rejected"),
        ("paid", "Paid"),
        ("requested_amount", "Requested Amount"),
        ("approved_amount", "Approved Amount"),
        ("paid_amount", "Paid Amount"),
        ("outstanding_amount", "Outstanding Amount"),
    ]

    def get_rows(self, qs, date_field):
        return services.vendor_wise(qs)


@extend_schema(tags=["Dashboard & Reports"], parameters=COMMON_PARAMS + [EXPORT_PARAM], responses=OpenApiTypes.OBJECT)
class PaymentRegisterView(BaseReportView):
    """Line-level register of payment requests (date-wise filter + export)."""

    report_name = "payment_register"
    columns = services.PAYMENT_EXPORT_COLUMNS

    def get_rows(self, qs, date_field):
        return services.payment_register(qs.select_related("vendor", "created_by", "reviewed_by"))
