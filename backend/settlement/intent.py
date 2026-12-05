from uuid import UUID

from django.db import transaction
from django.utils import timezone

from origination.commands import CommandError, conflict, fingerprint, invalid, locked_grant, uuid_field
from origination.models import AccessGrant, AuditEvent, Loan
from settlement.models import IntentReceipt, Operation, PaymentPart, WorkItem
from settlement.rail import lender_account
from settlement.servicing import reserve


def scoped_loans(grant):
    loans = Loan.objects.filter(scope_id=grant.scope_id, borrower__scope_id=grant.scope_id)
    return loans.filter(borrower__user_id=grant.user_id) if grant.role == AccessGrant.Role.BORROWER else loans


def audit(loan, operation, action, now, correlation_id, *, actor=None, outcome=None):
    AuditEvent.objects.create(
        application_id=loan.application_id, scope_id=loan.scope_id, actor_id=actor,
        actor_role=("borrower" if action == "repay" else "operations") if actor is not None else "worker", action=action,
        outcome=outcome or operation.status, correlation_id=correlation_id, occurred_at=now,
        references={"loan_id": str(loan.pk), "operation_id": str(operation.pk)},
    )


def result(receipt):
    return {
        "command": receipt.command, "target_type": "loan", "target_id": str(receipt.loan_id),
        "revision": receipt.revision, "operation_id": str(receipt.operation_id),
    }


@transaction.atomic
def disburse(*, actor, loan_id, data, key, correlation_id, seal=False, command="disburse"):
    grant = locked_grant(actor)
    repayment = command == "repay"
    required_role = AccessGrant.Role.BORROWER if repayment else AccessGrant.Role.OPERATIONS
    if grant.role != required_role:
        raise CommandError(403, "FORBIDDEN", "This financial action is unavailable to your account.")
    key = uuid_field(key, "Idempotency-Key")
    loan = scoped_loans(grant).select_related("offer").select_for_update(of=("self",)).filter(pk=loan_id).first()
    if loan is None:
        raise CommandError(404, "NOT_FOUND", "This record is unavailable.")
    receipt = IntentReceipt.objects.filter(actor_id=actor, command=command, key=key).first()
    if receipt and receipt.loan_id != loan.pk:
        conflict("IDEMPOTENCY_CONFLICT", "This idempotency key already represents a different request.")
    if seal:
        if receipt and receipt.operation_id:
            return 200, {"state": "accepted", "operation_id": str(receipt.operation_id)}
        if receipt is None:
            IntentReceipt.objects.create(actor_id=actor, command=command, key=key, loan=loan)
            AuditEvent.objects.create(application_id=loan.application_id, scope_id=loan.scope_id, actor_id=actor,
                                      actor_role=required_role, action="seal_" + command, outcome="sealed_without_effect",
                                      correlation_id=correlation_id, occurred_at=timezone.now(),
                                      references={"loan_id": str(loan.pk)})
        return 200, {"state": "sealed_without_effect"}
    fields = {"expected_revision", "currency", "amount_paise"} if repayment else {"expected_revision"}
    if (not isinstance(data, dict) or set(data) != fields
            or type(data["expected_revision"]) is not int or not 0 <= data["expected_revision"] <= 2_147_483_647):
        invalid("expected_revision", "Provide the current loan revision.")
    if repayment and (data["currency"] != "INR" or type(data["amount_paise"]) is not int
                      or not 0 < data["amount_paise"] <= 9_007_199_254_740_991):
        invalid("amount_paise", "Provide a positive integer amount in INR paise.")
    digest = fingerprint(command, loan.pk, data)
    if receipt:
        if not receipt.operation_id:
            conflict("SEALED_WITHOUT_EFFECT", "This recovered key cannot create an intent.")
        if receipt.fingerprint != digest:
            conflict("IDEMPOTENCY_CONFLICT", "This idempotency key already represents a different request.")
        return 202, result(receipt)
    if loan.revision != data["expected_revision"]:
        conflict("STALE_REVISION", "The loan has changed. Refresh it before authorizing disbursement.")
    now = timezone.now()
    lender = lender_account(loan.scope_id)
    if repayment:
        if loan.state != Loan.State.ACTIVE or loan.disbursements.filter(
            kind=Operation.Kind.REPAYMENT, status__in=[Operation.Status.PENDING, Operation.Status.UNKNOWN],
        ).exists():
            conflict("STATE_CONFLICT", "The loan cannot accept another repayment now.")
        amount = data["amount_paise"]
        parts = reserve(loan, timezone.localdate(now), amount)
        source, destination = loan.rail_account_ref, lender
    else:
        if loan.state != Loan.State.AWAITING:
            conflict("STATE_CONFLICT", "The loan is not ready for a new disbursement.")
        amount = loan.offer.terms["principal_paise"]
        parts = []
        source, destination = lender, loan.rail_account_ref
    operation = Operation.objects.create(
        loan=loan, initiator_id=actor, source=source, destination=destination,
        amount_paise=amount, requested_at=now, updated_at=now,
        kind=Operation.Kind.REPAYMENT if repayment else Operation.Kind.DISBURSEMENT,
    )
    if parts:
        PaymentPart.objects.bulk_create([PaymentPart(operation=operation, **part) for part in parts])
    WorkItem.objects.create(operation=operation, run_at=now)
    if not repayment:
        loan.state = Loan.State.PENDING
    loan.revision += 1
    loan.save(update_fields=["state", "revision"])
    receipt = IntentReceipt.objects.create(actor_id=actor, command=command, loan=loan, key=key, operation=operation,
                                           revision=loan.revision, fingerprint=digest)
    audit(loan, operation, command, now, UUID(str(correlation_id)), actor=actor)
    return 202, result(receipt)
