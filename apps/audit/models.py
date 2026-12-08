from django.conf import settings
from django.db import models


class AuditLog(models.Model):
    """Append-only record of user activity and data changes."""

    class Action(models.TextChoices):
        CREATE = "CREATE", "Create"
        UPDATE = "UPDATE", "Update"
        DELETE = "DELETE", "Delete"
        STATUS_CHANGE = "STATUS_CHANGE", "Status change"
        APPROVE = "APPROVE", "Approve"
        REJECT = "REJECT", "Reject"
        UPLOAD = "UPLOAD", "Document upload"
        LOGIN = "LOGIN", "Login"
        LOGIN_FAILED = "LOGIN_FAILED", "Login failed"
        LOGOUT = "LOGOUT", "Logout"
        REGISTER = "REGISTER", "Register"
        EMAIL_VERIFIED = "EMAIL_VERIFIED", "Email verified"
        PASSWORD_CHANGE = "PASSWORD_CHANGE", "Password change"
        PASSWORD_RESET = "PASSWORD_RESET", "Password reset"
        PERMISSION_CHANGE = "PERMISSION_CHANGE", "Permission change"
        EXPORT = "EXPORT", "Export"

    actor = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, blank=True, related_name="audit_logs"
    )
    actor_email = models.EmailField(blank=True)
    action = models.CharField(max_length=30, choices=Action.choices, db_index=True)
    entity_type = models.CharField(max_length=60, db_index=True)
    object_id = models.CharField(max_length=64, blank=True, db_index=True)
    object_repr = models.CharField(max_length=255, blank=True)
    changes = models.JSONField(default=dict, blank=True, help_text='{"field": {"old": ..., "new": ...}}')
    message = models.CharField(max_length=500, blank=True)
    ip_address = models.GenericIPAddressField(null=True, blank=True)
    user_agent = models.CharField(max_length=255, blank=True)
    created_at = models.DateTimeField(auto_now_add=True, db_index=True)

    class Meta:
        ordering = ["-created_at", "-id"]
        indexes = [models.Index(fields=["entity_type", "object_id"])]

    def __str__(self):
        return f"{self.actor_email or 'system'} {self.action} {self.entity_type}#{self.object_id}"
