from django.db import transaction

from .rbac import DEFAULT_ROLES, PERMISSION_CATALOG


def sync_permission_catalog(**kwargs):
    """Create missing modules/permissions and default roles. Safe to run repeatedly."""
    from .models import AppPermission, Module, Role

    with transaction.atomic():
        for module_code, (module_name, activities) in PERMISSION_CATALOG.items():
            module, _ = Module.objects.update_or_create(code=module_code, defaults={"name": module_name})
            for action, description in activities.items():
                perm = AppPermission.objects.filter(module=module, action=action).first()
                if perm is None:
                    AppPermission.objects.create(module=module, action=action, description=description)
                elif perm.description != description:
                    perm.description = description
                    perm.save(update_fields=["description"])

        for code, spec in DEFAULT_ROLES.items():
            role, created = Role.objects.get_or_create(
                code=code,
                defaults={"name": spec["name"], "description": spec["description"], "is_system": True},
            )
            if spec["permissions"] == "__all__":
                # Admin always keeps the full catalog, including newly added permissions.
                role.permissions.set(AppPermission.objects.all())
            elif created:
                role.permissions.set(AppPermission.objects.filter(code__in=spec["permissions"]))
