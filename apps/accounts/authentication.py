from django.utils.translation import gettext_lazy as _
from rest_framework_simplejwt.authentication import JWTAuthentication
from rest_framework_simplejwt.exceptions import AuthenticationFailed


class VersionedJWTAuthentication(JWTAuthentication):
    """JWT auth that also rejects tokens issued before the user's last password
    change / reset / "log out of all sessions" (``token_version`` claim)."""

    def get_user(self, validated_token):
        user = super().get_user(validated_token)
        if validated_token.get("tv", 0) != user.token_version:
            raise AuthenticationFailed(_("Session has been revoked. Please log in again."), code="token_revoked")
        if user.is_locked:
            raise AuthenticationFailed(_("Account is temporarily locked."), code="account_locked")
        return user
