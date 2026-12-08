import re
import uuid

from django.conf import settings
from django.core.validators import RegexValidator
from django.db import models, transaction

from apps.core.models import TimeStampedModel


class Vendor(TimeStampedModel):
    code = models.CharField(max_length=20, unique=True, editable=False)
    name = models.CharField(max_length=200, db_index=True)
    contact_person = models.CharField(max_length=150, blank=True)
    email = models.EmailField()
    phone = models.CharField(max_length=20, blank=True)
    address = models.TextField(blank=True)
    city = models.CharField(max_length=100, blank=True)
    state = models.CharField(max_length=100, blank=True)
    country = models.CharField(max_length=100, default="India")
    postal_code = models.CharField(max_length=20, blank=True)
    tax_id = models.CharField(
        "GSTIN / Tax ID", max_length=30, blank=True, help_text="GSTIN, VAT or other tax registration number."
    )
    pan = models.CharField(
        "PAN",
        max_length=10,
        blank=True,
        validators=[
            RegexValidator(r"^[A-Z]{5}[0-9]{4}[A-Z]$", "Enter a valid PAN (e.g. ABCDE1234F).", flags=re.IGNORECASE)
        ],
    )
    # Bank details
    bank_name = models.CharField(max_length=150, blank=True)
    bank_account_name = models.CharField(max_length=150, blank=True)
    bank_account_number = models.CharField(max_length=34, blank=True)
    ifsc_code = models.CharField(
        "IFSC / SWIFT",
        max_length=15,
        blank=True,
    )
    upi_id = models.CharField("UPI ID", max_length=100, blank=True)
    payment_terms_days = models.PositiveSmallIntegerField(default=30)

    is_active = models.BooleanField(default=True, db_index=True)
    deactivated_at = models.DateTimeField(null=True, blank=True)
    deactivation_reason = models.CharField(max_length=255, blank=True)
    created_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, related_name="vendors_created"
    )

    class Meta:
        ordering = ["name"]
        constraints = [
            models.UniqueConstraint(fields=["tax_id"], condition=~models.Q(tax_id=""), name="uniq_vendor_tax_id"),
        ]

    def __str__(self):
        return f"{self.name} ({self.code})"

    def save(self, *args, **kwargs):
        if self.code:
            return super().save(*args, **kwargs)
        # derive the code from the PK so two vendors created at once can't collide
        with transaction.atomic():
            self.code = f"TMP-{uuid.uuid4().hex[:12]}"
            super().save(*args, **kwargs)
            self.code = f"VEN-{self.pk:05d}"
            Vendor.objects.filter(pk=self.pk).update(code=self.code)

    @property
    def masked_account_number(self) -> str:
        acc = self.bank_account_number
        return f"{'*' * max(len(acc) - 4, 0)}{acc[-4:]}" if acc else ""
