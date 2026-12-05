import logging
from contextlib import contextmanager
from datetime import datetime
from uuid import UUID, uuid4

from django.db import DatabaseError, connection, transaction
from django.db.models import Q
from django.utils import timezone

from ledger.models import Journal
from origination.models import AuditEvent, Loan, Scope
from settlement import rail
from settlement.models import (
    Operation, ReconciliationException, ReconciliationMatch, ReconciliationRun, StatementMovement,
)
from settlement.servicing import book_interest
from settlement.worker import apply_outcome, transfer_for, verifies

logger = logging.getLogger(__name__)


def movement_facts(movement):
    return {
        "reference": str(movement.reference), "operation_id": str(movement.operation_id),
        "position": str(movement.position), "source": str(movement.source), "destination": str(movement.destination),
        "direction": movement.direction, "amount_paise": movement.amount_paise, "currency": movement.currency,
        "settled_at": movement.settled_at.isoformat(),
    }


def operation_facts(operation):
    if operation is None:
        return {}
    return {
        "operation_id": str(operation.pk), "reference": str(operation.rail_reference) if operation.rail_reference else None,
        "position": str(operation.rail_position) if operation.rail_position else None,
        "source": str(operation.source), "destination": str(operation.destination),
        "amount_paise": operation.amount_paise, "currency": "INR", "status": operation.status,
        "journal_id": str(operation.journal_id) if operation.journal_id else None,
    }


def scope_loans(scope, operation, facts):
    result = Loan.objects.filter(scope_id=scope)
    if operation is not None:
        return result.filter(pk=operation.loan_id)
    refs = [value for value in (facts.get("source"), facts.get("destination")) if value]
    return result.filter(rail_account_ref__in=refs)


@transaction.atomic
def record_exception(run, kind, identity, facts, operation=None, *, suspense=None):
    # Serialize attributable evidence with repayment and closure, including account-only attribution.
    loans = list(scope_loans(run.scope_id, operation, facts).select_for_update().order_by("pk"))
    row, created = ReconciliationException.objects.get_or_create(
        scope_id=run.scope_id, kind=kind, evidence_ref=str(identity),
        defaults={"run": run, "loan": loans[0] if len(loans) == 1 else None,
                  "operation": operation, "simulator": facts, "application": operation_facts(operation),
                  "observed_at": timezone.now()},
    )
    if suspense is not None:
        with connection.cursor() as cursor:
            cursor.execute("SELECT public.duespan_post_unapplied(%s)", [suspense.pk])
    if created:
        if not loans:
            AuditEvent.objects.create(scope_id=run.scope_id, actor_role="worker", action="reconciliation_exception",
                                      outcome="blocked", correlation_id=uuid4(), occurred_at=row.observed_at,
                                      references={"exception_id": str(row.pk)})
        for loan in loans:
            AuditEvent.objects.create(application_id=loan.application_id, scope_id=loan.scope_id,
                                      actor_role="worker", action="reconciliation_exception",
                                      outcome="blocked", correlation_id=uuid4(), occurred_at=timezone.now(),
                                      references={"loan_id": str(loan.pk), "exception_id": str(row.pk)})


def journal_matches(operation, movement):
    if (operation.status != Operation.Status.CONFIRMED or operation.rail_reference != movement.reference
            or operation.rail_position != movement.position or operation.settled_at != movement.settled_at
            or operation.journal_id is None):
        return False
    reference = f"fund:{operation.loan_id}" if operation.kind == Operation.Kind.DISBURSEMENT else f"cash:{movement.reference}"
    allowed = [reference]
    if operation.kind == Operation.Kind.REPAYMENT:
        allowed.append(f"apply_suspense:{movement.reference}")
    journal = Journal.objects.filter(pk=operation.journal_id, scope_id=movement.scope, origin_id=operation.pk,
                                     economic_reference__in=allowed, currency=movement.currency,
                                     effective_date=timezone.localdate(movement.settled_at)).first()
    if journal is None:
        return False
    postings = list(journal.lines.select_related("account"))
    lines = {(line.side, line.account.code): line.amount_paise for line in postings}
    principal_code = "loan-" + operation.loan_id.hex
    if operation.kind == Operation.Kind.DISBURSEMENT:
        expected = {("D", principal_code): movement.amount_paise, ("C", "simulated-cash"): movement.amount_paise}
    else:
        debit = "unapplied-receipts" if journal.economic_reference.startswith("apply_suspense:") else "simulated-cash"
        expected = {("D", debit): movement.amount_paise}
        parts = list(operation.parts.all())
        principal = sum(part.principal_paise for part in parts)
        interest = sum(part.interest_paise for part in parts)
        if principal:
            expected["C", principal_code] = principal
        if interest:
            expected["C", "int-" + operation.loan_id.hex] = interest
    return len(postings) == len(expected) and lines == expected


@transaction.atomic
def match(run, stage, operation):
    loan = Loan.objects.select_for_update().get(pk=operation.loan_id)
    ReconciliationMatch.objects.get_or_create(
        movement=stage, defaults={"operation": operation, "journal_id": operation.journal_id},
    )
    ReconciliationException.objects.filter(scope_id=run.scope_id, evidence_ref=str(stage.reference),
                                          kind__in=["unapplied", "inbound_orphan"], status="open").update(status="resolved")
    AuditEvent.objects.get_or_create(
        application_id=loan.application_id, scope_id=loan.scope_id, action="settlement_matched",
        references={"loan_id": str(loan.pk), "operation_id": str(operation.pk)},
        defaults={"actor_role": "worker", "outcome": "matched", "correlation_id": uuid4(),
                  "occurred_at": timezone.now()},
    )


def compare(run, movement):
    facts = movement_facts(movement)
    operation = Operation.objects.filter(pk=movement.operation_id, loan__scope_id=run.scope_id).select_related("loan").first()
    existing = StatementMovement.objects.filter(scope_id=run.scope_id).filter(
        Q(position=movement.position) | Q(reference=movement.reference) | Q(operation_id=movement.operation_id),
    ).first()
    if existing is not None and existing.facts != facts:
        record_exception(run, "duplicate_evidence", movement.reference, facts, operation)
        return "duplicates"
    stage = existing or StatementMovement.objects.create(scope_id=run.scope_id, position=movement.position,
                                                       reference=movement.reference, operation_id=movement.operation_id, facts=facts)
    if existing is not None and ReconciliationMatch.objects.filter(movement=existing).exists():
        return "matched"

    canonical = rail.lookup_v1(movement.operation_id)
    if canonical.status != "confirmed" or canonical.movement != movement:
        record_exception(run, "conflicting_evidence", movement.reference, facts, operation)
        return "conflicts"
    is_inbound = movement.direction == "inbound" and movement.destination == rail.lender_account(run.scope_id)
    if operation is None:
        record_exception(run, "inbound_orphan" if is_inbound else "outbound_orphan", movement.reference, facts,
                         suspense=stage if is_inbound else None)
        return "unmatched"
    request = transfer_for(operation)
    if not verifies(canonical, request, timezone.now()):
        record_exception(run, "conflicting_evidence", movement.reference, facts, operation,
                         suspense=stage if is_inbound else None)
        return "conflicts"
    if operation.status in {Operation.Status.PENDING, Operation.Status.UNKNOWN}:
        try:
            apply_outcome(operation.work, operation.loan_id, request, canonical, from_statement=True)
        except DatabaseError:
            logger.exception("statement_application_blocked operation_id=%s", operation.pk)
        operation.refresh_from_db()
    if journal_matches(operation, movement):
        match(run, stage, operation)
        return "matched"
    record_exception(run, "unapplied" if operation.status in {"pending", "unknown"} else "conflicting_posting",
                     movement.reference, facts, operation,
                     suspense=stage if is_inbound and operation.status != Operation.Status.CONFIRMED else None)
    return "unmatched"


@transaction.atomic
def stage_page(run, entries, through):
    for movement in entries:
        existing = StatementMovement.objects.filter(scope_id=run.scope_id).filter(
            Q(position=movement.position) | Q(reference=movement.reference) | Q(operation_id=movement.operation_id),
        ).first()
        if existing is not None and existing.facts != movement_facts(movement):
            return movement
        if existing is None:
            StatementMovement.objects.create(scope_id=run.scope_id, position=movement.position,
                                             reference=movement.reference, operation_id=movement.operation_id,
                                             facts=movement_facts(movement))
    if not run.complete and through > run.totals.get("staged_through", 0):
        run.totals = {"staged_through": through}
        run.updated_at = timezone.now()
        run.save(update_fields=["totals", "updated_at"])
    return None


def staged_movement(row):
    facts = row.facts
    return rail.Movement(row.operation_id, row.reference, row.scope_id, row.position, UUID(facts["source"]),
                         UUID(facts["destination"]), facts["amount_paise"], facts["currency"],
                         facts["direction"], datetime.fromisoformat(facts["settled_at"]))


@contextmanager
def scope_scan(scope_id):
    key = "duespan-statement:" + str(scope_id)
    with connection.cursor() as cursor:
        cursor.execute("SELECT pg_try_advisory_lock(hashtextextended(%s,0))", [key])
        acquired = cursor.fetchone()[0]
    try:
        yield acquired
    finally:
        if acquired:
            with connection.cursor() as cursor:
                cursor.execute("SELECT pg_advisory_unlock(hashtextextended(%s,0))", [key])


def reconcile(scope_id):
    with scope_scan(scope_id) as acquired:
        return _reconcile(scope_id) if acquired else None


def _reconcile(scope_id):
    # The simulator captures the cutoff and checks actual contiguous positions before exposing each page.
    head = rail.statement_v1(scope_id)
    cutoff = head["cutoff"]
    run, _ = ReconciliationRun.objects.get_or_create(
        scope_id=scope_id, cutoff_position=cutoff, defaults={"updated_at": timezone.now()},
    )
    if run.complete and not ReconciliationException.objects.filter(scope_id=scope_id, status="open",
                                                                  kind="unapplied").exists():
        return run
    count = {"matched": 0, "unmatched": 0, "conflicts": 0, "duplicates": 0, "missing": 0}
    after = run.totals.get("staged_through", 0)
    page = rail.statement_v1(scope_id, cutoff=cutoff, after_position=after) if after else head
    while True:
        if (page["scope_ref"] != scope_id or page["cutoff"] != cutoff
                or any(movement.scope != scope_id or movement.currency != "INR"
                       or movement.position != after + index
                       for index, movement in enumerate(page["entries"], 1))):
            raise ValueError("Statement scope, cutoff or currency differs from the selected run.")
        through = after + len(page["entries"])
        position = page["next_position"]
        if page["complete_through"] != through or (position is not None and position != through):
            raise ValueError("Unexpected statement continuation.")
        conflict = stage_page(run, page["entries"], through)
        if conflict is not None:
            operation = Operation.objects.filter(pk=conflict.operation_id, loan__scope_id=scope_id).first()
            record_exception(run, "duplicate_evidence", conflict.reference, movement_facts(conflict), operation)
            return run
        if position is None:
            if through != cutoff:
                raise ValueError("Statement did not cover the full cutoff.")
            break
        if position <= after or position >= cutoff:
            raise ValueError("Unexpected statement continuation.")
        after = position
        page = rail.statement_v1(scope_id, cutoff=cutoff, after_position=position)
    staged = StatementMovement.objects.filter(scope_id=scope_id, position__lte=cutoff).order_by("position")
    if staged.count() != cutoff:
        raise ValueError("Persisted statement rows do not cover the cutoff.")
    for row in staged.iterator(chunk_size=100):
        count[compare(run, staged_movement(row))] += 1
    absent = Operation.objects.filter(loan__scope_id=scope_id, status="confirmed", rail_position__lte=cutoff).exclude(
        rail_reference__in=StatementMovement.objects.filter(scope_id=scope_id, position__lte=cutoff).values("reference"),
    )
    for operation in absent.iterator():
        record_exception(run, "missing_statement", operation.rail_reference, {}, operation)
        count["missing"] += 1
    run.complete = True
    run.updated_at = timezone.now()
    run.totals = count
    run.save(update_fields=["complete", "updated_at", "totals"])
    return run


@transaction.atomic
def service_loan(loan_id, cutoff, *, business_date=None):
    loan = Loan.objects.select_for_update().filter(pk=loan_id, state=Loan.State.ACTIVE).first()
    if loan is None:
        return False
    now = timezone.now()
    book_interest(loan, business_date or timezone.localdate(now))
    if not cutoff:
        return False
    with connection.cursor() as cursor:
        cursor.execute("SELECT public.duespan_can_close(%s,%s)", [loan.pk, cutoff])
        if not cursor.fetchone()[0]:
            return False
    loan.state = Loan.State.CLOSED
    loan.closed_at = now
    loan.closed_cutoff = cutoff
    loan.revision += 1
    loan.save(update_fields=["state", "closed_at", "closed_cutoff", "revision"])
    AuditEvent.objects.create(application_id=loan.application_id, scope_id=loan.scope_id,
                              actor_role="worker", action="close_loan", outcome="closed",
                              correlation_id=uuid4(), occurred_at=now,
                              references={"loan_id": str(loan.pk), "cutoff_position": str(cutoff)})
    return True


def service_scopes():
    for scope_id in Scope.objects.values_list("id", flat=True):
        try:
            run = reconcile(scope_id)
        except (DatabaseError, ValueError):
            logger.exception("reconciliation_incomplete scope_id=%s", scope_id)
            continue
        if run is None:
            continue
        for loan_id in Loan.objects.filter(scope_id=scope_id, state=Loan.State.ACTIVE).values_list("id", flat=True):
            try:
                service_loan(loan_id, run.cutoff_position)
            except DatabaseError:
                logger.exception("loan_servicing_retry loan_id=%s", loan_id)
