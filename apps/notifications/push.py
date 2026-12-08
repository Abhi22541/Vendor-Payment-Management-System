"""Firebase Cloud Messaging sender (firebase-admin SDK)."""

import logging
import threading

from django.conf import settings

logger = logging.getLogger(__name__)

_app = None
_lock = threading.Lock()


class PushNotConfigured(Exception):
    pass


class InvalidDeviceToken(Exception):
    """Token is expired/unregistered; the device should be deactivated, not retried."""


def is_enabled() -> bool:
    return bool(settings.FCM_CREDENTIALS_FILE)


def _get_app():
    global _app
    if not is_enabled():
        raise PushNotConfigured("FCM_CREDENTIALS_FILE is not set.")
    if _app is None:
        with _lock:
            if _app is None:
                import firebase_admin
                from firebase_admin import credentials

                cred = credentials.Certificate(settings.FCM_CREDENTIALS_FILE)
                _app = firebase_admin.initialize_app(cred, name="vendorpay")
    return _app


def send_push(token: str, title: str, body: str, data: dict | None = None) -> str:
    """Send one message; returns the FCM message id."""
    from firebase_admin import exceptions, messaging

    message = messaging.Message(
        token=token,
        notification=messaging.Notification(title=title, body=body[:1000]),
        # FCM data values must be strings
        data={k: str(v) for k, v in (data or {}).items()},
        android=messaging.AndroidConfig(priority="high"),
        apns=messaging.APNSConfig(payload=messaging.APNSPayload(aps=messaging.Aps(sound="default"))),
    )
    try:
        return messaging.send(message, app=_get_app())
    except (messaging.UnregisteredError, messaging.SenderIdMismatchError) as exc:
        raise InvalidDeviceToken(str(exc)) from exc
    except exceptions.InvalidArgumentError as exc:
        # almost always a malformed token
        raise InvalidDeviceToken(str(exc)) from exc
