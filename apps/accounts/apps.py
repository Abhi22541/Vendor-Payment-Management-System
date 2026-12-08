from django.apps import AppConfig
from django.db.models.signals import post_migrate


class AccountsConfig(AppConfig):
    default_auto_field = "django.db.models.BigAutoField"
    name = "apps.accounts"
    label = "accounts"
    verbose_name = "Accounts & Access Control"

    def ready(self):
        from . import schema  # noqa: F401 - registers the swagger auth extension
        from .signals import sync_permission_catalog

        post_migrate.connect(sync_permission_catalog, sender=self, dispatch_uid="accounts_sync_rbac")
