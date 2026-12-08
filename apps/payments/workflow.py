"""
Payment request workflow.

DRAFT -> PENDING_APPROVAL -> APPROVED -> PROCESSING -> PAID
DRAFT -> CANCELLED,  PENDING_APPROVAL -> REJECTED

Each transition locks the row (select_for_update) and then writes with
UPDATE ... WHERE status=<expected> AND version=<read>, so if two people act
on the same request at once only one write lands; the other gets a 409.
SQLite ignores select_for_update, the conditional update still covers it.
"""

from dataclasses import dataclass

from django.conf import settings
from django.db import transaction
from django.db.models import F
from django.http import Http404
from django.utils import timezone
from rest_framework.exceptions import PermissionDenied

from apps.audit.models import AuditLog
from apps.audit.services import diff, log_action, snapshot
from apps.core.exceptions import BusinessRuleViolation, ConcurrentModification, InvalidStatusTransition

from .models import ApprovalRecord, PaymentDocument, PaymentRequest, PaymentStatus, PaymentStatusHistory

S = PaymentStatus


@dataclass(frozen=True)
class Transition:
    name: str
    source: str
    target: str
    permission: str
    audit_action: str
    event: str | None


TRANSITIONS: dict[str, Transition] = {
    t.name: t
    for t in [
        Transition(
            "submit", S.DRAFT, S.PENDING_APPROVAL, "payments.submit", AuditLog.Action.STATUS_CHANGE, "SUBMITTED"
        ),
        Transition("approve", S.PENDING_APPROVAL, S.APPROVED, "approvals.approve", AuditLog.Action.APPROVE, "APPROVED"),
        Transition("reject", S.PENDING_APPROVAL, S.REJECTED, "approvals.reject", AuditLog.Action.REJECT, "REJECTED"),
        Transition(
            "process", S.APPROVED, S.PROCESSING, "payments.process", AuditLog.Action.STATUS_CHANGE, "PROCESSING"
        ),
        Transition("mark_paid", S.PROCESSING, S.PAID, "payments.pay", AuditLog.Action.STATUS_CHANGE, "PAID"),
        Transition("cancel", S.DRAFT, S.CANCELLED, "payments.cancel", AuditLog.Action.STATUS_CHANGE, "CANCELLED"),
    ]
}

# status -> statuses it may move to (derived, used for validation & docs)
ALLOWED_TRANSITIONS: dict[str, set[str]] = {status: set() for status in S.values}
for _t in TRANSITIONS.values():
    ALLOWED_TRANSITIONS[_t.source].add(_t.target)

TERMINAL_STATUSES = {s for s, targets in ALLOWED_TRANSITIONS.items() if not targets}


def available_actions(pr: PaymentRequest, user) -> list[str]:
    """Actions the given user may perform on the request right now (for UIs)."""
    actions = []
    for t in TRANSITIONS.values():
        if pr.status != t.source or not user.has_app_perm(t.permission):
            continue
        if t.name in ("submit", "cancel") and pr.created_by_id != user.pk:
            continue
        if t.name in ("approve", "reject", "process") and pr.created_by_id == user.pk:
            continue
        actions.append(t.name)
    if pr.status == S.DRAFT and pr.created_by_id == user.pk and user.has_app_perm("payments.update"):
        actions.append("edit")
    return actions


def _lock(pk) -> PaymentRequest:
    try:
        return PaymentRequest.objects.select_for_update().select_related("vendor", "created_by").get(pk=pk)
    except PaymentRequest.DoesNotExist as exc:
        raise Http404("Payment request not found.") from exc


def _check_version(pr: PaymentRequest, expected_version: int | None):
    if expected_version is not None and int(expected_version) != pr.version:
        raise ConcurrentModification(
            f"Payment request was modified by someone else (your version {expected_version}, "
            f"current version {pr.version}). Reload and try again."
        )


def _compare_and_swap(pr: PaymentRequest, expected_status: str, fields: dict) -> None:
    """Atomically write ``fields`` only if nobody changed the row since we read it."""
    fields = {**fields, "version": F("version") + 1, "updated_at": timezone.now()}
    updated = PaymentRequest.objects.filter(pk=pr.pk, status=expected_status, version=pr.version).update(**fields)
    if updated != 1:
        raise ConcurrentModification()
    pr.refresh_from_db()


def _ensure_vendor_active(pr: PaymentRequest):
    if not pr.vendor.is_active:
        raise BusinessRuleViolation(f"Vendor '{pr.vendor.name}' is inactive. Payment requests are blocked.")


def _notify(event: str, pr: PaymentRequest, actor):
    from apps.notifications.services import notify_payment_event

    pr_id, actor_id = pr.pk, actor.pk
    transaction.on_commit(lambda: notify_payment_event(event, pr_id, actor_id))


@transaction.atomic
def create_request(actor, data: dict, documents=None) -> PaymentRequest:
    if not actor.has_app_perm("payments.create"):
        raise PermissionDenied("Missing permission: payments.create")
    vendor = data["vendor"]
    if not vendor.is_active:
        raise BusinessRuleViolation(f"Vendor '{vendor.name}' is inactive. Payment requests are blocked.")
    pr = PaymentRequest.objects.create(created_by=actor, status=S.DRAFT, **data)
    PaymentStatusHistory.objects.create(
        payment_request=pr, from_status="", to_status=S.DRAFT, changed_by=actor, remarks="Request created"
    )
    log_action(
        actor,
        AuditLog.Action.CREATE,
        pr,
        changes={k: {"old": None, "new": v} for k, v in snapshot(pr).items() if v not in (None, "")},
    )
    for upload in documents or []:
        _save_document(pr, actor, upload)
    return pr


@transaction.atomic
def update_draft(pk, actor, data: dict, expected_version: int | None = None) -> PaymentRequest:
    pr = _lock(pk)
    _check_version(pr, expected_version)
    if pr.created_by_id != actor.pk:
        raise PermissionDenied("Only the creator can edit this payment request.")
    if pr.status != S.DRAFT:
        raise InvalidStatusTransition(f"Only draft requests can be edited (current status: {pr.get_status_display()}).")
    vendor = data.get("vendor", pr.vendor)
    if not vendor.is_active:
        raise BusinessRuleViolation(f"Vendor '{vendor.name}' is inactive. Payment requests are blocked.")
    before = snapshot(pr)
    fields = {}
    for key, value in data.items():
        fields[key] = value
        setattr(pr, key, value)
    if fields:
        _compare_and_swap(pr, S.DRAFT, fields)
        changes = diff(before, snapshot(pr))
        if changes:
            log_action(actor, AuditLog.Action.UPDATE, pr, changes=changes)
    return pr


def _validate_document(upload):
    ext = upload.name.rsplit(".", 1)[-1].lower() if "." in upload.name else ""
    if ext not in settings.ALLOWED_DOCUMENT_EXTENSIONS:
        raise BusinessRuleViolation(
            f"File type '.{ext}' is not allowed. Allowed: {', '.join(settings.ALLOWED_DOCUMENT_EXTENSIONS)}."
        )
    if upload.size > settings.MAX_UPLOAD_SIZE_MB * 1024 * 1024:
        raise BusinessRuleViolation(f"File exceeds {settings.MAX_UPLOAD_SIZE_MB} MB.")


def _ensure_draft_owner(pr: PaymentRequest, actor):
    if pr.created_by_id != actor.pk:
        raise PermissionDenied("Only the creator can change documents.")
    if pr.status != S.DRAFT:
        raise InvalidStatusTransition("Documents can only be changed while the request is a draft.")


@transaction.atomic
def add_document(pr: PaymentRequest, actor, upload, description=""):
    pr = _lock(pr.pk)
    _ensure_draft_owner(pr, actor)
    return _save_document(pr, actor, upload, description)


def _save_document(pr: PaymentRequest, actor, upload, description=""):
    _validate_document(upload)
    doc = PaymentDocument.objects.create(
        payment_request=pr,
        file=upload,
        original_name=upload.name[:255],
        content_type=getattr(upload, "content_type", "") or "",
        size=upload.size,
        description=description,
        uploaded_by=actor,
    )
    log_action(actor, AuditLog.Action.UPLOAD, pr, message=f"Uploaded document '{doc.original_name}'")
    return doc


@transaction.atomic
def remove_document(pr: PaymentRequest, actor, document_id) -> None:
    pr = _lock(pr.pk)
    _ensure_draft_owner(pr, actor)
    doc = pr.documents.filter(pk=document_id).first()
    if doc is None:
        raise Http404("Document not found.")
    name = doc.original_name
    doc.file.delete(save=False)
    doc.delete()
    log_action(actor, AuditLog.Action.DELETE, pr, message=f"Removed document '{name}'")


@transaction.atomic
def transition(
    pk, name: str, actor, *, remarks: str = "", expected_version: int | None = None, extra: dict | None = None
) -> PaymentRequest:
    t = TRANSITIONS[name]
    extra = extra or {}

    if not actor.has_app_perm(t.permission):
        raise PermissionDenied(f"Missing permission: {t.permission}")

    pr = _lock(pk)
    _check_version(pr, expected_version)

    if pr.status != t.source:
        if pr.status == t.target or (name in ("approve", "reject") and pr.approvals.exists()):
            raise InvalidStatusTransition(
                f"Request {pr.reference_no} has already been {pr.get_status_display().lower()}."
            )
        raise InvalidStatusTransition(
            f"Cannot {name.replace('_', ' ')} a request in status '{pr.get_status_display()}'. "
            f"Allowed next statuses: {', '.join(sorted(ALLOWED_TRANSITIONS[pr.status])) or 'none (final)'}."
        )

    now = timezone.now()
    fields: dict = {"status": t.target}

    if name == "submit":
        if pr.created_by_id != actor.pk:
            raise PermissionDenied("Only the creator can submit this payment request.")
        _ensure_vendor_active(pr)
        fields["submitted_at"] = now

    elif name in ("approve", "reject"):
        if pr.created_by_id == actor.pk:
            raise PermissionDenied("Maker-checker violation: you cannot approve or reject your own request.")
        if name == "approve":
            _ensure_vendor_active(pr)
        else:
            if len(remarks.strip()) < 5:
                raise BusinessRuleViolation("A rejection reason (at least 5 characters) is required.")
            fields["rejection_reason"] = remarks.strip()
        fields.update(reviewed_by=actor, reviewed_at=now)

    elif name == "process":
        if pr.created_by_id == actor.pk:
            raise PermissionDenied("Segregation of duties: you cannot process a payment you requested.")
        _ensure_vendor_active(pr)
        fields.update(processed_by=actor, processing_started_at=now)

    elif name == "mark_paid":
        reference = (extra.get("transaction_reference") or "").strip()
        if not reference:
            raise BusinessRuleViolation("transaction_reference is required to mark a payment as paid.")
        payment_date = extra.get("payment_date") or timezone.localdate()
        if payment_date > timezone.localdate():
            raise BusinessRuleViolation("Payment date cannot be in the future.")
        if payment_date < pr.invoice_date:
            raise BusinessRuleViolation("Payment date cannot be before the invoice date.")
        fields.update(paid_by=actor, paid_at=now, payment_date=payment_date, transaction_reference=reference)

    elif name == "cancel":
        if pr.created_by_id != actor.pk and not actor.is_superuser:
            raise PermissionDenied("Only the creator can cancel this payment request.")
        fields.update(cancelled_at=now, cancellation_reason=remarks.strip()[:255])

    from_status = pr.status
    _compare_and_swap(pr, from_status, fields)

    if name in ("approve", "reject"):
        # Unique constraint => a second decision raises IntegrityError -> HTTP 409.
        ApprovalRecord.objects.create(
            payment_request=pr,
            decision=ApprovalRecord.Decision.APPROVED if name == "approve" else ApprovalRecord.Decision.REJECTED,
            approver=actor,
            comments=remarks.strip(),
            amount_at_decision=pr.amount,
        )

    PaymentStatusHistory.objects.create(
        payment_request=pr, from_status=from_status, to_status=t.target, changed_by=actor, remarks=remarks.strip()
    )
    log_action(
        actor,
        t.audit_action,
        pr,
        changes={
            "status": {"old": from_status, "new": t.target},
            **({k: {"old": None, "new": str(v)} for k, v in extra.items() if v} if extra else {}),
        },
        message=remarks.strip()[:500],
    )
    if t.event:
        _notify(t.event, pr, actor)
    return pr
