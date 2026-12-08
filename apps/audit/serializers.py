from rest_framework import serializers

from .models import AuditLog


class AuditLogSerializer(serializers.ModelSerializer):
    class Meta:
        model = AuditLog
        fields = [
            "id",
            "actor",
            "actor_email",
            "action",
            "entity_type",
            "object_id",
            "object_repr",
            "changes",
            "message",
            "ip_address",
            "user_agent",
            "created_at",
        ]
        read_only_fields = fields
