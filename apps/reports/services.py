from datetime import date

from django.db.models import Count, DecimalField, Q, Sum, Value
from django.db.models.functions import Coalesce, TruncMonth
from rest_framework.exceptions import ValidationError

from apps.payments.models import PaymentRequest, PaymentStatus

S = PaymentStatus
DATE_FIELDS = {
    "created_at": "created_at__date",
    "submitted_at": "submitted_at__date",
    "paid_at": "paid_at__date",
    "invoice_date": "invoice_date",
}
ZERO = Value(0, output_field=DecimalField(max_digits=16, decimal_places=2))


def _sum(**flt):
    return Coalesce(Sum("amount", filter=Q(**flt) if flt else None), ZERO)


def _parse_date(value, name):
    if not value:
        return None
    try:
        return date.fromisoformat(value)
    except ValueError as exc:
        raise ValidationError({name: "Use YYYY-MM-DD."}) from exc


def scoped_queryset(user, params) -> tuple:
    """Payment requests visible to ``user`` and filtered by the query params."""
    qs = PaymentRequest.objects.all()
    if not user.has_app_perm("payments.view_all"):
        qs = qs.filter(created_by=user)

    date_field = params.get("date_field", "created_at")
    if date_field not in DATE_FIELDS:
        raise ValidationError({"date_field": f"Choose one of: {', '.join(DATE_FIELDS)}"})
    lookup = DATE_FIELDS[date_field]
    date_from = _parse_date(params.get("date_from"), "date_from")
    date_to = _parse_date(params.get("date_to"), "date_to")
    if date_from and date_to and date_from > date_to:
        raise ValidationError({"date_to": "date_to must be on or after date_from."})
    if date_from:
        qs = qs.filter(**{f"{lookup}__gte": date_from})
    if date_to:
        qs = qs.filter(**{f"{lookup}__lte": date_to})
    if params.get("vendor"):
        qs = qs.filter(vendor_id=params["vendor"])
    if params.get("status"):
        qs = qs.filter(status__in=params["status"].split(","))
    if params.get("payment_method"):
        qs = qs.filter(payment_method=params["payment_method"])
    return qs, date_field, date_from, date_to


def dashboard(qs) -> dict:
    agg = qs.aggregate(
        total_requests=Count("id"),
        draft=Count("id", filter=Q(status=S.DRAFT)),
        pending_approval=Count("id", filter=Q(status=S.PENDING_APPROVAL)),
        approved=Count("id", filter=Q(status=S.APPROVED)),
        rejected=Count("id", filter=Q(status=S.REJECTED)),
        processing=Count("id", filter=Q(status=S.PROCESSING)),
        paid=Count("id", filter=Q(status=S.PAID)),
        cancelled=Count("id", filter=Q(status=S.CANCELLED)),
        total_amount=_sum(status__in=[S.PENDING_APPROVAL, S.APPROVED, S.PROCESSING, S.PAID]),
        pending_amount=_sum(status=S.PENDING_APPROVAL),
        approved_amount=_sum(status__in=[S.APPROVED, S.PROCESSING, S.PAID]),
        rejected_amount=_sum(status=S.REJECTED),
        paid_amount=_sum(status=S.PAID),
        awaiting_payment_amount=_sum(status__in=[S.APPROVED, S.PROCESSING]),
    )
    counts = {k: agg.pop(k) for k in list(agg) if not k.endswith("_amount")}
    return {"counts": counts, "amounts": agg}


def monthly(qs, date_field: str) -> list[dict]:
    month_expr = TruncMonth(date_field)
    rows = (
        qs.annotate(month=month_expr)
        .values("month")
        .annotate(
            total_requests=Count("id"),
            approved=Count("id", filter=Q(status__in=[S.APPROVED, S.PROCESSING, S.PAID])),
            rejected=Count("id", filter=Q(status=S.REJECTED)),
            pending=Count("id", filter=Q(status=S.PENDING_APPROVAL)),
            paid=Count("id", filter=Q(status=S.PAID)),
            requested_amount=_sum(),
            approved_amount=_sum(status__in=[S.APPROVED, S.PROCESSING, S.PAID]),
            paid_amount=_sum(status=S.PAID),
        )
        .order_by("month")
    )
    out = []
    for row in rows:
        if row["month"] is None:
            continue
        month = row.pop("month")
        out.append({"month": f"{month:%Y-%m}", **row})
    return out


def vendor_wise(qs) -> list[dict]:
    rows = (
        qs.values("vendor_id", "vendor__code", "vendor__name", "vendor__is_active")
        .annotate(
            total_requests=Count("id"),
            pending=Count("id", filter=Q(status=S.PENDING_APPROVAL)),
            approved=Count("id", filter=Q(status__in=[S.APPROVED, S.PROCESSING, S.PAID])),
            rejected=Count("id", filter=Q(status=S.REJECTED)),
            paid=Count("id", filter=Q(status=S.PAID)),
            requested_amount=_sum(),
            approved_amount=_sum(status__in=[S.APPROVED, S.PROCESSING, S.PAID]),
            paid_amount=_sum(status=S.PAID),
            outstanding_amount=_sum(status__in=[S.PENDING_APPROVAL, S.APPROVED, S.PROCESSING]),
        )
        .order_by("-requested_amount")
    )
    return [
        {
            "vendor_id": r.pop("vendor_id"),
            "vendor_code": r.pop("vendor__code"),
            "vendor_name": r.pop("vendor__name"),
            "vendor_active": r.pop("vendor__is_active"),
            **r,
        }
        for r in rows
    ]


PAYMENT_EXPORT_COLUMNS = [
    ("reference_no", "Reference"),
    ("vendor__code", "Vendor Code"),
    ("vendor__name", "Vendor"),
    ("invoice_number", "Invoice No"),
    ("invoice_date", "Invoice Date"),
    ("invoice_amount", "Invoice Amount"),
    ("amount", "Payment Amount"),
    ("currency", "Currency"),
    ("payment_method", "Method"),
    ("status", "Status"),
    ("created_by__email", "Requested By"),
    ("created_at", "Created At"),
    ("submitted_at", "Submitted At"),
    ("reviewed_by__email", "Reviewed By"),
    ("reviewed_at", "Reviewed At"),
    ("rejection_reason", "Rejection Reason"),
    ("paid_at", "Paid At"),
    ("transaction_reference", "Transaction Ref"),
]


def payment_register(qs) -> list[dict]:
    keys = [k for k, _ in PAYMENT_EXPORT_COLUMNS]
    return list(qs.order_by("created_at").values(*keys))
