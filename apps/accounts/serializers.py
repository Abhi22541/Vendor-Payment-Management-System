from django.contrib.auth import get_user_model
from django.contrib.auth.password_validation import validate_password
from django.core.exceptions import ValidationError as DjangoValidationError
from django.db import transaction
from rest_framework import serializers
from rest_framework_simplejwt.token_blacklist.models import OutstandingToken

from .models import AppPermission, EmailOTP, LoginHistory, Module, Role
from .rbac import DEFAULT_SIGNUP_ROLE

User = get_user_model()


def check_password_strength(password, field, user=None):
    """Run Django's password validators and report errors on the given field."""
    try:
        validate_password(password, user=user)
    except DjangoValidationError as exc:
        raise serializers.ValidationError({field: list(exc.messages)})


class AppPermissionSerializer(serializers.ModelSerializer):
    module = serializers.CharField(source="module.code", read_only=True)

    class Meta:
        model = AppPermission
        fields = ["id", "code", "module", "action", "description"]


class ModuleSerializer(serializers.ModelSerializer):
    permissions = AppPermissionSerializer(many=True, read_only=True)

    class Meta:
        model = Module
        fields = ["id", "code", "name", "permissions"]


class PermissionCodesField(serializers.ListField):
    """Accepts/returns permissions as a list of codes, e.g. ``["payments.view"]``."""

    child = serializers.CharField()

    def to_representation(self, value):
        return sorted(p.code for p in value.all())

    def to_internal_value(self, data):
        codes = set(super().to_internal_value(data))
        perms = list(AppPermission.objects.filter(code__in=codes))
        unknown = codes - {p.code for p in perms}
        if unknown:
            raise serializers.ValidationError(f"Unknown permission codes: {', '.join(sorted(unknown))}")
        return perms


class RoleSerializer(serializers.ModelSerializer):
    permissions = PermissionCodesField(required=False)
    user_count = serializers.IntegerField(read_only=True)

    class Meta:
        model = Role
        fields = [
            "id",
            "code",
            "name",
            "description",
            "is_system",
            "permissions",
            "user_count",
            "created_at",
            "updated_at",
        ]
        read_only_fields = ["is_system", "created_at", "updated_at"]

    def validate_code(self, value):
        value = value.strip().upper().replace(" ", "_")
        if self.instance and self.instance.is_system and value != self.instance.code:
            raise serializers.ValidationError("The code of a system role cannot be changed.")
        return value


class RolePermissionsSerializer(serializers.Serializer):
    permissions = PermissionCodesField()


class RoleMiniSerializer(serializers.ModelSerializer):
    class Meta:
        model = Role
        fields = ["id", "code", "name"]


class UserSerializer(serializers.ModelSerializer):
    role = RoleMiniSerializer(read_only=True)
    permissions = serializers.SerializerMethodField()

    class Meta:
        model = User
        fields = [
            "id",
            "email",
            "first_name",
            "last_name",
            "phone",
            "department",
            "role",
            "permissions",
            "is_email_verified",
            "is_active",
            "date_joined",
            "last_login",
        ]
        read_only_fields = fields

    def get_permissions(self, obj) -> list[str]:
        return sorted(obj.get_app_permissions())


class ProfileUpdateSerializer(serializers.ModelSerializer):
    class Meta:
        model = User
        fields = ["first_name", "last_name", "phone", "department"]


class AdminUserSerializer(serializers.ModelSerializer):
    """Used by Admins to create and manage users, roles and extra permissions."""

    role = RoleMiniSerializer(read_only=True)
    role_id = serializers.PrimaryKeyRelatedField(
        queryset=Role.objects.all(), source="role", write_only=True, required=False, allow_null=True
    )
    extra_permissions = PermissionCodesField(required=False)
    effective_permissions = serializers.SerializerMethodField()
    password = serializers.CharField(write_only=True, required=False, style={"input_type": "password"})
    is_locked = serializers.BooleanField(read_only=True)

    class Meta:
        model = User
        fields = [
            "id",
            "email",
            "password",
            "first_name",
            "last_name",
            "phone",
            "department",
            "role",
            "role_id",
            "extra_permissions",
            "effective_permissions",
            "is_active",
            "is_email_verified",
            "is_locked",
            "date_joined",
            "last_login",
        ]
        read_only_fields = ["date_joined", "last_login"]

    def get_effective_permissions(self, obj) -> list[str]:
        return sorted(obj.get_app_permissions())

    def validate_email(self, value):
        value = value.lower()
        qs = User.objects.filter(email__iexact=value)
        if self.instance:
            qs = qs.exclude(pk=self.instance.pk)
        if qs.exists():
            raise serializers.ValidationError("A user with this email already exists.")
        return value

    def validate(self, attrs):
        if self.instance is None and not attrs.get("password"):
            raise serializers.ValidationError({"password": "Password is required when creating a user."})
        if attrs.get("password"):
            check_password_strength(attrs["password"], "password")
        return attrs

    @transaction.atomic
    def create(self, validated_data):
        extra = validated_data.pop("extra_permissions", None)
        password = validated_data.pop("password")
        validated_data.setdefault("is_email_verified", True)  # created by an admin
        user = User.objects.create_user(password=password, **validated_data)
        if extra is not None:
            user.extra_permissions.set(extra)
        return user

    @transaction.atomic
    def update(self, instance, validated_data):
        extra = validated_data.pop("extra_permissions", None)
        password = validated_data.pop("password", None)
        for key, value in validated_data.items():
            setattr(instance, key, value)
        if password:
            instance.set_password(password)
            instance.token_version += 1
        instance.save()
        if extra is not None:
            instance.extra_permissions.set(extra)
        instance.clear_permission_cache()
        return instance


class RegisterSerializer(serializers.ModelSerializer):
    password = serializers.CharField(write_only=True, style={"input_type": "password"})
    confirm_password = serializers.CharField(write_only=True, style={"input_type": "password"})

    class Meta:
        model = User
        fields = ["email", "first_name", "last_name", "phone", "department", "password", "confirm_password"]
        extra_kwargs = {"first_name": {"required": True}}

    def validate_email(self, value):
        value = value.lower()
        if User.objects.filter(email__iexact=value).exists():
            raise serializers.ValidationError("A user with this email already exists.")
        return value

    def validate(self, attrs):
        if attrs["password"] != attrs.pop("confirm_password"):
            raise serializers.ValidationError({"confirm_password": "Passwords do not match."})
        user = User(email=attrs["email"], first_name=attrs.get("first_name", ""))
        check_password_strength(attrs["password"], "password", user)
        return attrs

    def create(self, validated_data):
        role = Role.objects.filter(code=DEFAULT_SIGNUP_ROLE).first()
        return User.objects.create_user(role=role, is_email_verified=False, **validated_data)


class LoginSerializer(serializers.Serializer):
    email = serializers.EmailField()
    password = serializers.CharField(style={"input_type": "password"})


class VerifyEmailSerializer(serializers.Serializer):
    email = serializers.EmailField()
    otp = serializers.CharField(max_length=10)


class ResendOTPSerializer(serializers.Serializer):
    email = serializers.EmailField()
    purpose = serializers.ChoiceField(choices=EmailOTP.Purpose.choices, default=EmailOTP.Purpose.EMAIL_VERIFICATION)


class ForgotPasswordSerializer(serializers.Serializer):
    email = serializers.EmailField()


class ResetPasswordSerializer(serializers.Serializer):
    email = serializers.EmailField()
    otp = serializers.CharField(max_length=10)
    new_password = serializers.CharField(style={"input_type": "password"})
    confirm_password = serializers.CharField(style={"input_type": "password"})

    def validate(self, attrs):
        if attrs["new_password"] != attrs["confirm_password"]:
            raise serializers.ValidationError({"confirm_password": "Passwords do not match."})
        check_password_strength(attrs["new_password"], "new_password")
        return attrs


class ChangePasswordSerializer(serializers.Serializer):
    current_password = serializers.CharField(style={"input_type": "password"})
    new_password = serializers.CharField(style={"input_type": "password"})

    def validate_current_password(self, value):
        if not self.context["request"].user.check_password(value):
            raise serializers.ValidationError("Current password is incorrect.")
        return value

    def validate(self, attrs):
        if attrs["current_password"] == attrs["new_password"]:
            raise serializers.ValidationError({"new_password": "New password must differ from the current one."})
        check_password_strength(attrs["new_password"], "new_password", self.context["request"].user)
        return attrs


class LogoutSerializer(serializers.Serializer):
    refresh = serializers.CharField()


class TokenPairSerializer(serializers.Serializer):
    access = serializers.CharField()
    refresh = serializers.CharField()


class LoginResponseSerializer(serializers.Serializer):
    access = serializers.CharField()
    refresh = serializers.CharField()
    user = UserSerializer()


class LoginHistorySerializer(serializers.ModelSerializer):
    class Meta:
        model = LoginHistory
        fields = ["id", "email", "status", "reason", "ip_address", "user_agent", "created_at"]


class SessionSerializer(serializers.ModelSerializer):
    class Meta:
        model = OutstandingToken
        fields = ["id", "jti", "created_at", "expires_at"]
