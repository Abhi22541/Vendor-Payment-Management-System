from django.contrib.auth import get_user_model
from django.db import transaction
from django.db.models import Count
from drf_spectacular.utils import extend_schema
from rest_framework import generics, mixins, serializers, status, viewsets
from rest_framework.decorators import action
from rest_framework.exceptions import ValidationError
from rest_framework.permissions import AllowAny
from rest_framework.response import Response
from rest_framework.views import APIView
from rest_framework_simplejwt.exceptions import InvalidToken, TokenError
from rest_framework_simplejwt.serializers import TokenRefreshSerializer
from rest_framework_simplejwt.token_blacklist.models import BlacklistedToken, OutstandingToken
from rest_framework_simplejwt.tokens import RefreshToken
from rest_framework_simplejwt.views import TokenRefreshView

from apps.audit.models import AuditLog
from apps.audit.services import log_action
from apps.core.exceptions import BusinessRuleViolation
from apps.core.permissions import HasModulePermission

from . import services
from .models import EmailOTP, LoginHistory, Module, Role
from .serializers import (
    AdminUserSerializer,
    ChangePasswordSerializer,
    ForgotPasswordSerializer,
    LoginHistorySerializer,
    LoginResponseSerializer,
    LoginSerializer,
    LogoutSerializer,
    ModuleSerializer,
    ProfileUpdateSerializer,
    RegisterSerializer,
    ResendOTPSerializer,
    ResetPasswordSerializer,
    RolePermissionsSerializer,
    RoleSerializer,
    SessionSerializer,
    TokenPairSerializer,
    UserSerializer,
    VerifyEmailSerializer,
)
from .tokens import active_sessions, issue_tokens, revoke_all_sessions

User = get_user_model()

GENERIC_OTP_MESSAGE = "If an account exists for this email, a verification code has been sent."


class MessageSerializer(serializers.Serializer):
    message = serializers.CharField()


class PublicAuthView(APIView):
    permission_classes = [AllowAny]
    authentication_classes = []
    throttle_scope = "auth"

    def get_authenticate_header(self, request):
        # Keeps failed logins as HTTP 401 (DRF downgrades to 403 without a header).
        return 'Bearer realm="api"'


class RegisterView(PublicAuthView):
    @extend_schema(request=RegisterSerializer, responses={201: UserSerializer}, tags=["Auth"])
    def post(self, request):
        serializer = RegisterSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        with transaction.atomic():
            user = serializer.save()
            log_action(user, AuditLog.Action.REGISTER, user)
        services.send_otp(user, EmailOTP.Purpose.EMAIL_VERIFICATION)
        return Response(
            {
                "message": "Registration successful. Enter the OTP sent to your email to verify your account.",
                "user": UserSerializer(user).data,
            },
            status=status.HTTP_201_CREATED,
        )


class VerifyEmailView(PublicAuthView):
    throttle_scope = "otp"

    @extend_schema(request=VerifyEmailSerializer, responses=MessageSerializer, tags=["Auth"])
    def post(self, request):
        serializer = VerifyEmailSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        user = User.objects.filter(email__iexact=serializer.validated_data["email"]).first()
        if user is None:
            raise ValidationError({"otp": "Code is invalid or has expired. Request a new one."})
        if user.is_email_verified:
            return Response({"message": "Email is already verified."})
        services.verify_otp(user, EmailOTP.Purpose.EMAIL_VERIFICATION, serializer.validated_data["otp"])
        user.is_email_verified = True
        user.save(update_fields=["is_email_verified"])
        log_action(user, AuditLog.Action.EMAIL_VERIFIED, user)
        return Response({"message": "Email verified successfully. You can now log in."})


class ResendOTPView(PublicAuthView):
    throttle_scope = "otp"

    @extend_schema(request=ResendOTPSerializer, responses=MessageSerializer, tags=["Auth"])
    def post(self, request):
        serializer = ResendOTPSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        purpose = serializer.validated_data["purpose"]
        user = User.objects.filter(email__iexact=serializer.validated_data["email"], is_active=True).first()
        should_send = user is not None and not (
            purpose == EmailOTP.Purpose.EMAIL_VERIFICATION and user.is_email_verified
        )
        if should_send:
            services.send_otp(user, purpose)
        return Response({"message": GENERIC_OTP_MESSAGE})


class LoginView(PublicAuthView):
    @extend_schema(request=LoginSerializer, responses={200: LoginResponseSerializer}, tags=["Auth"])
    def post(self, request):
        serializer = LoginSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        user, tokens = services.login(serializer.validated_data["email"], serializer.validated_data["password"])
        return Response({**tokens, "user": UserSerializer(user).data})


class VersionedTokenRefreshSerializer(TokenRefreshSerializer):
    def validate(self, attrs):
        try:
            token = RefreshToken(attrs["refresh"])
        except TokenError as exc:
            raise InvalidToken(exc.args[0]) from exc
        user = User.objects.filter(pk=token.get("user_id")).first()
        if user is None or not user.is_active or token.get("tv", 0) != user.token_version or user.is_locked:
            raise InvalidToken("Session has been revoked. Please log in again.")
        return super().validate(attrs)


@extend_schema(tags=["Auth"])
class RefreshView(TokenRefreshView):
    serializer_class = VersionedTokenRefreshSerializer
    throttle_scope = "auth"


class LogoutView(APIView):
    @extend_schema(request=LogoutSerializer, responses=MessageSerializer, tags=["Auth"])
    def post(self, request):
        serializer = LogoutSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        try:
            token = RefreshToken(serializer.validated_data["refresh"])
        except TokenError as exc:
            raise ValidationError({"refresh": str(exc)}) from exc
        if str(token.get("user_id")) != str(request.user.pk):
            raise ValidationError({"refresh": "Token does not belong to the current user."})
        token.blacklist()
        LoginHistory.objects.create(user=request.user, email=request.user.email, status=LoginHistory.Status.LOGOUT)
        log_action(request.user, AuditLog.Action.LOGOUT, request.user)
        return Response({"message": "Logged out."})


class LogoutAllView(APIView):
    @extend_schema(request=None, responses=MessageSerializer, tags=["Auth"])
    def post(self, request):
        revoke_all_sessions(request.user)
        log_action(request.user, AuditLog.Action.LOGOUT, request.user, message="Logged out of all sessions")
        return Response({"message": "All sessions have been revoked."})


class SessionListView(generics.ListAPIView):
    """Active (non-revoked, non-expired) refresh-token sessions of the current user."""

    serializer_class = SessionSerializer

    def get_queryset(self):
        if getattr(self, "swagger_fake_view", False):
            return OutstandingToken.objects.none()
        return active_sessions(self.request.user)

    @extend_schema(tags=["Auth"])
    def get(self, request, *args, **kwargs):
        return super().get(request, *args, **kwargs)


class SessionRevokeView(APIView):
    @extend_schema(request=None, responses={204: None}, tags=["Auth"])
    def delete(self, request, pk):
        token = active_sessions(request.user).filter(pk=pk).first()
        if token is None:
            return Response({"detail": "Session not found."}, status=status.HTTP_404_NOT_FOUND)
        BlacklistedToken.objects.get_or_create(token=token)
        return Response(status=status.HTTP_204_NO_CONTENT)


class ForgotPasswordView(PublicAuthView):
    throttle_scope = "otp"

    @extend_schema(request=ForgotPasswordSerializer, responses=MessageSerializer, tags=["Auth"])
    def post(self, request):
        serializer = ForgotPasswordSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        user = User.objects.filter(email__iexact=serializer.validated_data["email"], is_active=True).first()
        if user is not None:
            services.send_otp(user, EmailOTP.Purpose.PASSWORD_RESET)
        # Same response whether or not the account exists (prevents user enumeration).
        return Response({"message": GENERIC_OTP_MESSAGE})


class ResetPasswordView(PublicAuthView):
    throttle_scope = "otp"

    @extend_schema(request=ResetPasswordSerializer, responses=MessageSerializer, tags=["Auth"])
    def post(self, request):
        serializer = ResetPasswordSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        data = serializer.validated_data
        user = User.objects.filter(email__iexact=data["email"], is_active=True).first()
        if user is None:
            raise ValidationError({"otp": "Code is invalid or has expired. Request a new one."})
        services.verify_otp(user, EmailOTP.Purpose.PASSWORD_RESET, data["otp"])
        services.set_new_password(user, data["new_password"])
        if not user.is_email_verified:  # proving control of the inbox also verifies it
            user.is_email_verified = True
            user.save(update_fields=["is_email_verified"])
        return Response({"message": "Password has been reset. Please log in with your new password."})


class ChangePasswordView(APIView):
    @extend_schema(request=ChangePasswordSerializer, responses={200: TokenPairSerializer}, tags=["Auth"])
    def post(self, request):
        serializer = ChangePasswordSerializer(data=request.data, context={"request": request})
        serializer.is_valid(raise_exception=True)
        user = request.user
        services.set_new_password(
            user, serializer.validated_data["new_password"], action=AuditLog.Action.PASSWORD_CHANGE
        )
        user.refresh_from_db()
        # Other sessions are revoked; this one gets a fresh token pair.
        return Response({"message": "Password changed.", **issue_tokens(user)})


class MeView(APIView):
    @extend_schema(responses=UserSerializer, tags=["Auth"])
    def get(self, request):
        return Response(UserSerializer(request.user).data)

    @extend_schema(request=ProfileUpdateSerializer, responses=UserSerializer, tags=["Auth"])
    def patch(self, request):
        serializer = ProfileUpdateSerializer(request.user, data=request.data, partial=True)
        serializer.is_valid(raise_exception=True)
        serializer.save()
        return Response(UserSerializer(request.user).data)


class MyLoginHistoryView(generics.ListAPIView):
    serializer_class = LoginHistorySerializer

    def get_queryset(self):
        if getattr(self, "swagger_fake_view", False):
            return LoginHistory.objects.none()
        return LoginHistory.objects.filter(user=self.request.user)

    @extend_schema(tags=["Auth"])
    def get(self, request, *args, **kwargs):
        return super().get(request, *args, **kwargs)


@extend_schema(tags=["Admin - Users"])
class UserAdminViewSet(
    mixins.ListModelMixin,
    mixins.RetrieveModelMixin,
    mixins.CreateModelMixin,
    mixins.UpdateModelMixin,
    viewsets.GenericViewSet,
):
    queryset = (
        User.objects.select_related("role").prefetch_related("extra_permissions", "role__permissions").order_by("id")
    )
    serializer_class = AdminUserSerializer
    permission_classes = [HasModulePermission]
    permission_module = "users"
    permission_action_map = {
        "activate": "update",
        "deactivate": "delete",
        "unlock": "update",
        "login_history": "view",
    }
    filterset_fields = ["role", "role__code", "is_active", "is_email_verified", "department"]
    search_fields = ["email", "first_name", "last_name", "department"]
    ordering_fields = ["email", "first_name", "date_joined", "last_login"]

    def perform_create(self, serializer):
        user = serializer.save()
        log_action(
            self.request.user, AuditLog.Action.CREATE, user, changes={"role": user.role.code if user.role else None}
        )

    def perform_update(self, serializer):
        user = serializer.instance
        before = {
            "role": user.role_id,
            "is_active": user.is_active,
            "extra_permissions": sorted(user.extra_permissions.values_list("code", flat=True)),
        }
        if user == self.request.user and serializer.validated_data.get("is_active") is False:
            raise BusinessRuleViolation("You cannot deactivate your own account.")
        user = serializer.save()
        after = {
            "role": user.role_id,
            "is_active": user.is_active,
            "extra_permissions": sorted(user.extra_permissions.values_list("code", flat=True)),
        }
        changes = {k: {"old": before[k], "new": after[k]} for k in before if before[k] != after[k]}
        action_type = AuditLog.Action.PERMISSION_CHANGE if changes else AuditLog.Action.UPDATE
        log_action(self.request.user, action_type, user, changes=changes)

    def _set_active(self, request, active: bool):
        user = self.get_object()
        if user == request.user and not active:
            raise BusinessRuleViolation("You cannot deactivate your own account.")
        user.is_active = active
        user.save(update_fields=["is_active"])
        if not active:
            revoke_all_sessions(user)
        log_action(
            request.user, AuditLog.Action.UPDATE, user, changes={"is_active": {"old": not active, "new": active}}
        )
        return Response(AdminUserSerializer(user).data)

    @extend_schema(request=None)
    @action(detail=True, methods=["post"])
    def activate(self, request, pk=None):
        return self._set_active(request, True)

    @extend_schema(request=None)
    @action(detail=True, methods=["post"])
    def deactivate(self, request, pk=None):
        return self._set_active(request, False)

    @extend_schema(request=None)
    @action(detail=True, methods=["post"])
    def unlock(self, request, pk=None):
        user = self.get_object()
        user.reset_failed_logins()
        log_action(request.user, AuditLog.Action.UPDATE, user, message="Account unlocked")
        return Response(AdminUserSerializer(user).data)

    @extend_schema(responses=LoginHistorySerializer(many=True))
    @action(detail=True, methods=["get"], url_path="login-history")
    def login_history(self, request, pk=None):
        page = self.paginate_queryset(LoginHistory.objects.filter(user=self.get_object()))
        return self.get_paginated_response(LoginHistorySerializer(page, many=True).data)


@extend_schema(tags=["Admin - Roles & Permissions"])
class RoleViewSet(viewsets.ModelViewSet):
    queryset = Role.objects.prefetch_related("permissions").annotate(user_count=Count("users")).order_by("name")
    serializer_class = RoleSerializer
    permission_classes = [HasModulePermission]
    permission_module = "roles"
    permission_action_map = {"set_permissions": "update"}
    search_fields = ["code", "name"]

    def perform_create(self, serializer):
        role = serializer.save()
        log_action(
            self.request.user,
            AuditLog.Action.CREATE,
            role,
            changes={"permissions": sorted(p.code for p in role.permissions.all())},
        )

    def perform_update(self, serializer):
        before = sorted(serializer.instance.permissions.values_list("code", flat=True))
        role = serializer.save()
        after = sorted(role.permissions.values_list("code", flat=True))
        log_action(
            self.request.user,
            AuditLog.Action.PERMISSION_CHANGE if before != after else AuditLog.Action.UPDATE,
            role,
            changes={"permissions": {"old": before, "new": after}} if before != after else {},
        )

    def perform_destroy(self, instance):
        if instance.is_system:
            raise BusinessRuleViolation("System roles cannot be deleted.")
        if instance.users.exists():
            raise BusinessRuleViolation("Role is assigned to users. Reassign them first.")
        log_action(self.request.user, AuditLog.Action.DELETE, instance)
        instance.delete()

    @extend_schema(request=RolePermissionsSerializer, responses=RoleSerializer)
    @action(detail=True, methods=["put"], url_path="permissions")
    def set_permissions(self, request, pk=None):
        role = self.get_object()
        serializer = RolePermissionsSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        before = sorted(role.permissions.values_list("code", flat=True))
        role.permissions.set(serializer.validated_data["permissions"])
        after = sorted(role.permissions.values_list("code", flat=True))
        log_action(
            request.user,
            AuditLog.Action.PERMISSION_CHANGE,
            role,
            changes={"permissions": {"old": before, "new": after}},
        )
        return Response(RoleSerializer(self.get_queryset().get(pk=role.pk)).data)


@extend_schema(tags=["Admin - Roles & Permissions"])
class PermissionCatalogViewSet(viewsets.ReadOnlyModelViewSet):
    """All modules with their activity-level permissions."""

    queryset = Module.objects.prefetch_related("permissions__module")
    serializer_class = ModuleSerializer
    permission_classes = [HasModulePermission]
    permission_module = "roles"
    pagination_class = None
