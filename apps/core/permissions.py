"""
Module/activity permission check.

A view sets `permission_module = "payments"`; the DRF action is mapped to an
activity, so `create` becomes `payments.create`. Views can override the
mapping with `permission_action_map`.
"""

from rest_framework.permissions import BasePermission

DEFAULT_ACTION_MAP = {
    "list": "view",
    "retrieve": "view",
    "create": "create",
    "update": "update",
    "partial_update": "update",
    "destroy": "delete",
}


class HasModulePermission(BasePermission):
    message = "You do not have permission to perform this action."

    def get_required_permission(self, request, view) -> str | None:
        module = getattr(view, "permission_module", None)
        if module is None:
            return None
        action = getattr(view, "action", None)
        custom_map = getattr(view, "permission_action_map", {}) or {}
        if action in custom_map:
            activity = custom_map[action]
        elif action in DEFAULT_ACTION_MAP:
            activity = DEFAULT_ACTION_MAP[action]
        elif action is None:
            # Plain APIView: use the class-level activity or map HTTP method.
            activity = getattr(view, "permission_activity", None) or (
                "view" if request.method in ("GET", "HEAD", "OPTIONS") else "update"
            )
        else:
            activity = action
        if activity is None:  # explicitly public for authenticated users
            return None
        if "." in activity:
            return activity
        return f"{module}.{activity}"

    def has_permission(self, request, view) -> bool:
        user = request.user
        if not user or not user.is_authenticated:
            return False
        code = self.get_required_permission(request, view)
        if code is None:
            return True
        allowed = user.has_app_perm(code)
        if not allowed:
            self.message = f"Missing permission: {code}"
        return allowed
