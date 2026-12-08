import hashlib
import hmac
import secrets
from datetime import timedelta

from django.conf import settings
from django.contrib.auth.models import AbstractUser, BaseUserManager
from django.db import models
from django.utils import timezone

from apps.core.models import TimeStampedModel


class Module(models.Model):
    """A functional area of the system (vendors, payments, reports...)."""

    code = models.CharField(max_length=50, unique=True)
    name = models.CharField(max_length=100)

    class Meta:
        ordering = ["code"]

    def __str__(self):
        return self.name


class AppPermission(models.Model):
    """An activity inside a module, e.g. ``payments.approve``."""

    module = models.ForeignKey(Module, on_delete=models.CASCADE, related_name="permissions")
    action = models.CharField(max_length=50)
    code = models.CharField(max_length=101, unique=True, editable=False)
    description = models.CharField(max_length=255, blank=True)

    class Meta:
        ordering = ["module__code", "action"]
        constraints = [models.UniqueConstraint(fields=["module", "action"], name="uniq_module_action")]

    def save(self, *args, **kwargs):
        self.code = f"{self.module.code}.{self.action}"
        super().save(*args, **kwargs)

    def __str__(self):
        return self.code


class Role(TimeStampedModel):
    code = models.CharField(max_length=50, unique=True)
    name = models.CharField(max_length=100, unique=True)
    description = models.CharField(max_length=255, blank=True)
    is_system = models.BooleanField(default=False, help_text="System roles cannot be deleted.")
    permissions = models.ManyToManyField(AppPermission, related_name="roles", blank=True)

    class Meta:
        ordering = ["name"]

    def __str__(self):
        return self.name


class UserManager(BaseUserManager):
    use_in_migrations = True

    def _create_user(self, email, password, **extra):
        if not email:
            raise ValueError("Email is required")
        email = self.normalize_email(email).lower()
        extra.setdefault("username", email)
        user = self.model(email=email, **extra)
        user.set_password(password)
        user.save(using=self._db)
        return user

    def create_user(self, email, password=None, **extra):
        extra.setdefault("is_staff", False)
        extra.setdefault("is_superuser", False)
        return self._create_user(email, password, **extra)

    def create_superuser(self, email, password=None, **extra):
        extra.setdefault("is_staff", True)
        extra.setdefault("is_superuser", True)
        extra.setdefault("is_email_verified", True)
        if extra.get("role") is None:
            extra["role"] = Role.objects.filter(code="ADMIN").first()
        return self._create_user(email, password, **extra)


class User(AbstractUser):
    email = models.EmailField(unique=True)
    role = models.ForeignKey(Role, on_delete=models.PROTECT, null=True, blank=True, related_name="users")
    extra_permissions = models.ManyToManyField(
        AppPermission, blank=True, related_name="users", help_text="Permissions granted on top of the role."
    )
    phone = models.CharField(max_length=20, blank=True)
    department = models.CharField(max_length=100, blank=True)
    is_email_verified = models.BooleanField(default=False)

    # Login security
    failed_login_attempts = models.PositiveSmallIntegerField(default=0)
    locked_until = models.DateTimeField(null=True, blank=True)
    # Bumped on password change / reset / "logout everywhere" to invalidate
    # every access token that was issued before.
    token_version = models.PositiveIntegerField(default=0)
    password_changed_at = models.DateTimeField(null=True, blank=True)

    USERNAME_FIELD = "email"
    REQUIRED_FIELDS = ["username"]

    objects = UserManager()

    class Meta:
        ordering = ["email"]

    def __str__(self):
        return self.get_full_name() or self.email

    def get_app_permissions(self) -> set[str]:
        if not hasattr(self, "_app_perm_cache"):
            if not self.is_active:
                self._app_perm_cache = set()
            elif self.is_superuser:
                self._app_perm_cache = set(AppPermission.objects.values_list("code", flat=True))
            elif self._perms_prefetched():
                perms = list(self.extra_permissions.all())
                if self.role_id:
                    perms += self.role.permissions.all()
                self._app_perm_cache = {p.code for p in perms}
            else:
                self._app_perm_cache = set(
                    AppPermission.objects.filter(models.Q(roles__id=self.role_id) | models.Q(users__id=self.pk))
                    .values_list("code", flat=True)
                    .distinct()
                )
        return self._app_perm_cache

    def _perms_prefetched(self) -> bool:
        # lets list endpoints reuse prefetch_related("extra_permissions", "role__permissions")
        cache = getattr(self, "_prefetched_objects_cache", {})
        if "extra_permissions" not in cache:
            return False
        return not self.role_id or "permissions" in getattr(self.role, "_prefetched_objects_cache", {})

    def has_app_perm(self, code: str) -> bool:
        return self.is_active and (self.is_superuser or code in self.get_app_permissions())

    def clear_permission_cache(self):
        self.__dict__.pop("_app_perm_cache", None)

    @property
    def is_locked(self) -> bool:
        return bool(self.locked_until and self.locked_until > timezone.now())

    def register_failed_login(self):
        self.failed_login_attempts += 1
        if self.failed_login_attempts >= settings.MAX_FAILED_LOGIN_ATTEMPTS:
            self.locked_until = timezone.now() + timedelta(minutes=settings.ACCOUNT_LOCKOUT_MINUTES)
            self.failed_login_attempts = 0
        self.save(update_fields=["failed_login_attempts", "locked_until"])

    def reset_failed_logins(self):
        if self.failed_login_attempts or self.locked_until:
            self.failed_login_attempts = 0
            self.locked_until = None
            self.save(update_fields=["failed_login_attempts", "locked_until"])


class EmailOTP(models.Model):
    class Purpose(models.TextChoices):
        EMAIL_VERIFICATION = "EMAIL_VERIFICATION", "Email verification"
        PASSWORD_RESET = "PASSWORD_RESET", "Password reset"

    user = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name="otps")
    purpose = models.CharField(max_length=30, choices=Purpose.choices)
    code_hash = models.CharField(max_length=128)
    expires_at = models.DateTimeField()
    attempts = models.PositiveSmallIntegerField(default=0)
    is_used = models.BooleanField(default=False)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["-created_at"]
        indexes = [models.Index(fields=["user", "purpose", "is_used"])]

    @staticmethod
    def hash_code(code: str) -> str:
        return hmac.new(settings.SECRET_KEY.encode(), code.encode(), hashlib.sha256).hexdigest()

    @classmethod
    def generate_code(cls) -> str:
        return "".join(secrets.choice("0123456789") for _ in range(settings.OTP_LENGTH))

    @property
    def is_expired(self) -> bool:
        return timezone.now() >= self.expires_at

    def matches(self, code: str) -> bool:
        return hmac.compare_digest(self.code_hash, self.hash_code(code or ""))


class LoginHistory(models.Model):
    class Status(models.TextChoices):
        SUCCESS = "SUCCESS", "Success"
        FAILED = "FAILED", "Failed"
        LOCKED = "LOCKED", "Locked"
        LOGOUT = "LOGOUT", "Logout"

    user = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.CASCADE, null=True, blank=True, related_name="login_history"
    )
    email = models.EmailField()
    status = models.CharField(max_length=10, choices=Status.choices)
    reason = models.CharField(max_length=255, blank=True)
    ip_address = models.GenericIPAddressField(null=True, blank=True)
    user_agent = models.CharField(max_length=255, blank=True)
    created_at = models.DateTimeField(auto_now_add=True, db_index=True)

    class Meta:
        ordering = ["-created_at"]
        verbose_name_plural = "login history"

    def __str__(self):
        return f"{self.email} {self.status} @ {self.created_at:%Y-%m-%d %H:%M}"
