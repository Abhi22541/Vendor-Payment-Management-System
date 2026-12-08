import datetime
import decimal

from django.db import models

from apps.core.middleware import get_client_ip, get_current_request, get_user_agent

from .models import AuditLog


def _jsonable(value):
    if isinstance(value, (datetime.date, datetime.datetime)):
        return value.isoformat()
    if isinstance(value, decimal.Decimal):
        return str(value)
    if isinstance(value, models.Model):
        return str(value.pk)
    if hasattr(value, "name") and hasattr(value, "url"):  # FieldFile
        return value.name
    return value


def snapshot(instance, fields=None) -> dict:
    """Capture concrete field values of a model instance."""
    data = {}
    for field in instance._meta.concrete_fields:
        if fields and field.name not in fields:
            continue
        data[field.name] = _jsonable(getattr(instance, field.attname))
    return data


def diff(before: dict, after: dict, ignore=("updated_at", "version")) -> dict:
    return {
        key: {"old": before.get(key), "new": after.get(key)}
        for key in after
        if key not in ignore and before.get(key) != after.get(key)
    }


def log_action(actor, action, instance=None, *, entity_type=None, object_id=None, changes=None, message=""):
    request = get_current_request()
    user = actor if getattr(actor, "is_authenticated", False) else None
    # runs inside the caller's transaction, so the change and its log row commit together
    return AuditLog.objects.create(
        actor=user,
        actor_email=getattr(user, "email", "") or "",
        action=action,
        entity_type=entity_type or (instance._meta.label if instance is not None else ""),
        object_id=str(object_id if object_id is not None else getattr(instance, "pk", "") or ""),
        object_repr=str(instance)[:255] if instance is not None else "",
        changes=changes or {},
        message=message[:500],
        ip_address=get_client_ip(request),
        user_agent=get_user_agent(request),
    )
