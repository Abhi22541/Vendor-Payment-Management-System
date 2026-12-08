"""Domain exceptions and a uniform API error envelope."""

from django.core.exceptions import PermissionDenied as DjangoPermissionDenied
from django.core.exceptions import ValidationError as DjangoValidationError
from django.db import IntegrityError
from rest_framework import status
from rest_framework.exceptions import APIException, ValidationError
from rest_framework.views import exception_handler


class BusinessRuleViolation(APIException):
    """A request that is well-formed but breaks a business rule."""

    status_code = status.HTTP_400_BAD_REQUEST
    default_detail = "The operation violates a business rule."
    default_code = "business_rule_violation"


class InvalidStatusTransition(APIException):
    status_code = status.HTTP_409_CONFLICT
    default_detail = "This status change is not allowed."
    default_code = "invalid_status_transition"


class ConcurrentModification(APIException):
    status_code = status.HTTP_409_CONFLICT
    default_detail = "The record was modified by another user. Reload and try again."
    default_code = "concurrent_modification"


def api_exception_handler(exc, context):
    if isinstance(exc, DjangoValidationError):
        exc = ValidationError(exc.message_dict if hasattr(exc, "message_dict") else exc.messages)
    elif isinstance(exc, DjangoPermissionDenied):
        from rest_framework.exceptions import PermissionDenied

        exc = PermissionDenied(str(exc) or None)
    elif isinstance(exc, IntegrityError):
        exc = ConcurrentModification("The operation conflicts with existing data (possibly a concurrent request).")

    response = exception_handler(exc, context)
    if response is None:
        return None

    code = getattr(exc, "default_code", "error")
    if hasattr(exc, "get_codes"):
        codes = exc.get_codes()
        if isinstance(codes, str):
            code = codes
    data = response.data
    if isinstance(data, dict) and "detail" in data and len(data) == 1:
        message, errors = str(data["detail"]), None
    else:
        message, errors = "Validation failed." if response.status_code == 400 else "Request failed.", data
    response.data = {"success": False, "error": {"code": code, "message": message, "details": errors}}
    return response
