from django.utils import timezone
from rest_framework_simplejwt.token_blacklist.models import BlacklistedToken, OutstandingToken
from rest_framework_simplejwt.tokens import RefreshToken


def issue_tokens(user) -> dict:
    refresh = RefreshToken.for_user(user)
    refresh["tv"] = user.token_version
    refresh["email"] = user.email
    refresh["role"] = user.role.code if user.role_id else None
    return {"refresh": str(refresh), "access": str(refresh.access_token)}


def revoke_all_sessions(user):
    """Blacklist every outstanding refresh token and invalidate access tokens."""
    for token in OutstandingToken.objects.filter(user=user, expires_at__gt=timezone.now()):
        BlacklistedToken.objects.get_or_create(token=token)
    user.token_version += 1
    user.save(update_fields=["token_version"])


def active_sessions(user):
    return OutstandingToken.objects.filter(
        user=user, expires_at__gt=timezone.now(), blacklistedtoken__isnull=True
    ).order_by("-created_at")
