from rest_framework import serializers

from .models import Vendor


class VendorSerializer(serializers.ModelSerializer):
    created_by_email = serializers.EmailField(source="created_by.email", read_only=True, default=None)
    masked_account_number = serializers.CharField(read_only=True)

    class Meta:
        model = Vendor
        fields = [
            "id",
            "code",
            "name",
            "contact_person",
            "email",
            "phone",
            "address",
            "city",
            "state",
            "country",
            "postal_code",
            "tax_id",
            "pan",
            "bank_name",
            "bank_account_name",
            "bank_account_number",
            "masked_account_number",
            "ifsc_code",
            "upi_id",
            "payment_terms_days",
            "is_active",
            "deactivated_at",
            "deactivation_reason",
            "created_by",
            "created_by_email",
            "created_at",
            "updated_at",
        ]
        read_only_fields = [
            "code",
            "is_active",
            "deactivated_at",
            "deactivation_reason",
            "created_by",
            "created_at",
            "updated_at",
        ]
        extra_kwargs = {"bank_account_number": {"write_only": True}}

    def validate_tax_id(self, value):
        return value.strip().upper()

    def validate_pan(self, value):
        return value.strip().upper()

    def validate_ifsc_code(self, value):
        return value.strip().upper()

    def validate_name(self, value):
        qs = Vendor.objects.filter(name__iexact=value.strip())
        if self.instance:
            qs = qs.exclude(pk=self.instance.pk)
        if qs.exists():
            raise serializers.ValidationError("A vendor with this name already exists.")
        return value.strip()


class VendorMiniSerializer(serializers.ModelSerializer):
    class Meta:
        model = Vendor
        fields = ["id", "code", "name", "is_active"]


class VendorStatusSerializer(serializers.Serializer):
    reason = serializers.CharField(required=False, allow_blank=True, max_length=255)
