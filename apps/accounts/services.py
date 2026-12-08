import logging
from datetime import timedelta

from django.conf import settings
from django.contrib.auth import get_user_model
from django.core.mail import send_mail
from django.db import transaction
from django.utils import timezone
from rest_framework.exceptions import AuthenticationFailed, PermissionDenied, Throttled, ValidationError

from apps.audit.models import AuditLog
from apps.audit.services import log_action
from apps.core.middleware import get_client_ip, get_current_request, get_user_agent

from .models import EmailOTP, LoginHistory
from .tokens import issue_tokens, revoke_all_sessions

logger = logging.getLogger(__name__)
User = get_user_model()

OTP_SUBJECTS = {
    EmailOTP.Purpose.EMAIL_VERIFICATION: "Verify your email address",
    EmailOTP.Purpose.PASSWORD_RESET: "Your password reset code",
}


def send_otp(user, purpose: str) -> None:
    last = EmailOTP.objects.filter(user=user, purpose=purpose).first()
    if last and (timezone.now() - last.created_at).total_seconds() < settings.OTP_RESEND_COOLDOWN_SECONDS:
        wait = settings.OTP_RESEND_COOLDOWN_SECONDS - int((timezone.now() - last.created_at).total_seconds())
        raise Throttled(wait=wait, detail="Please wait before requesting another code.")

    code = EmailOTP.generate_code()
    with transaction.atomic():
        EmailOTP.objects.filter(user=user, purpose=purpose, is_used=False).update(is_used=True)
        EmailOTP.objects.create(
            user=user,
            purpose=purpose,
            code_hash=EmailOTP.hash_code(code),
            expires_at=timezone.now() + timedelta(minutes=settings.OTP_EXPIRY_MINUTES),
        )
    # The OTP itself is never stored in plain text or in the notification log.
    send_mail(
        subject=OTP_SUBJECTS[purpose],
        message=(
            f"Hello {user.first_name or user.email},\n\n"
            f"Your verification code is: {code}\n"
            f"It expires in {settings.OTP_EXPIRY_MINUTES} minutes. "
            "If you did not request this, please ignore this email."
        ),
        from_email=settings.DEFAULT_FROM_EMAIL,
        recipient_list=[user.email],
        fail_silently=False,
    )


def verify_otp(user, purpose: str, code: str) -> None:
    otp = EmailOTP.objects.filter(user=user, purpose=purpose, is_used=False).first()
    if otp is None or otp.is_expired:
        raise ValidationError({"otp": "Code is invalid or has expired. Request a new one."})
    if otp.attempts >= settings.OTP_MAX_ATTEMPTS:
        otp.is_used = True
        otp.save(update_fields=["is_used"])
        raise ValidationError({"otp": "Too many attempts. Request a new code."})
    if not otp.matches(code):
        otp.attempts += 1
        otp.save(update_fields=["attempts"])
        raise ValidationError({"otp": "Incorrect code."})
    otp.is_used = True
    otp.save(update_fields=["is_used"])


def _record_login(user, email, status, reason=""):
    request = get_current_request()
    LoginHistory.objects.create(
        user=user,
        email=email,
        status=status,
        reason=reason,
        ip_address=get_client_ip(request),
        user_agent=get_user_agent(request),
    )


def login(email: str, password: str) -> tuple:
    email = (email or "").strip().lower()
    user = User.objects.select_related("role").filter(email__iexact=email).first()

    if user is not None and user.is_locked:
        _record_login(user, email, LoginHistory.Status.LOCKED, "Account locked")
        raise AuthenticationFailed(
            f"Account locked due to repeated failed logins. Try again after "
            f"{timezone.localtime(user.locked_until):%H:%M}.",
            code="account_locked",
        )

    if user is None or not user.check_password(password):
        if user is None:
            User().set_password(password)  # equalise timing to avoid user enumeration
        else:
            user.register_failed_login()
            log_action(user, AuditLog.Action.LOGIN_FAILED, user, message="Invalid password")
        _record_login(user, email, LoginHistory.Status.FAILED, "Invalid credentials")
        raise AuthenticationFailed("Invalid email or password.", code="invalid_credentials")

    if not user.is_active:
        _record_login(user, email, LoginHistory.Status.FAILED, "Inactive account")
        raise AuthenticationFailed("This account has been deactivated.", code="account_inactive")

    if not user.is_email_verified:
        _record_login(user, email, LoginHistory.Status.FAILED, "Email not verified")
        raise PermissionDenied("Email address is not verified. Verify it with the OTP sent to your email.")

    user.reset_failed_logins()
    user.last_login = timezone.now()
    user.save(update_fields=["last_login"])
    tokens = issue_tokens(user)
    _record_login(user, email, LoginHistory.Status.SUCCESS)
    log_action(user, AuditLog.Action.LOGIN, user)
    return user, tokens


@transaction.atomic
def set_new_password(user, new_password: str, *, action=AuditLog.Action.PASSWORD_RESET) -> None:
    user.set_password(new_password)
    user.password_changed_at = timezone.now()
    user.failed_login_attempts = 0
    user.locked_until = None
    user.save(update_fields=["password", "password_changed_at", "failed_login_attempts", "locked_until"])
    revoke_all_sessions(user)  # log out every other session
    log_action(user, action, user)
