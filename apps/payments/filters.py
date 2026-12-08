import django_filters

from .models import PaymentMethod, PaymentRequest, PaymentStatus


class CharInFilter(django_filters.BaseInFilter, django_filters.CharFilter):
    pass


class PaymentRequestFilter(django_filters.FilterSet):
    status = CharInFilter(
        field_name="status", lookup_expr="in", help_text=f"Comma separated: {', '.join(PaymentStatus.values)}"
    )
    payment_method = django_filters.ChoiceFilter(choices=PaymentMethod.choices)
    vendor = django_filters.NumberFilter(field_name="vendor_id")
    created_by = django_filters.NumberFilter(field_name="created_by_id")
    mine = django_filters.BooleanFilter(method="filter_mine", help_text="Only my own requests")
    amount_min = django_filters.NumberFilter(field_name="amount", lookup_expr="gte")
    amount_max = django_filters.NumberFilter(field_name="amount", lookup_expr="lte")
    date_from = django_filters.DateFilter(field_name="created_at", lookup_expr="date__gte")
    date_to = django_filters.DateFilter(field_name="created_at", lookup_expr="date__lte")
    invoice_date_from = django_filters.DateFilter(field_name="invoice_date", lookup_expr="gte")
    invoice_date_to = django_filters.DateFilter(field_name="invoice_date", lookup_expr="lte")

    class Meta:
        model = PaymentRequest
        fields = ["currency"]

    def filter_mine(self, queryset, name, value):
        return (
            queryset.filter(created_by=self.request.user) if value else queryset.exclude(created_by=self.request.user)
        )
