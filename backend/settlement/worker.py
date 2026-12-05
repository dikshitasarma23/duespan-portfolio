import logging
from datetime import timedelta
from time import monotonic
from uuid import uuid4

from django.db import DatabaseError, connection, transaction
from django.db.models import Q
from django.utils import timezone

from origination.models import Loan
from settlement import rail
from settlement.intent import audit
from settlement.models import Installment, Operation, WorkItem
from settlement.schedule import ScheduleMismatch, installments_for
from settlement.servicing import post_repayment

logger = logging.getLogger(__name__)
MAX_ATTEMPTS = 5
LEASE_SECONDS = 20
POLL_SECONDS = 5
SIMULATOR_ATTEMPT_SECONDS = 5
ATTENTION_SECONDS = 60


@transaction.atomic
def claim():
    now = timezone.now()
    eligible = Q(state__in=["ready", "attention"], run_at__lte=now) | Q(state="leased", lease_until__lte=now)
    work = (WorkItem.objects.select_for_update(skip_locked=True).filter(eligible)
            .order_by("run_at", "operation_id").first())
    if work is None:
        return None
    work.lookup_only = work.lookup_only or work.state == "attention" or work.attempts >= MAX_ATTEMPTS
    work.state = "leased"
    work.lease_token = uuid4()
    work.lease_until = now + timedelta(seconds=LEASE_SECONDS)
    if not work.lookup_only:
        work.attempts += 1
    work.save(update_fields=["state", "lease_token", "lease_until", "attempts", "lookup_only"])
    return work


def transfer_for(operation):
    return rail.Transfer(operation.pk, operation.loan.scope_id, operation.source, operation.destination,
                         operation.amount_paise, operation.requested_at,
                         direction="inbound" if operation.kind == Operation.Kind.REPAYMENT else "outbound")


def verifies(outcome, request, now):
    movement = outcome.movement
    return (
        outcome.fingerprint == request.fingerprint and movement is not None
        and (movement.operation_id, movement.scope, movement.source, movement.destination,
             movement.amount_paise, movement.currency, movement.direction)
        == (request.operation_id, request.scope, request.source, request.destination,
            request.amount_paise, request.currency, request.direction)
        and movement.position > 0 and request.requested_at <= movement.settled_at <= now
    )


def complete(work, state, *, run_at=None):
    work.state = state
    work.lease_token = None
    work.lease_until = None
    if run_at is not None:
        work.run_at = run_at
    work.save(update_fields=["state", "lease_token", "lease_until", "run_at", "lookup_only"])


def post_funding(operation, business_date):
    with connection.cursor() as cursor:
        cursor.execute("SELECT public.duespan_post_funding(%s, %s, %s)", [operation.pk, uuid4(), business_date])
        return cursor.fetchone()[0]


def mark_unknown(loan, operation, work, now, message, *, quarantine=False):
    attention = quarantine or work.lookup_only or work.attempts >= MAX_ATTEMPTS
    entered_attention = attention and not work.lookup_only
    delay = ATTENTION_SECONDS if attention else 2 ** (work.attempts - 1)
    work.lookup_only = work.lookup_only or attention
    if operation.status != Operation.Status.UNKNOWN or operation.message_code != message or entered_attention:
        operation.status = Operation.Status.UNKNOWN
        operation.message_code = message
        operation.updated_at = now
        operation.save(update_fields=["status", "message_code", "updated_at"])
        audit(loan, operation, "settlement_attention" if attention else "settlement_unknown", now, work.lease_token)
    complete(work, "attention" if attention else "ready", run_at=now + timedelta(seconds=delay))


@transaction.atomic
def apply_outcome(claimed, loan_id, request, outcome, *, from_statement=False):
    loan = Loan.objects.select_related("offer").select_for_update(of=("self",)).get(pk=loan_id)
    operation = Operation.objects.select_for_update().get(pk=claimed.operation_id, loan=loan)
    work = WorkItem.objects.select_for_update().get(operation=operation)
    now = timezone.now()
    repayment = operation.kind == Operation.Kind.REPAYMENT
    required_state = Loan.State.ACTIVE if repayment else Loan.State.PENDING
    lease_is_current = work.state == "leased" and work.lease_token == claimed.lease_token and work.lease_until > now
    if ((not from_statement and not lease_is_current)
            or operation.status not in {Operation.Status.PENDING, Operation.Status.UNKNOWN}
            or loan.state != required_state):
        return
    if outcome.status == "confirmed":
        if not verifies(outcome, request, now):
            mark_unknown(loan, operation, work, now, "CONFLICTING_EVIDENCE", quarantine=True)
            return
        movement = outcome.movement
        if Operation.objects.filter(rail_reference=movement.reference).exclude(pk=operation.pk).exists():
            mark_unknown(loan, operation, work, now, "CONFLICTING_EVIDENCE", quarantine=True)
            return
        if repayment:
            operation.journal_id = post_repayment(operation, movement)
        else:
            business_date = timezone.localdate(movement.settled_at)
            try:
                installments = installments_for(loan, business_date)
            except ScheduleMismatch:
                mark_unknown(loan, operation, work, now, "SCHEDULE_MISMATCH", quarantine=True)
                return
            operation.journal_id = post_funding(operation, business_date)
            Installment.objects.bulk_create(installments)
            loan.state = Loan.State.ACTIVE
            loan.activated_at = movement.settled_at
        operation.recovered = from_statement or work.attempts > 1 or operation.status == Operation.Status.UNKNOWN
        operation.status = Operation.Status.CONFIRMED
        operation.message_code = "TRANSFER_RECOVERED" if operation.recovered else "TRANSFER_CONFIRMED"
        operation.rail_reference = movement.reference
        operation.rail_position = movement.position
        operation.settled_at = movement.settled_at
    elif (outcome.status == "definitively_failed" and outcome.fingerprint == request.fingerprint
          and outcome.movement is None
          and outcome.reason in {"INVALID_RAIL_ACCOUNTS", "INSUFFICIENT_SIMULATED_FUNDS"}):
        operation.status = Operation.Status.FAILED
        operation.message_code = outcome.reason
        if not repayment:
            loan.state = Loan.State.AWAITING
    else:
        conflicting = outcome.status not in {"inconclusive", "pending"}
        mark_unknown(loan, operation, work, now,
                     "CONFLICTING_EVIDENCE" if conflicting else "SETTLEMENT_UNCERTAIN", quarantine=conflicting)
        return
    operation.updated_at = now
    operation.save(update_fields=["journal", "status", "message_code", "recovered", "rail_reference",
                                  "rail_position", "settled_at", "updated_at"])
    loan.revision += 1
    loan.save(update_fields=["state", "revision", "activated_at"])
    audit(loan, operation, "settlement_outcome", now, work.lease_token or uuid4())
    complete(work, "complete")


def run_once():
    work = claim()
    if work is None:
        return False
    operation = Operation.objects.select_related("loan").get(pk=work.operation_id)
    request = transfer_for(operation)
    deadline = monotonic() + SIMULATOR_ATTEMPT_SECONDS
    try:
        outcome = rail.lookup_v1(operation.pk, deadline=deadline)
        if outcome.status == "inconclusive" and not work.lookup_only:
            rail.submit_v1(request, deadline=deadline)
            # Verify against committed movement data even when the dispatch reported success.
            outcome = rail.lookup_v1(operation.pk, deadline=deadline)
    except rail.ConflictingRequest:
        outcome = rail.Outcome("conflict")
    except (DatabaseError, TimeoutError):
        logger.warning("settlement_rail_inconclusive operation_id=%s", operation.pk)
        outcome = rail.Outcome("inconclusive")
    apply_outcome(work, operation.loan_id, request, outcome)
    return True
